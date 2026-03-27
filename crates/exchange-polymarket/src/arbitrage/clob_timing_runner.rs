//! CLOB first-move timing runner for 15-minute binary options.
//!
//! Observes CLOB prices via WebSocket book feed (with Gamma API fallback) and
//! generates directional signals when price displacement from midpoint exceeds a
//! threshold within an observation window (default: 2.5-5 min into each 15-min window).
//!
//! # Strategy
//!
//! Data analysis shows that when CLOB prices deviate >= 15c from 0.50 within the
//! first 2.5-5 minutes of a window, the direction is predictive of the final
//! outcome with ~82% accuracy. BTC+ETH at >= 20c: 93-96% accuracy.
//!
//! # Architecture
//!
//! ```text
//! WebSocket book feed (real-time mid-price) → Gamma API fallback (5s poll)
//!        |
//! ClobTimingRunner (observe 2.5min, check displacement)
//!        |  DirectionalSignal via mpsc
//! DirectionalExecutor (Kelly -> FOK order -> settlement)
//! ```

use crate::arbitrage::directional_detector::{Direction, DirectionalSignal};
use crate::models::{Coin, MarketDuration};
use crate::websocket::{PolymarketWebSocket, WebSocketConfig};
use crate::GammaClient;
use chrono::{Timelike, Utc};
use nonzero_ext::nonzero;
use rust_decimal::prelude::ToPrimitive;
use rust_decimal::Decimal;
use rust_decimal_macros::dec;
use serde::{Deserialize, Serialize};
use sqlx::PgPool;
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use thiserror::Error;
use tokio::sync::{mpsc, RwLock};
use tracing::{debug, info, warn};

/// Shared handle to a live WebSocket book source.
///
/// The runner updates this at each window boundary with a new WebSocket
/// connection subscribed to the current token IDs. The executor reads
/// from it for instant `best_ask()` lookups instead of REST calls.
pub type SharedBookSource = Arc<parking_lot::RwLock<Option<PolymarketWebSocket>>>;

/// Direction filter: restricts which first-move direction the bot will trade.
///
/// Analysis of ~470 simulated trades shows DOWN trades have 67.4% win rate (+6.54 P&L)
/// while UP trades have 61.9% win rate (-6.41 P&L). Filtering to DOWN-only turns
/// the bot from net-zero to profitable.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum DirectionFilter {
    /// Trade both UP and DOWN first-moves (default — current behavior).
    Both,
    /// Only trade DOWN first-moves. Best overall P&L.
    DownOnly,
    /// Only trade UP first-moves.
    UpOnly,
}

impl Default for DirectionFilter {
    fn default() -> Self {
        Self::Both
    }
}

impl std::str::FromStr for DirectionFilter {
    type Err = String;
    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s.to_lowercase().as_str() {
            "both" => Ok(Self::Both),
            "down-only" | "down" => Ok(Self::DownOnly),
            "up-only" | "up" => Ok(Self::UpOnly),
            _ => Err(format!("Invalid direction filter '{}'. Use: both, down-only, up-only", s)),
        }
    }
}

impl std::fmt::Display for DirectionFilter {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Both => write!(f, "both"),
            Self::DownOnly => write!(f, "down-only"),
            Self::UpOnly => write!(f, "up-only"),
        }
    }
}

/// Market regime based on recent window outcomes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MarketRegime {
    /// Majority (>50%) of last N windows went UP.
    Bullish,
    /// Majority (>50%) of last N windows went DOWN.
    Bearish,
    /// Mixed outcomes (no clear majority).
    Neutral,
}

impl std::fmt::Display for MarketRegime {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Bullish => write!(f, "BULLISH"),
            Self::Bearish => write!(f, "BEARISH"),
            Self::Neutral => write!(f, "NEUTRAL"),
        }
    }
}

/// Regime filter: restricts trading based on recent window outcome regime.
///
/// Analysis shows DOWN trades after BULLISH regime have 77% win rate (+0.092/trade)
/// and after NEUTRAL regime have 70.3% win rate (+0.055/trade). DOWN trades after
/// BEARISH regime only have 54.7% win rate (mean-reversion kills the signal).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum RegimeFilter {
    /// No regime filtering (default).
    None,
    /// Only trade when regime is BULLISH or NEUTRAL (skip BEARISH).
    /// Best combined with `DirectionFilter::DownOnly`.
    NonBearish,
    /// Only trade when regime is BEARISH or NEUTRAL (skip BULLISH).
    NonBullish,
    /// Only trade when regime is BULLISH.
    BullishOnly,
    /// Only trade when regime is BEARISH.
    BearishOnly,
}

impl Default for RegimeFilter {
    fn default() -> Self {
        Self::None
    }
}

impl std::str::FromStr for RegimeFilter {
    type Err = String;
    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s.to_lowercase().as_str() {
            "none" => Ok(Self::None),
            "non-bearish" => Ok(Self::NonBearish),
            "non-bullish" => Ok(Self::NonBullish),
            "bullish-only" | "bullish" => Ok(Self::BullishOnly),
            "bearish-only" | "bearish" => Ok(Self::BearishOnly),
            _ => Err(format!(
                "Invalid regime filter '{}'. Use: none, non-bearish, non-bullish, bullish-only, bearish-only",
                s
            )),
        }
    }
}

impl std::fmt::Display for RegimeFilter {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::None => write!(f, "none"),
            Self::NonBearish => write!(f, "non-bearish"),
            Self::NonBullish => write!(f, "non-bullish"),
            Self::BullishOnly => write!(f, "bullish-only"),
            Self::BearishOnly => write!(f, "bearish-only"),
        }
    }
}

impl RegimeFilter {
    /// Returns true if the given regime passes the filter.
    pub fn allows(&self, regime: MarketRegime) -> bool {
        match self {
            Self::None => true,
            Self::NonBearish => regime != MarketRegime::Bearish,
            Self::NonBullish => regime != MarketRegime::Bullish,
            Self::BullishOnly => regime == MarketRegime::Bullish,
            Self::BearishOnly => regime == MarketRegime::Bearish,
        }
    }
}

/// Errors from the CLOB timing runner.
#[derive(Error, Debug)]
pub enum ClobTimingRunnerError {
    /// Configuration error.
    #[error("Configuration error: {0}")]
    Config(String),

    /// API error.
    #[error("API error: {0}")]
    Api(String),

    /// Runner was stopped.
    #[error("Runner stopped")]
    Stopped,
}

/// Configuration for the CLOB timing runner.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClobTimingConfig {
    /// Coins to monitor.
    pub coins: Vec<Coin>,
    /// Market duration (5m or 15m). Default: 15m.
    pub market_duration: MarketDuration,
    /// Seconds into window to START checking for displacement (default: 150 = 2.5 min).
    pub observation_start_secs: u64,
    /// Seconds into window to STOP checking (default: 300 = 5 min).
    pub observation_end_secs: u64,
    /// Minimum displacement from 0.50 to trigger signal (default: 0.15).
    pub min_displacement: Decimal,
    /// Maximum entry price (don't buy above this, default: 0.65).
    pub max_entry_price: Decimal,
    /// Poll interval in seconds (default: 5).
    pub poll_interval_secs: u64,
    /// Gamma API rate limit (requests per minute, default: 30).
    pub gamma_rate_limit: u32,
    /// Signal channel buffer size.
    pub signal_buffer_size: usize,
    /// Hours (0-23 UTC) to skip signal generation entirely.
    pub excluded_hours_utc: Vec<u8>,
    /// When true, skip trades where displaced coins disagree on direction.
    /// Solo coins (only 1 displaced) are always allowed.
    pub require_agreement: bool,
    /// Direction filter: restrict which first-move directions to trade.
    pub direction_filter: DirectionFilter,
    /// Regime filter: restrict trading based on recent window outcomes.
    pub regime_filter: RegimeFilter,
    /// Number of recent windows to consider for regime calculation (default: 4).
    pub regime_lookback: u32,
    /// When true, add trend-following override on top of direction+regime filters.
    /// Normal strategy (e.g. DOWN-only + non-bearish) still runs as the base.
    /// Additionally, when macro trend is BULLISH/BEARISH and 3+ coins are displaced
    /// in the trend direction, those trades override the direction and regime filters.
    pub trend_following: bool,
    /// Maximum consecutive all-DOWN 5-min windows before suppressing mean-reversion override.
    /// When the streak reaches this threshold, UP trades during BEARISH macro are blocked.
    /// Set to 0 to disable the streak guard entirely.
    pub mean_reversion_max_streak: u32,
}

impl Default for ClobTimingConfig {
    fn default() -> Self {
        Self {
            coins: vec![Coin::Btc, Coin::Eth],
            market_duration: MarketDuration::FifteenMin,
            observation_start_secs: 150,
            observation_end_secs: 300,
            min_displacement: dec!(0.15),
            max_entry_price: dec!(0.85),
            poll_interval_secs: 5,
            gamma_rate_limit: 30,
            signal_buffer_size: 100,
            excluded_hours_utc: vec![4, 9, 21, 22, 23],
            require_agreement: false,
            direction_filter: DirectionFilter::Both,
            regime_filter: RegimeFilter::None,
            regime_lookback: 4,
            trend_following: false,
            mean_reversion_max_streak: 4,
        }
    }
}

impl ClobTimingConfig {
    /// Returns a config tuned for 5-minute markets.
    ///
    /// Calibrated from overnight data (2026-02-20, 672 settlements):
    /// - Price discovery is delayed vs 15m: barely moves before 60s, ramps 60-170s
    /// - 5c displacement at 60-150s: 73.5% accuracy, +$0.60/trade at $5
    /// - BTC excluded: 62.5% accuracy insufficient to overcome 10% fee
    /// - ETH+SOL+XRP: 76.9% win rate, +$0.83/trade
    /// - Hours 2,7,10 UTC are -EV
    #[must_use]
    pub fn for_5min() -> Self {
        Self {
            market_duration: MarketDuration::FiveMin,
            coins: vec![Coin::Eth, Coin::Sol, Coin::Xrp],
            observation_start_secs: 60,
            observation_end_secs: 150,
            min_displacement: dec!(0.05),
            max_entry_price: dec!(0.75),
            excluded_hours_utc: vec![2, 7, 10],
            ..Default::default()
        }
    }
}

/// Per-coin window state.
struct CoinWindowState {
    /// The coin.
    coin: Coin,
    /// Current Up token ID.
    up_token_id: String,
    /// Current Down token ID.
    down_token_id: String,
    /// Whether a signal has been emitted this window for this coin.
    signal_emitted: bool,
    /// Direction of the emitted signal (for cross-coin agreement gating).
    emitted_direction: Option<Direction>,
    /// Price history: (timestamp_ms, up_price).
    price_history: Vec<(i64, Decimal)>,
}

/// Runner statistics.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ClobTimingRunnerStats {
    /// Number of poll iterations.
    pub checks_performed: u64,
    /// Total signals emitted.
    pub signals_emitted: u64,
    /// Signals by coin.
    pub signals_by_coin: HashMap<String, u64>,
    /// Current CLOB Up prices per coin.
    pub current_up_prices: HashMap<String, Decimal>,
    /// Current CLOB Down prices per coin.
    pub current_down_prices: HashMap<String, Decimal>,
    /// Windows seen.
    pub windows_seen: u64,
    /// Last signal time.
    pub last_signal_at: Option<chrono::DateTime<Utc>>,
    /// Runner start time.
    pub started_at: Option<chrono::DateTime<Utc>>,
    /// Windows skipped due to excluded hours.
    pub hours_skipped: u64,
    /// Errors encountered.
    pub errors: u64,
}

/// CLOB first-move timing runner.
///
/// Reads live WebSocket book prices (with Gamma API fallback) for 15-minute
/// markets, detects displacement from midpoint within an observation window,
/// and emits `DirectionalSignal`s.
pub struct ClobTimingRunner {
    config: ClobTimingConfig,
    gamma_client: GammaClient,
    signal_tx: mpsc::Sender<DirectionalSignal>,
    should_stop: Arc<AtomicBool>,
    stats: Arc<RwLock<ClobTimingRunnerStats>>,
    /// Shared WebSocket book source (updated at each window boundary).
    book_source: SharedBookSource,
    /// Database pool for regime queries (optional).
    db_pool: Option<PgPool>,
    /// Cached regime per coin, refreshed at each window boundary.
    regime_cache: HashMap<String, MarketRegime>,
    /// Cross-coin macro trend (trend-following mode), refreshed at each window boundary.
    macro_trend: Option<MarketRegime>,
    /// Consecutive all-DOWN 5-min windows (mean-reversion streak guard).
    down_streak: u32,
}

impl ClobTimingRunner {
    /// Creates a new CLOB timing runner.
    ///
    /// Returns the runner, a channel to receive signals, and a shared book
    /// source that provides real-time WebSocket order book data.
    ///
    /// `db_pool` is required when `regime_filter` is not `None` — it queries
    /// `window_settlements` for recent outcomes to classify the market regime.
    pub fn new(
        config: ClobTimingConfig,
        db_pool: Option<PgPool>,
    ) -> (Self, mpsc::Receiver<DirectionalSignal>, SharedBookSource) {
        let (signal_tx, signal_rx) = mpsc::channel(config.signal_buffer_size);

        let gamma_client = GammaClient::with_rate_limit(
            std::num::NonZeroU32::new(config.gamma_rate_limit).unwrap_or(nonzero!(30u32)),
        );

        let book_source: SharedBookSource = Arc::new(parking_lot::RwLock::new(None));

        let runner = Self {
            config,
            gamma_client,
            signal_tx,
            should_stop: Arc::new(AtomicBool::new(false)),
            stats: Arc::new(RwLock::new(ClobTimingRunnerStats::default())),
            book_source: Arc::clone(&book_source),
            db_pool,
            regime_cache: HashMap::new(),
            macro_trend: None,
            down_streak: 0,
        };

        (runner, signal_rx, book_source)
    }

    /// Returns a handle to stop the runner.
    #[must_use]
    pub fn stop_handle(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.should_stop)
    }

    /// Returns access to statistics.
    #[must_use]
    pub fn stats(&self) -> Arc<RwLock<ClobTimingRunnerStats>> {
        Arc::clone(&self.stats)
    }

    /// Runs the CLOB timing scanner.
    pub async fn run(mut self) -> Result<(), ClobTimingRunnerError> {
        if self.config.coins.is_empty() {
            return Err(ClobTimingRunnerError::Config(
                "At least one coin is required".to_string(),
            ));
        }

        let duration_label = self.config.market_duration.slug_label();
        info!(
            duration = duration_label,
            coins = ?self.config.coins.iter().map(|c| c.slug_prefix()).collect::<Vec<_>>(),
            obs_start = self.config.observation_start_secs,
            obs_end = self.config.observation_end_secs,
            min_displacement = %self.config.min_displacement,
            direction_filter = %self.config.direction_filter,
            regime_filter = %self.config.regime_filter,
            regime_lookback = self.config.regime_lookback,
            trend_following = self.config.trend_following,
            "Starting CLOB timing runner"
        );

        if self.config.regime_filter != RegimeFilter::None && self.db_pool.is_none() {
            warn!("Regime filter is set but no database pool provided — regime filter will be ignored");
        }

        if self.config.trend_following && self.db_pool.is_none() {
            warn!("Trend-following is enabled but no database pool provided — macro trend will default to NEUTRAL (no trades)");
        }

        if self.config.trend_following && self.config.coins.len() < 3 {
            warn!(
                coins = self.config.coins.len(),
                "Trend-following override requires at least 3 coins for meaningful agreement"
            );
        }

        {
            let mut stats = self.stats.write().await;
            stats.started_at = Some(Utc::now());
        }

        // Main loop: discover markets and run observation
        self.main_loop().await
    }

    /// Main loop: discovers markets at window boundaries and polls within windows.
    async fn main_loop(&mut self) -> Result<(), ClobTimingRunnerError> {
        let poll_interval = Duration::from_secs(self.config.poll_interval_secs);
        let mut coin_states: Vec<CoinWindowState> = Vec::new();
        let mut current_window_start_ms: Option<i64> = None;

        loop {
            if self.should_stop.load(Ordering::SeqCst) {
                info!("CLOB timing runner stopping");
                // Clean up WebSocket connection
                let prev = self.book_source.read().clone();
                if let Some(ws) = prev {
                    ws.shutdown().await;
                }
                *self.book_source.write() = None;
                return Ok(());
            }

            let now = Utc::now();
            let now_ms = now.timestamp_millis();
            let window_duration_ms = self.config.market_duration.window_secs() * 1000;
            let window_start_ms = window_start_for_timestamp(now_ms, window_duration_ms);

            // Detect new window
            if current_window_start_ms != Some(window_start_ms) {
                let duration_label = self.config.market_duration.slug_label();
                info!(
                    window_start = window_start_ms,
                    duration = duration_label,
                    "New {} window, discovering markets", duration_label
                );

                match self.discover_markets().await {
                    Ok(states) => {
                        // Connect WebSocket for real-time book data on new token IDs
                        self.connect_book_ws(&states).await;

                        // Refresh regime cache at window boundary
                        if self.config.regime_filter != RegimeFilter::None
                            || self.config.trend_following
                        {
                            self.refresh_regime_cache().await;
                        }

                        // Refresh macro trend and down streak at window boundary (trend-following mode)
                        if self.config.trend_following {
                            self.refresh_macro_trend().await;
                            self.refresh_down_streak().await;
                        }

                        coin_states = states;
                        current_window_start_ms = Some(window_start_ms);

                        let mut stats = self.stats.write().await;
                        stats.windows_seen += 1;
                    }
                    Err(e) => {
                        warn!("Market discovery failed: {}", e);
                        let mut stats = self.stats.write().await;
                        stats.errors += 1;
                        tokio::time::sleep(poll_interval).await;
                        continue;
                    }
                }
            }

            // Skip excluded hours
            let current_hour = now.hour() as u8;
            if self.config.excluded_hours_utc.contains(&current_hour) {
                debug!(hour = current_hour, "Skipping excluded hour");
                {
                    let mut stats = self.stats.write().await;
                    stats.hours_skipped += 1;
                    stats.checks_performed += 1;
                }
                tokio::time::sleep(poll_interval).await;
                continue;
            }

            // Calculate seconds into the current window
            let secs_into_window = ((now_ms - window_start_ms) / 1000) as u64;

            // Poll and check displacement within observation window
            if secs_into_window >= self.config.observation_start_secs
                && secs_into_window <= self.config.observation_end_secs
            {
                if let Err(e) = self.poll_and_check(&mut coin_states, now_ms).await {
                    debug!("Poll error: {}", e);
                    let mut stats = self.stats.write().await;
                    stats.errors += 1;
                }
            } else if secs_into_window < self.config.observation_start_secs {
                debug!(
                    secs_into_window,
                    obs_start = self.config.observation_start_secs,
                    "Waiting for observation window"
                );
            }

            {
                let mut stats = self.stats.write().await;
                stats.checks_performed += 1;
            }

            tokio::time::sleep(poll_interval).await;
        }
    }

    /// Discovers current markets for configured coins and duration.
    async fn discover_markets(&self) -> Result<Vec<CoinWindowState>, ClobTimingRunnerError> {
        let markets = self
            .gamma_client
            .get_markets_for_coins_with_duration(
                &self.config.coins,
                self.config.market_duration,
            )
            .await;

        if markets.is_empty() {
            return Err(ClobTimingRunnerError::Api(
                format!("No {} markets found", self.config.market_duration),
            ));
        }

        let mut states = Vec::new();
        for market in &markets {
            let coin = detect_coin_from_question(&market.question);
            let coin = match coin {
                Some(c) => c,
                None => {
                    warn!(question = %market.question, "Could not detect coin from market");
                    continue;
                }
            };

            let up_token = match market.up_token() {
                Some(t) => t,
                None => {
                    warn!(coin = coin.slug_prefix(), "No Up token");
                    continue;
                }
            };
            let down_token = match market.down_token() {
                Some(t) => t,
                None => {
                    warn!(coin = coin.slug_prefix(), "No Down token");
                    continue;
                }
            };

            info!(
                coin = coin.slug_prefix(),
                up_token = %up_token.token_id,
                down_token = %down_token.token_id,
                up_price = %up_token.price,
                down_price = %down_token.price,
                "Market discovered"
            );

            states.push(CoinWindowState {
                coin,
                up_token_id: up_token.token_id.clone(),
                down_token_id: down_token.token_id.clone(),
                signal_emitted: false,
                emitted_direction: None,
                price_history: Vec::new(),
            });
        }

        if states.is_empty() {
            return Err(ClobTimingRunnerError::Api(
                "No valid coin states after market discovery".to_string(),
            ));
        }

        Ok(states)
    }

    /// Connects (or reconnects) the WebSocket book feed for the current window's tokens.
    ///
    /// Shuts down any existing connection, then subscribes to all Up/Down token IDs
    /// so the executor can read live `best_ask()` without a REST round-trip.
    async fn connect_book_ws(&self, coin_states: &[CoinWindowState]) {
        // Shutdown previous WebSocket if any
        {
            let prev = self.book_source.read().clone();
            if let Some(ws) = prev {
                ws.shutdown().await;
            }
        }

        // Collect all token IDs (Up + Down for each coin)
        let token_ids: Vec<String> = coin_states
            .iter()
            .flat_map(|s| vec![s.up_token_id.clone(), s.down_token_id.clone()])
            .collect();

        if token_ids.is_empty() {
            *self.book_source.write() = None;
            return;
        }

        info!(
            tokens = token_ids.len(),
            "Connecting WebSocket book feed for window"
        );

        match PolymarketWebSocket::connect(token_ids, WebSocketConfig::default()).await {
            Ok((ws, event_rx)) => {
                // Spawn a drain task to keep the event channel alive.
                // The WebSocket connection loop writes to event_tx; if the rx is
                // dropped, future refactors that break-on-send-error would kill
                // the connection. Draining keeps the channel open.
                tokio::spawn(async move {
                    let mut rx = event_rx;
                    while rx.recv().await.is_some() {}
                });

                // Wait for at least one snapshot with liquidity, up to 2s
                let deadline = tokio::time::Instant::now() + Duration::from_secs(2);
                loop {
                    if ws.get_all_books().values().any(|b| b.has_liquidity()) {
                        break;
                    }
                    if tokio::time::Instant::now() >= deadline {
                        warn!("WebSocket snapshots not received within 2s, proceeding with REST fallback");
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(100)).await;
                }

                *self.book_source.write() = Some(ws);
                info!("WebSocket book feed connected");
            }
            Err(e) => {
                warn!(error = %e, "WebSocket book feed failed, will use REST fallback");
                *self.book_source.write() = None;
            }
        }
    }

    /// Refreshes the regime cache by querying recent window settlement outcomes.
    ///
    /// For each configured coin, fetches the last `regime_lookback` settled windows
    /// from the database and classifies the regime as BULLISH (majority UP),
    /// BEARISH (majority DOWN), or NEUTRAL.
    async fn refresh_regime_cache(&mut self) {
        let pool = match &self.db_pool {
            Some(p) => p,
            None => return,
        };

        let lookback = self.config.regime_lookback as i64;
        self.regime_cache.clear();

        for coin in &self.config.coins {
            let coin_lower = coin.slug_prefix().to_lowercase();

            let window_duration_secs = self.config.market_duration.window_secs() as i32;

            let rows = sqlx::query_as::<_, (String,)>(
                "SELECT outcome FROM ( \
                     SELECT DISTINCT ON (window_start) window_start, outcome \
                     FROM window_settlements \
                     WHERE coin = $1 AND window_duration_secs = $3 \
                     ORDER BY window_start DESC, settled_at DESC \
                 ) sub \
                 LIMIT $2",
            )
            .bind(&coin_lower)
            .bind(lookback)
            .bind(window_duration_secs)
            .fetch_all(pool)
            .await;

            let regime = match rows {
                Ok(outcomes) if outcomes.len() as i64 >= lookback => {
                    let up_count = outcomes.iter().filter(|r| r.0 == "UP").count();
                    let threshold = lookback as usize / 2 + 1; // strict majority: >50%
                    if up_count >= threshold {
                        MarketRegime::Bullish
                    } else if (outcomes.len() - up_count) >= threshold {
                        MarketRegime::Bearish
                    } else {
                        MarketRegime::Neutral
                    }
                }
                Ok(outcomes) => {
                    debug!(
                        coin = coin.slug_prefix(),
                        found = outcomes.len(),
                        needed = lookback,
                        "Insufficient settlement history for regime, defaulting to NEUTRAL"
                    );
                    MarketRegime::Neutral
                }
                Err(e) => {
                    warn!(coin = coin.slug_prefix(), error = %e, "Failed to query regime, defaulting to NEUTRAL");
                    MarketRegime::Neutral
                }
            };

            info!(
                coin = coin.slug_prefix(),
                regime = %regime,
                "Regime classification"
            );
            self.regime_cache
                .insert(coin.slug_prefix().to_string(), regime);
        }
    }

    /// Refreshes the macro trend by looking at cross-coin settlement outcomes.
    ///
    /// Queries the last `regime_lookback` windows across ALL configured coins. For each
    /// window, determines the majority direction (UP or DOWN among coins). If 3+ of the
    /// last 4 windows had majority UP → Bullish. If 3+ DOWN → Bearish. Else Neutral.
    async fn refresh_macro_trend(&mut self) {
        let pool = match &self.db_pool {
            Some(p) => p,
            None => {
                self.macro_trend = Some(MarketRegime::Neutral);
                return;
            }
        };

        let lookback = self.config.regime_lookback as i64;
        let coin_slugs: Vec<String> = self
            .config
            .coins
            .iter()
            .map(|c| c.slug_prefix().to_lowercase())
            .collect();

        let window_duration_secs = self.config.market_duration.window_secs() as i32;

        // Query: for each of the last N windows, count UP vs DOWN outcomes across all coins
        let rows = sqlx::query_as::<_, (i64, i64)>(
            "SELECT up_coins, down_coins FROM ( \
                 SELECT window_start, \
                     SUM(CASE WHEN outcome = 'UP' THEN 1 ELSE 0 END) as up_coins, \
                     SUM(CASE WHEN outcome = 'DOWN' THEN 1 ELSE 0 END) as down_coins \
                 FROM ( \
                     SELECT DISTINCT ON (window_start, coin) window_start, coin, outcome \
                     FROM window_settlements \
                     WHERE coin = ANY($1) AND window_duration_secs = $3 \
                     ORDER BY window_start DESC, coin, settled_at DESC \
                 ) sub \
                 GROUP BY window_start \
                 ORDER BY window_start DESC \
                 LIMIT $2 \
             ) outer_q",
        )
        .bind(&coin_slugs)
        .bind(lookback)
        .bind(window_duration_secs)
        .fetch_all(pool)
        .await;

        let trend = match rows {
            Ok(windows) if windows.len() as i64 >= lookback => {
                // For each window, determine majority direction
                let mut windows_up = 0u32;
                let mut windows_down = 0u32;
                for (up_coins, down_coins) in &windows {
                    if up_coins > down_coins {
                        windows_up += 1;
                    } else if down_coins > up_coins {
                        windows_down += 1;
                    }
                    // tied windows count as neither
                }

                // Require 75% of windows trending same direction (3 of 4)
                let threshold = ((lookback as u32 * 3) + 3) / 4;
                let result = if windows_up >= threshold {
                    MarketRegime::Bullish
                } else if windows_down >= threshold {
                    MarketRegime::Bearish
                } else {
                    MarketRegime::Neutral
                };

                info!(
                    windows_up = windows_up,
                    windows_down = windows_down,
                    lookback = lookback,
                    threshold = threshold,
                    "Macro trend window analysis"
                );

                result
            }
            Ok(windows) => {
                debug!(
                    found = windows.len(),
                    needed = lookback,
                    "Insufficient cross-coin settlement history for macro trend, defaulting to NEUTRAL"
                );
                MarketRegime::Neutral
            }
            Err(e) => {
                warn!(error = %e, "Failed to query macro trend, defaulting to NEUTRAL");
                MarketRegime::Neutral
            }
        };

        info!(macro_trend = %trend, "Macro trend classification");
        self.macro_trend = Some(trend);
    }

    /// Refreshes the consecutive all-DOWN 5-min window streak counter.
    ///
    /// Queries the last 10 five-minute settlements and counts how many consecutive
    /// windows (from most recent backward) had ALL configured coins settle DOWN.
    /// If even one coin settled UP in a window, the streak resets.
    async fn refresh_down_streak(&mut self) {
        if self.config.mean_reversion_max_streak == 0 {
            self.down_streak = 0;
            return;
        }

        let pool = match &self.db_pool {
            Some(p) => p,
            None => {
                self.down_streak = 0;
                return;
            }
        };

        let coin_slugs: Vec<String> = self
            .config
            .coins
            .iter()
            .map(|c| c.slug_prefix().to_lowercase())
            .collect();
        let num_coins = coin_slugs.len() as i64;

        // Always query 5-min settlements for finer-grained streak detection
        let rows = sqlx::query_as::<_, (i64,)>(
            "SELECT down_coins FROM ( \
                 SELECT window_start, \
                     SUM(CASE WHEN outcome = 'DOWN' THEN 1 ELSE 0 END) as down_coins \
                 FROM ( \
                     SELECT DISTINCT ON (window_start, coin) window_start, coin, outcome \
                     FROM window_settlements \
                     WHERE coin = ANY($1) AND window_duration_secs = 300 \
                     ORDER BY window_start DESC, coin, settled_at DESC \
                 ) sub \
                 GROUP BY window_start \
                 ORDER BY window_start DESC \
                 LIMIT 10 \
             ) outer_q",
        )
        .bind(&coin_slugs)
        .fetch_all(pool)
        .await;

        let streak = match rows {
            Ok(windows) => {
                let mut count = 0u32;
                for (down_coins,) in &windows {
                    if *down_coins >= num_coins {
                        count += 1;
                    } else {
                        break;
                    }
                }
                count
            }
            Err(e) => {
                warn!(error = %e, "Failed to query down streak, defaulting to 0");
                0
            }
        };

        info!(
            down_streak = streak,
            max_streak = self.config.mean_reversion_max_streak,
            "DOWN streak check"
        );
        self.down_streak = streak;
    }

    /// Polls for current prices and checks for displacement signals.
    ///
    /// Price source priority: WebSocket book (real-time) → Gamma API (cached fallback).
    /// The WebSocket gives live best_bid/best_ask that update on every order book change,
    /// whereas Gamma's `outcomePrices` only reflects last-traded prices and can be stale
    /// for the entire window on thin markets.
    async fn poll_and_check(
        &self,
        coin_states: &mut [CoinWindowState],
        now_ms: i64,
    ) -> Result<(), ClobTimingRunnerError> {
        // Try WebSocket book prices first (real-time mid-price from best_bid/best_ask).
        let ws_prices: HashMap<String, (Decimal, Decimal)> = {
            let ws_guard = self.book_source.read();
            if let Some(ws) = ws_guard.as_ref() {
                coin_states
                    .iter()
                    .filter_map(|state| {
                        let up_book = ws.get_book(&state.up_token_id);
                        let down_book = ws.get_book(&state.down_token_id);
                        let up_mid = up_book.as_ref().and_then(|b| b.mid_price());
                        let down_mid = down_book.as_ref().and_then(|b| b.mid_price());
                        match (up_mid, down_mid) {
                            (Some(u), Some(d)) => {
                                Some((state.coin.slug_prefix().to_string(), (u, d)))
                            }
                            _ => None,
                        }
                    })
                    .collect()
            } else {
                HashMap::new()
            }
        };

        // Fetch Gamma as fallback for coins without WebSocket data.
        let gamma_prices: HashMap<String, (Decimal, Decimal)> = if ws_prices.len()
            < coin_states.len()
        {
            let coins: Vec<Coin> = coin_states.iter().map(|s| s.coin).collect();
            let markets = self
                .gamma_client
                .get_markets_for_coins_with_duration(&coins, self.config.market_duration)
                .await;
            let mut map = HashMap::new();
            for market in &markets {
                if let Some(coin) = detect_coin_from_question(&market.question) {
                    if let (Some(up), Some(down)) = (market.up_price(), market.down_price()) {
                        map.insert(coin.slug_prefix().to_string(), (up, down));
                    }
                }
            }
            map
        } else {
            HashMap::new()
        };

        // ── Pass 1: update prices and collect candidates ──
        struct CoinCandidate {
            index: usize,
            direction: Direction,
            signal: DirectionalSignal,
            displacement: Decimal,
            source: &'static str,
            /// True if this candidate was blocked by the regime filter.
            /// Can be overridden when all coins agree on direction.
            regime_blocked: bool,
            /// True if this candidate was rescued by trend-following override.
            /// Would have been blocked by direction or regime filter, but matches
            /// the macro trend. Requires 3+ coin agreement to actually trade.
            trend_override: bool,
        }

        let mut candidates: Vec<CoinCandidate> = Vec::new();

        for (idx, state) in coin_states.iter_mut().enumerate() {
            let key = state.coin.slug_prefix().to_string();

            // Prefer WebSocket, fall back to Gamma
            let (up_price, down_price, source) = if let Some(&(u, d)) = ws_prices.get(&key) {
                (u, d, "ws")
            } else if let Some(&(u, d)) = gamma_prices.get(&key) {
                (u, d, "gamma")
            } else {
                continue;
            };

            // Update stats
            {
                let mut stats = self.stats.write().await;
                stats
                    .current_up_prices
                    .insert(key.to_uppercase(), up_price);
                stats
                    .current_down_prices
                    .insert(key.to_uppercase(), down_price);
            }

            // Record price history (bounded to ~15 min at 5s intervals)
            state.price_history.push((now_ms, up_price));
            if state.price_history.len() > 200 {
                state.price_history.remove(0);
            }

            // Skip if already emitted this window
            if state.signal_emitted {
                continue;
            }

            // Check displacement
            let midpoint = dec!(0.50);
            let displacement = if up_price > midpoint {
                up_price - midpoint
            } else {
                midpoint - up_price
            };

            if displacement < self.config.min_displacement {
                debug!(
                    coin = state.coin.slug_prefix(),
                    up_price = %up_price,
                    displacement = %displacement,
                    min = %self.config.min_displacement,
                    source,
                    "Displacement below threshold"
                );
                continue;
            }

            // Determine direction
            let (direction, entry_price, entry_token_id) = if up_price > midpoint {
                (Direction::Up, up_price, state.up_token_id.clone())
            } else {
                (Direction::Down, down_price, state.down_token_id.clone())
            };

            // Direction filter
            let direction_allowed = match self.config.direction_filter {
                DirectionFilter::Both => true,
                DirectionFilter::DownOnly => direction == Direction::Down,
                DirectionFilter::UpOnly => direction == Direction::Up,
            };

            // Check if mean-reversion can rescue a blocked candidate.
            // UP direction during bearish macro → candidate can override direction+regime filters
            // if enough coins agree (checked in Pass 3).
            // Suppressed when consecutive all-DOWN streak >= threshold (accelerating downtrend).
            let trend_matches = if self.config.trend_following {
                let macro_trend = self.macro_trend.unwrap_or(MarketRegime::Neutral);
                let streak_ok = self.config.mean_reversion_max_streak == 0
                    || self.down_streak < self.config.mean_reversion_max_streak;
                match (macro_trend, direction) {
                    (MarketRegime::Bearish, Direction::Up) if streak_ok => true,
                    (MarketRegime::Bearish, Direction::Up) => {
                        info!(
                            coin = state.coin.slug_prefix(),
                            down_streak = self.down_streak,
                            threshold = self.config.mean_reversion_max_streak,
                            "MEAN-REVERSION OVERRIDE: suppressed by DOWN streak"
                        );
                        false
                    }
                    _ => false,
                }
            } else {
                false
            };

            // Regime filter
            let regime_allowed = if self.config.regime_filter != RegimeFilter::None {
                let coin_key = state.coin.slug_prefix().to_string();
                let regime = self
                    .regime_cache
                    .get(&coin_key)
                    .copied()
                    .unwrap_or(MarketRegime::Neutral);
                self.config.regime_filter.allows(regime)
            } else {
                true
            };

            // Determine candidate status
            let (regime_blocked, trend_override);
            if direction_allowed && regime_allowed {
                // Normal candidate — passes both filters
                regime_blocked = false;
                trend_override = false;
            } else if trend_matches {
                // Blocked by direction or regime filter, but rescued by macro trend.
                // Will be validated in Pass 3 (requires 3+ coin agreement).
                let coin_key = state.coin.slug_prefix().to_string();
                let regime = self
                    .regime_cache
                    .get(&coin_key)
                    .copied()
                    .unwrap_or(MarketRegime::Neutral);
                info!(
                    coin = state.coin.slug_prefix(),
                    direction = %direction,
                    regime = %regime,
                    macro_trend = %self.macro_trend.unwrap_or(MarketRegime::Neutral),
                    direction_allowed,
                    regime_allowed,
                    "MEAN-REVERSION OVERRIDE: candidate rescued by bearish macro trend (pending 3+ coin agreement)"
                );
                regime_blocked = false;
                trend_override = true;
            } else if !direction_allowed {
                debug!(
                    coin = state.coin.slug_prefix(),
                    direction = %direction,
                    filter = %self.config.direction_filter,
                    "DIRECTION FILTER: skipping"
                );
                continue;
            } else {
                // Direction allowed but regime blocked — can be overridden by 4-coin agreement
                let coin_key = state.coin.slug_prefix().to_string();
                let regime = self
                    .regime_cache
                    .get(&coin_key)
                    .copied()
                    .unwrap_or(MarketRegime::Neutral);
                info!(
                    coin = state.coin.slug_prefix(),
                    direction = %direction,
                    regime = %regime,
                    filter = %self.config.regime_filter,
                    "REGIME FILTER: blocked (may be overridden by 4-coin agreement)"
                );
                regime_blocked = true;
                trend_override = false;
            }

            // Check max entry price
            if entry_price > self.config.max_entry_price {
                debug!(
                    coin = state.coin.slug_prefix(),
                    entry_price = %entry_price,
                    max = %self.config.max_entry_price,
                    "Entry price too high"
                );
                continue;
            }

            // Calculate win probability from calibrated model
            let displacement_f64 = displacement.to_f64().unwrap_or(0.0);
            let win_probability = displacement_to_win_prob(displacement_f64);
            let entry_price_f64 = entry_price.to_f64().unwrap_or(0.5);
            let estimated_edge = win_probability - entry_price_f64;

            if estimated_edge <= 0.0 {
                debug!(
                    coin = state.coin.slug_prefix(),
                    win_prob = format!("{:.3}", win_probability),
                    entry_price = %entry_price,
                    edge = format!("{:.4}", estimated_edge),
                    "No positive edge"
                );
                continue;
            }

            let timestamp = Utc::now();

            // Look up current regime for this coin (if available)
            let coin_regime = self
                .regime_cache
                .get(&state.coin.slug_prefix().to_string())
                .map(|r| r.to_string());

            let signal = DirectionalSignal {
                coin: state.coin.slug_prefix().to_string(),
                direction,
                entry_token_id,
                entry_price,
                spot_price: 0.0,
                reference_price: 0.50,
                delta_pct: displacement_f64,
                confidence: win_probability,
                win_probability,
                estimated_edge,
                time_remaining_secs: 0,
                timestamp,
                regime: coin_regime,
            };

            candidates.push(CoinCandidate {
                index: idx,
                direction,
                signal,
                displacement,
                source,
                regime_blocked,
                trend_override,
            });
        }

        // ── Pass 2: agreement filter + emit ──
        let survivors: Vec<CoinCandidate> = if self.config.require_agreement && !candidates.is_empty() {
            // Collect all active directions: new candidates + already-emitted coins
            let mut has_up = false;
            let mut has_down = false;

            // Already-emitted directions this window
            for state in coin_states.iter() {
                match state.emitted_direction {
                    Some(Direction::Up) => has_up = true,
                    Some(Direction::Down) => has_down = true,
                    None => {}
                }
            }

            // Candidate directions
            for c in &candidates {
                match c.direction {
                    Direction::Up => has_up = true,
                    Direction::Down => has_down = true,
                }
            }

            if has_up && has_down {
                // Disagreement — count directions among candidates only to pick majority
                let up_count = candidates.iter().filter(|c| c.direction == Direction::Up).count();
                let down_count = candidates.iter().filter(|c| c.direction == Direction::Down).count();

                // If any already-emitted direction exists, that direction is "locked in"
                let locked_direction = coin_states.iter().find_map(|s| s.emitted_direction);

                let kept: Vec<CoinCandidate> = if let Some(locked) = locked_direction {
                    // Keep only candidates matching the already-emitted direction
                    let skipped: Vec<&CoinCandidate> = candidates.iter()
                        .filter(|c| c.direction != locked)
                        .collect();
                    for c in &skipped {
                        info!(
                            coin = c.signal.coin,
                            direction = %c.direction,
                            locked_direction = %locked,
                            "AGREEMENT FILTER: skipping — disagrees with already-emitted direction"
                        );
                    }
                    candidates.into_iter().filter(|c| c.direction == locked).collect()
                } else if up_count == down_count {
                    // Tied — skip all
                    for c in &candidates {
                        info!(
                            coin = c.signal.coin,
                            direction = %c.direction,
                            "AGREEMENT FILTER: skipping — tied directions, no consensus"
                        );
                    }
                    Vec::new()
                } else {
                    // Keep majority direction
                    let majority = if up_count > down_count {
                        Direction::Up
                    } else {
                        Direction::Down
                    };
                    let skipped: Vec<&CoinCandidate> = candidates.iter()
                        .filter(|c| c.direction != majority)
                        .collect();
                    for c in &skipped {
                        info!(
                            coin = c.signal.coin,
                            direction = %c.direction,
                            majority_direction = %majority,
                            "AGREEMENT FILTER: skipping — minority direction"
                        );
                    }
                    candidates.into_iter().filter(|c| c.direction == majority).collect()
                };

                kept
            } else {
                // All agree (or solo coin) — pass through
                candidates
            }
        } else {
            // Agreement filter disabled — pass through all candidates
            candidates
        };

        // ── Pass 3a: mean-reversion override ──
        // Validate trend_override candidates: require 3+ coins displaced in the
        // candidate direction (UP during bearish macro). If not enough agreement, drop them.
        let total_coins = self.config.coins.len();
        let survivors: Vec<CoinCandidate> = if survivors.iter().any(|c| c.trend_override) {
            let macro_trend = self.macro_trend.unwrap_or(MarketRegime::Neutral);
            let trend_direction = survivors
                .iter()
                .find(|c| c.trend_override)
                .map(|c| c.direction);

            if let Some(expected_dir) = trend_direction {
                // Count coins displaced in the trend direction:
                // new candidates + already-emitted coins with matching direction
                let already_emitted_matching = coin_states
                    .iter()
                    .filter(|s| s.emitted_direction == Some(expected_dir))
                    .count();
                let new_matching = survivors
                    .iter()
                    .filter(|c| c.direction == expected_dir)
                    .count();
                let total_matching = already_emitted_matching + new_matching;
                // Require 75% of configured coins (3 of 4, 4 of 5, etc.)
                let min_required: usize = ((total_coins * 3) + 3) / 4;

                if total_matching >= min_required {
                    info!(
                        macro_trend = %macro_trend,
                        trend_direction = %expected_dir,
                        displaced_coins = total_matching,
                        min_required = min_required,
                        "MEAN-REVERSION OVERRIDE: 3+ coins confirm reversal — overriding filters"
                    );
                    survivors
                } else {
                    // Not enough agreement — drop only trend_override candidates
                    for c in survivors.iter().filter(|c| c.trend_override) {
                        info!(
                            coin = c.signal.coin,
                            direction = %c.direction,
                            macro_trend = %macro_trend,
                            displaced_coins = total_matching,
                            min_required = min_required,
                            "MEAN-REVERSION OVERRIDE: insufficient agreement — dropping"
                        );
                    }
                    survivors.into_iter().filter(|c| !c.trend_override).collect()
                }
            } else {
                // Macro trend is neutral — drop trend_override candidates
                for c in survivors.iter().filter(|c| c.trend_override) {
                    info!(
                        coin = c.signal.coin,
                        direction = %c.direction,
                        "MEAN-REVERSION OVERRIDE: macro trend is NEUTRAL — dropping"
                    );
                }
                survivors.into_iter().filter(|c| !c.trend_override).collect()
            }
        } else {
            survivors
        };

        // ── Pass 3b: regime override (4-coin agreement) ──
        // When ALL configured coins agree on direction (displaced same way),
        // override the regime filter for blocked coins.
        let survivors: Vec<CoinCandidate> = if survivors.iter().any(|c| c.regime_blocked) {
            let same_direction_count = survivors.len();
            if same_direction_count >= total_coins && total_coins >= 4 {
                for c in survivors.iter().filter(|c| c.regime_blocked) {
                    info!(
                        coin = c.signal.coin,
                        direction = %c.direction,
                        displaced_coins = same_direction_count,
                        "REGIME OVERRIDE: 4-coin agreement overrides regime filter"
                    );
                }
                survivors
            } else {
                for c in survivors.iter().filter(|c| c.regime_blocked) {
                    info!(
                        coin = c.signal.coin,
                        direction = %c.direction,
                        displaced_coins = same_direction_count,
                        total_coins = total_coins,
                        "REGIME FILTER: skipping (no 4-coin override)"
                    );
                }
                survivors.into_iter().filter(|c| !c.regime_blocked).collect()
            }
        } else {
            survivors
        };

        // Emit surviving candidates
        for candidate in survivors {
            let state = &mut coin_states[candidate.index];
            let duration_label = self.config.market_duration.slug_label();

            info!(
                coin = candidate.signal.coin,
                duration = duration_label,
                direction = %candidate.signal.direction,
                displacement = %candidate.displacement,
                win_prob = format!("{:.3}", candidate.signal.win_probability),
                edge = format!("{:.4}", candidate.signal.estimated_edge),
                entry_price = %candidate.signal.entry_price,
                price_source = candidate.source,
                "CLOB TIMING SIGNAL ({})", duration_label
            );

            state.signal_emitted = true;
            state.emitted_direction = Some(candidate.direction);

            {
                let mut stats = self.stats.write().await;
                stats.signals_emitted += 1;
                *stats
                    .signals_by_coin
                    .entry(candidate.signal.coin.clone())
                    .or_insert(0) += 1;
                stats.last_signal_at = Some(candidate.signal.timestamp);
            }

            if self.signal_tx.send(candidate.signal).await.is_err() {
                warn!("Signal channel closed");
                return Err(ClobTimingRunnerError::Stopped);
            }
        }

        Ok(())
    }
}

/// Calculates the start of the current window for a given timestamp and duration.
fn window_start_for_timestamp(timestamp_ms: i64, window_duration_ms: i64) -> i64 {
    (timestamp_ms / window_duration_ms) * window_duration_ms
}

/// Calibrated win probability model based on CLOB displacement (ETH-tuned).
///
/// Data points from ETH analysis:
/// - 5c displacement -> 72% win rate
/// - 10c displacement -> 77% win rate
/// - 15c displacement -> 80% win rate
/// - 20c displacement -> 84% win rate
///
/// Linear fit: wp = 0.70 + displacement * 0.56, clamped to [0.55, 0.95].
fn displacement_to_win_prob(displacement: f64) -> f64 {
    let wp = 0.70 + displacement * 0.56;
    wp.clamp(0.55, 0.95)
}

/// Detects which coin a market belongs to from its question text.
///
/// Matches case-insensitively against ticker symbols and full names.
fn detect_coin_from_question(question: &str) -> Option<Coin> {
    let q = question.to_lowercase();
    if q.contains("btc") || q.contains("bitcoin") {
        Some(Coin::Btc)
    } else if q.contains("eth") || q.contains("ethereum") {
        Some(Coin::Eth)
    } else if q.contains("sol") || q.contains("solana") {
        Some(Coin::Sol)
    } else if q.contains("xrp") || q.contains("ripple") {
        Some(Coin::Xrp)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // =========================================================================
    // Config Tests
    // =========================================================================

    #[test]
    fn test_config_default() {
        let config = ClobTimingConfig::default();
        assert_eq!(config.coins.len(), 2);
        assert_eq!(config.market_duration, MarketDuration::FifteenMin);
        assert_eq!(config.observation_start_secs, 150);
        assert_eq!(config.observation_end_secs, 300);
        assert_eq!(config.min_displacement, dec!(0.15));
        assert_eq!(config.max_entry_price, dec!(0.85));
        assert_eq!(config.poll_interval_secs, 5);
        assert_eq!(config.excluded_hours_utc, vec![4, 9, 21, 22, 23]);
        assert!(!config.require_agreement);
        assert_eq!(config.direction_filter, DirectionFilter::Both);
        assert_eq!(config.regime_filter, RegimeFilter::None);
        assert_eq!(config.regime_lookback, 4);
        assert!(!config.trend_following);
    }

    #[test]
    fn test_config_for_5min() {
        let config = ClobTimingConfig::for_5min();
        assert_eq!(config.market_duration, MarketDuration::FiveMin);
        assert_eq!(config.coins, vec![Coin::Eth, Coin::Sol, Coin::Xrp]);
        assert_eq!(config.observation_start_secs, 60);
        assert_eq!(config.observation_end_secs, 150);
        assert_eq!(config.min_displacement, dec!(0.05));
        assert_eq!(config.max_entry_price, dec!(0.75));
        assert_eq!(config.excluded_hours_utc, vec![2, 7, 10]);
        assert_eq!(config.poll_interval_secs, 5);
    }

    #[test]
    fn test_excluded_hours_config() {
        let config = ClobTimingConfig {
            excluded_hours_utc: vec![0, 6, 12],
            ..Default::default()
        };
        assert_eq!(config.excluded_hours_utc, vec![0, 6, 12]);
        assert!(!config.excluded_hours_utc.contains(&4));

        let empty_config = ClobTimingConfig {
            excluded_hours_utc: vec![],
            ..Default::default()
        };
        assert!(empty_config.excluded_hours_utc.is_empty());
    }

    #[test]
    fn test_runner_creation() {
        let config = ClobTimingConfig::default();
        let (runner, _rx, _book_source) = ClobTimingRunner::new(config, None);
        assert!(!runner.should_stop.load(Ordering::SeqCst));
    }

    #[test]
    fn test_stop_handle() {
        let config = ClobTimingConfig::default();
        let (runner, _rx, _book_source) = ClobTimingRunner::new(config, None);
        let stop = runner.stop_handle();
        stop.store(true, Ordering::SeqCst);
        assert!(runner.should_stop.load(Ordering::SeqCst));
    }

    #[test]
    fn test_stats_default() {
        let stats = ClobTimingRunnerStats::default();
        assert_eq!(stats.checks_performed, 0);
        assert_eq!(stats.signals_emitted, 0);
        assert_eq!(stats.windows_seen, 0);
    }

    // =========================================================================
    // Window Start Calculation
    // =========================================================================

    #[test]
    fn test_window_start_at_boundary() {
        // Exactly at a 15-min boundary
        let ts = 15 * 60 * 1000; // 15 min in ms
        let window_15m = 15 * 60 * 1000;
        assert_eq!(window_start_for_timestamp(ts, window_15m), ts);
    }

    #[test]
    fn test_window_start_mid_window() {
        // 7.5 minutes into a window starting at 15 min
        let window_start = 15 * 60 * 1000_i64;
        let ts = window_start + 7 * 60 * 1000 + 30 * 1000;
        let window_15m = 15 * 60 * 1000;
        assert_eq!(window_start_for_timestamp(ts, window_15m), window_start);
    }

    #[test]
    fn test_window_start_just_before_boundary() {
        // 1ms before the 30-min boundary
        let ts = 30 * 60 * 1000 - 1;
        let window_15m = 15 * 60 * 1000;
        assert_eq!(window_start_for_timestamp(ts, window_15m), 15 * 60 * 1000);
    }

    #[test]
    fn test_window_start_5min() {
        let window_5m = 5 * 60 * 1000;
        // Exactly at a 5-min boundary
        let ts = 5 * 60 * 1000;
        assert_eq!(window_start_for_timestamp(ts, window_5m), ts);

        // 2.5 minutes into a 5-min window
        let ts = 5 * 60 * 1000 + 150_000;
        assert_eq!(window_start_for_timestamp(ts, window_5m), 5 * 60 * 1000);

        // Just before next 5-min boundary
        let ts = 10 * 60 * 1000 - 1;
        assert_eq!(window_start_for_timestamp(ts, window_5m), 5 * 60 * 1000);
    }

    // =========================================================================
    // Win Probability Model
    // =========================================================================

    #[test]
    fn test_win_prob_at_5c() {
        let wp = displacement_to_win_prob(0.05);
        // 0.70 + 0.05 * 0.56 = 0.728
        assert!((wp - 0.728).abs() < 0.01, "Expected ~0.728, got {}", wp);
    }

    #[test]
    fn test_win_prob_at_10c() {
        let wp = displacement_to_win_prob(0.10);
        // 0.70 + 0.10 * 0.56 = 0.756
        assert!((wp - 0.756).abs() < 0.01, "Expected ~0.756, got {}", wp);
    }

    #[test]
    fn test_win_prob_at_15c() {
        let wp = displacement_to_win_prob(0.15);
        // 0.70 + 0.15 * 0.56 = 0.784
        assert!((wp - 0.784).abs() < 0.01, "Expected ~0.784, got {}", wp);
    }

    #[test]
    fn test_win_prob_at_20c() {
        let wp = displacement_to_win_prob(0.20);
        // 0.70 + 0.20 * 0.56 = 0.812
        assert!((wp - 0.812).abs() < 0.01, "Expected ~0.812, got {}", wp);
    }

    #[test]
    fn test_win_prob_clamped_low() {
        let wp = displacement_to_win_prob(0.0);
        assert!(wp >= 0.55, "Should clamp at 0.55, got {}", wp);
    }

    #[test]
    fn test_win_prob_clamped_high() {
        let wp = displacement_to_win_prob(0.50);
        assert!(wp <= 0.95, "Should clamp at 0.95, got {}", wp);
    }

    // =========================================================================
    // Coin Detection
    // =========================================================================

    #[test]
    fn test_detect_coin_from_question() {
        assert_eq!(
            detect_coin_from_question("Will BTC go up in the next 15 minutes?"),
            Some(Coin::Btc)
        );
        assert_eq!(
            detect_coin_from_question("ETH price movement"),
            Some(Coin::Eth)
        );
        assert_eq!(
            detect_coin_from_question("Solana next 15m"),
            Some(Coin::Sol)
        );
        assert_eq!(
            detect_coin_from_question("XRP updown"),
            Some(Coin::Xrp)
        );
        assert_eq!(detect_coin_from_question("Random market"), None);
    }

    // =========================================================================
    // Once-Per-Window Enforcement
    // =========================================================================

    #[test]
    fn test_signal_emitted_flag() {
        let mut state = CoinWindowState {
            coin: Coin::Btc,
            up_token_id: "up-123".to_string(),
            down_token_id: "down-456".to_string(),
            signal_emitted: false,
            emitted_direction: None,
            price_history: Vec::new(),
        };

        assert!(!state.signal_emitted);
        state.signal_emitted = true;
        assert!(state.signal_emitted);
    }

    // =========================================================================
    // Direction Filter
    // =========================================================================

    #[test]
    fn test_direction_filter_parse() {
        assert_eq!("both".parse::<DirectionFilter>().unwrap(), DirectionFilter::Both);
        assert_eq!("down-only".parse::<DirectionFilter>().unwrap(), DirectionFilter::DownOnly);
        assert_eq!("down".parse::<DirectionFilter>().unwrap(), DirectionFilter::DownOnly);
        assert_eq!("up-only".parse::<DirectionFilter>().unwrap(), DirectionFilter::UpOnly);
        assert_eq!("up".parse::<DirectionFilter>().unwrap(), DirectionFilter::UpOnly);
        assert!("invalid".parse::<DirectionFilter>().is_err());
    }

    #[test]
    fn test_direction_filter_display() {
        assert_eq!(DirectionFilter::Both.to_string(), "both");
        assert_eq!(DirectionFilter::DownOnly.to_string(), "down-only");
        assert_eq!(DirectionFilter::UpOnly.to_string(), "up-only");
    }

    // =========================================================================
    // Regime Filter
    // =========================================================================

    #[test]
    fn test_regime_filter_parse() {
        assert_eq!("none".parse::<RegimeFilter>().unwrap(), RegimeFilter::None);
        assert_eq!("non-bearish".parse::<RegimeFilter>().unwrap(), RegimeFilter::NonBearish);
        assert_eq!("non-bullish".parse::<RegimeFilter>().unwrap(), RegimeFilter::NonBullish);
        assert_eq!("bullish-only".parse::<RegimeFilter>().unwrap(), RegimeFilter::BullishOnly);
        assert_eq!("bullish".parse::<RegimeFilter>().unwrap(), RegimeFilter::BullishOnly);
        assert_eq!("bearish-only".parse::<RegimeFilter>().unwrap(), RegimeFilter::BearishOnly);
        assert_eq!("bearish".parse::<RegimeFilter>().unwrap(), RegimeFilter::BearishOnly);
        assert!("invalid".parse::<RegimeFilter>().is_err());
    }

    #[test]
    fn test_regime_filter_allows() {
        // None allows everything
        assert!(RegimeFilter::None.allows(MarketRegime::Bullish));
        assert!(RegimeFilter::None.allows(MarketRegime::Bearish));
        assert!(RegimeFilter::None.allows(MarketRegime::Neutral));

        // NonBearish blocks bearish only
        assert!(RegimeFilter::NonBearish.allows(MarketRegime::Bullish));
        assert!(!RegimeFilter::NonBearish.allows(MarketRegime::Bearish));
        assert!(RegimeFilter::NonBearish.allows(MarketRegime::Neutral));

        // NonBullish blocks bullish only
        assert!(!RegimeFilter::NonBullish.allows(MarketRegime::Bullish));
        assert!(RegimeFilter::NonBullish.allows(MarketRegime::Bearish));
        assert!(RegimeFilter::NonBullish.allows(MarketRegime::Neutral));

        // BullishOnly allows only bullish
        assert!(RegimeFilter::BullishOnly.allows(MarketRegime::Bullish));
        assert!(!RegimeFilter::BullishOnly.allows(MarketRegime::Bearish));
        assert!(!RegimeFilter::BullishOnly.allows(MarketRegime::Neutral));

        // BearishOnly allows only bearish
        assert!(!RegimeFilter::BearishOnly.allows(MarketRegime::Bullish));
        assert!(RegimeFilter::BearishOnly.allows(MarketRegime::Bearish));
        assert!(!RegimeFilter::BearishOnly.allows(MarketRegime::Neutral));
    }

    #[test]
    fn test_regime_filter_display() {
        assert_eq!(RegimeFilter::None.to_string(), "none");
        assert_eq!(RegimeFilter::NonBearish.to_string(), "non-bearish");
        assert_eq!(RegimeFilter::NonBullish.to_string(), "non-bullish");
        assert_eq!(RegimeFilter::BullishOnly.to_string(), "bullish-only");
        assert_eq!(RegimeFilter::BearishOnly.to_string(), "bearish-only");
    }

    #[test]
    fn test_config_with_filters() {
        let config = ClobTimingConfig {
            direction_filter: DirectionFilter::DownOnly,
            regime_filter: RegimeFilter::NonBearish,
            regime_lookback: 6,
            ..Default::default()
        };
        assert_eq!(config.direction_filter, DirectionFilter::DownOnly);
        assert_eq!(config.regime_filter, RegimeFilter::NonBearish);
        assert_eq!(config.regime_lookback, 6);
        assert!(!config.trend_following);
    }

    #[test]
    fn test_config_trend_following() {
        let config = ClobTimingConfig {
            trend_following: true,
            ..Default::default()
        };
        assert!(config.trend_following);
        // Trend following replaces direction/regime filters at runtime,
        // but the config fields can still be set for fallback
        assert_eq!(config.direction_filter, DirectionFilter::Both);
        assert_eq!(config.regime_filter, RegimeFilter::None);
    }
}
