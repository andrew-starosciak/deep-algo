//! Directional executor: bridges signals to execution with Kelly sizing,
//! settlement tracking, and a live dashboard.
//!
//! # Architecture
//!
//! ```text
//! DirectionalSignal (from runner)
//!         │
//!         ▼
//! DirectionalExecutor
//! ├── Observe mode: log only
//! ├── Check position limits
//! ├── Kelly size → FOK order
//! ├── Track pending settlements
//! └── Render dashboard (or log in verbose mode)
//! ```

use crate::arbitrage::clob_timing_runner::{ClobTimingRunnerStats, SharedBookSource};
use crate::arbitrage::directional_detector::{Direction, DirectionalSignal};
use crate::arbitrage::directional_runner::DirectionalRunnerStats;
use crate::arbitrage::execution::{
    ExecutionError, OrderParams, OrderStatus, PolymarketExecutor,
};
use crate::models::{Coin, MarketDuration};
use crate::GammaClient;
use algo_trade_data::chainlink::ChainlinkWindowTracker;
use chrono::{DateTime, Utc};
use rust_decimal::Decimal;
use rust_decimal_macros::dec;
use serde::{Deserialize, Serialize};
use sqlx::PgPool;
use std::collections::VecDeque;
use std::str::FromStr;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use thiserror::Error;
use tokio::sync::{mpsc, RwLock};
use tracing::{debug, error, info, warn};

// =============================================================================
// Errors
// =============================================================================

/// Errors from the directional executor.
#[derive(Error, Debug)]
pub enum DirectionalExecutorError {
    /// Execution error from underlying executor.
    #[error("Execution error: {0}")]
    Execution(#[from] ExecutionError),

    /// Signal channel closed.
    #[error("Signal channel closed")]
    ChannelClosed,

    /// Configuration error.
    #[error("Configuration error: {0}")]
    Config(String),
}

// =============================================================================
// Configuration
// =============================================================================

/// Configuration for the directional executor.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DirectionalExecutorConfig {
    /// Kelly fraction (0.0 to 1.0). Default: 0.25 (quarter Kelly).
    pub kelly_fraction: f64,

    /// Fixed bet size in USDC (overrides Kelly if set).
    pub fixed_bet_size: Option<Decimal>,

    /// Minimum bet size in USDC.
    pub min_bet_size: Decimal,

    /// Maximum bet size in USDC.
    pub max_bet_size: Decimal,

    /// Minimum edge required to execute (0.0 to 1.0).
    pub min_edge: f64,

    /// Maximum position (cost) per 15-minute window.
    pub max_position_per_window: Decimal,

    /// Maximum number of trades per 15-minute window.
    pub max_trades_per_window: u32,

    /// Observe mode: log signals but don't execute.
    pub observe_mode: bool,

    /// Fee rate on winning trades (e.g., 0.02 = 2%).
    pub fee_rate: Decimal,

    /// Dashboard refresh interval in seconds.
    pub stats_interval_secs: u64,

    /// Settlement check interval in seconds.
    pub settlement_interval_secs: u64,

    /// Slippage added to entry price before FOK order (default: 0.05 = 5 cents).
    /// Covers bid-ask spread + latency drift from Gamma last-traded price.
    pub buy_slippage: Decimal,

    /// Number of retry attempts with FAK at progressively aggressive prices.
    /// 0 = no retry (FOK only). Default: 1.
    pub max_retries: u32,

    /// Maximum price to pay for an entry (hard cap on slippage + retries).
    /// Orders above this price are skipped entirely.
    pub max_entry_price: Decimal,

    /// Market duration for settlement window calculations (default: 15m).
    pub market_duration: MarketDuration,

    /// Use FAK as the primary order type instead of FOK.
    /// Better for thin-liquidity markets (e.g., 5m) where partial fills beat zero fills.
    pub use_fak_primary: bool,

    /// Regime-based bet size multipliers.
    /// Key = regime string ("BULLISH", "NEUTRAL", "BEARISH"), value = multiplier.
    /// Applied to fixed_bet_size or Kelly output. Default: all 1.0.
    #[serde(default)]
    pub regime_bet_multipliers: std::collections::HashMap<String, f64>,
}

impl Default for DirectionalExecutorConfig {
    fn default() -> Self {
        Self {
            kelly_fraction: 0.25,
            fixed_bet_size: None,
            min_bet_size: dec!(5),
            max_bet_size: dec!(10),
            min_edge: 0.03,
            max_position_per_window: dec!(200),
            max_trades_per_window: 1,
            observe_mode: false,
            fee_rate: dec!(0.10),
            stats_interval_secs: 5,
            settlement_interval_secs: 30,
            buy_slippage: dec!(0.05),
            max_retries: 1,
            max_entry_price: dec!(0.85),
            market_duration: MarketDuration::FifteenMin,
            use_fak_primary: false,
            regime_bet_multipliers: std::collections::HashMap::new(),
        }
    }
}

// =============================================================================
// Trade Record
// =============================================================================

/// A record of an executed directional trade.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DirectionalTradeRecord {
    /// Unique trade ID.
    pub trade_id: String,
    /// Coin traded.
    pub coin: String,
    /// Direction.
    pub direction: Direction,
    /// Token ID bought.
    pub token_id: String,
    /// Entry price paid per share.
    pub entry_price: Decimal,
    /// Number of shares bought.
    pub shares: Decimal,
    /// Total cost (entry_price * shares).
    pub cost: Decimal,
    /// Order status.
    pub status: OrderStatus,
    /// Estimated edge at signal time.
    pub estimated_edge: f64,
    /// Win probability at signal time.
    pub win_probability: f64,
    /// Spot delta at signal time.
    pub delta_pct: f64,
    /// Signal timestamp.
    pub signal_timestamp: DateTime<Utc>,
    /// Execution timestamp.
    pub execution_timestamp: DateTime<Utc>,
    /// Settlement result (None if pending).
    pub settlement: Option<SettlementResult>,
}

/// Result of a settlement.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SettlementResult {
    /// Whether the trade won.
    pub won: bool,
    /// P&L for this trade.
    pub pnl: Decimal,
    /// Settlement timestamp.
    pub settled_at: DateTime<Utc>,
}

// =============================================================================
// Window Position Tracking
// =============================================================================

/// Tracks position limits per 15-minute window.
#[derive(Debug, Clone, Default)]
struct WindowTracker {
    /// Window start time (ms).
    window_start_ms: i64,
    /// Total cost committed this window.
    total_cost: Decimal,
    /// Number of trades this window.
    trade_count: u32,
}

impl WindowTracker {
    /// Resets for a new window.
    fn reset(&mut self, window_start_ms: i64) {
        self.window_start_ms = window_start_ms;
        self.total_cost = Decimal::ZERO;
        self.trade_count = 0;
    }

    /// Records a trade.
    fn record_trade(&mut self, cost: Decimal) {
        self.total_cost += cost;
        self.trade_count += 1;
    }

    /// Checks if we can trade more this window.
    fn can_trade(&self, max_cost: Decimal, max_trades: u32) -> bool {
        self.total_cost < max_cost && self.trade_count < max_trades
    }
}

// =============================================================================
// Kelly Sizer (duplicated from auto_executor to avoid coupling)
// =============================================================================

/// Calculates position size using Kelly criterion for directional bets.
struct KellySizer {
    fraction: f64,
    min_size: Decimal,
    max_size: Decimal,
}

impl KellySizer {
    fn new(fraction: f64, min_size: Decimal, max_size: Decimal) -> Self {
        Self {
            fraction: fraction.clamp(0.0, 1.0),
            min_size,
            max_size,
        }
    }

    /// Calculates bet size.
    ///
    /// For directional bets: f* = (win_prob - price) / (1 - price) * kelly_fraction
    fn size(&self, win_prob: f64, price: Decimal, bankroll: Decimal) -> Option<Decimal> {
        let price_f64 = price.to_string().parse::<f64>().unwrap_or(0.5);

        if price_f64 <= 0.0 || price_f64 >= 1.0 {
            return None;
        }

        // Net odds: b = (1 - price) / price
        let b = (1.0 - price_f64) / price_f64;

        // Full Kelly: f* = (p(b+1) - 1) / b
        let full_kelly = (win_prob * (b + 1.0) - 1.0) / b;

        if full_kelly <= 0.0 {
            return None;
        }

        let kelly_fraction = full_kelly * self.fraction;
        let bankroll_f64 = bankroll.to_string().parse::<f64>().unwrap_or(0.0);
        let bet_f64 = bankroll_f64 * kelly_fraction;

        let bet = Decimal::from_f64_retain(bet_f64)?;

        if bet < self.min_size {
            return None;
        }

        Some(bet.min(self.max_size).min(bankroll))
    }
}

// =============================================================================
// Executor Statistics
// =============================================================================

/// Statistics for the directional executor.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct DirectionalExecutorStats {
    /// Total signals received.
    pub signals_received: u64,
    /// Signals skipped (observe mode, limits, etc.).
    pub signals_skipped: u64,
    /// Orders attempted.
    pub orders_attempted: u64,
    /// Orders filled.
    pub orders_filled: u64,
    /// Orders rejected/failed.
    pub orders_failed: u64,
    /// Total volume traded (USDC cost).
    pub total_volume: Decimal,
    /// Trades won.
    pub wins: u64,
    /// Trades lost.
    pub losses: u64,
    /// Trades pending settlement.
    pub pending_settlements: u64,
    /// Realized P&L from settled trades.
    pub realized_pnl: Decimal,
    /// Current bankroll.
    pub current_balance: Decimal,
    /// Start time.
    pub started_at: Option<DateTime<Utc>>,
    /// Last trade time.
    pub last_trade_at: Option<DateTime<Utc>>,
}

impl DirectionalExecutorStats {
    /// Returns the win rate (0.0 to 1.0).
    pub fn win_rate(&self) -> f64 {
        let total = self.wins + self.losses;
        if total == 0 {
            return 0.0;
        }
        self.wins as f64 / total as f64
    }

    /// Returns the fill rate (0.0 to 1.0).
    pub fn fill_rate(&self) -> f64 {
        if self.orders_attempted == 0 {
            return 0.0;
        }
        self.orders_filled as f64 / self.orders_attempted as f64
    }
}

// =============================================================================
// Directional Executor
// =============================================================================

/// Directional trading executor.
///
/// Consumes signals from `DirectionalRunner`, sizes via Kelly criterion,
/// executes FOK orders, and tracks settlements.
pub struct DirectionalExecutor<E: PolymarketExecutor> {
    /// The underlying executor (paper or live).
    executor: E,
    /// Configuration.
    config: DirectionalExecutorConfig,
    /// Kelly position sizer.
    sizer: KellySizer,
    /// Window position tracker.
    window_tracker: WindowTracker,
    /// Execution statistics.
    stats: Arc<RwLock<DirectionalExecutorStats>>,
    /// Trade history.
    trades: VecDeque<DirectionalTradeRecord>,
    /// Pending settlements (trades waiting for window resolution).
    pending_settlements: Vec<DirectionalTradeRecord>,
    /// Gamma client for settlement resolution checks.
    gamma_client: GammaClient,
    /// HTTP client for CLOB price checks (fast-settle path).
    http_client: reqwest::Client,
    /// Chainlink oracle tracker for fallback settlement.
    chainlink_tracker: Arc<RwLock<ChainlinkWindowTracker>>,
    /// Runner stats (for dashboard — directional-auto mode).
    runner_stats: Option<Arc<RwLock<DirectionalRunnerStats>>>,
    /// CLOB timing runner stats (for dashboard — clob-timing mode).
    clob_timing_stats: Option<Arc<RwLock<ClobTimingRunnerStats>>>,
    /// Dashboard title (overridable per strategy).
    dashboard_title: String,
    /// Stop flag.
    should_stop: Arc<AtomicBool>,
    /// Trade counter for ID generation.
    trade_counter: u64,
    /// Database pool for persistence (None = in-memory only).
    db_pool: Option<PgPool>,
    /// Session identifier for grouping trades.
    session_id: String,
    /// Trading mode string (paper/live/observe).
    mode: String,
    /// Shared WebSocket book source for instant best_ask lookups.
    book_source: Option<SharedBookSource>,
}

impl<E: PolymarketExecutor> DirectionalExecutor<E> {
    /// Creates a new directional executor (in-memory only, no persistence).
    pub fn new(executor: E, config: DirectionalExecutorConfig) -> Self {
        let sizer = KellySizer::new(
            config.kelly_fraction,
            config.min_bet_size,
            config.max_bet_size,
        );

        let session_id = format!("dir-{}", Utc::now().format("%Y%m%d-%H%M%S"));

        let rpc_url = std::env::var("POLYGON_RPC_URL")
            .unwrap_or_else(|_| "https://polygon-rpc.com".to_string());

        Self {
            executor,
            config,
            sizer,
            window_tracker: WindowTracker::default(),
            stats: Arc::new(RwLock::new(DirectionalExecutorStats::default())),
            trades: VecDeque::with_capacity(100),
            pending_settlements: Vec::new(),
            gamma_client: GammaClient::new(),
            http_client: reqwest::Client::new(),
            chainlink_tracker: Arc::new(RwLock::new(ChainlinkWindowTracker::new(&rpc_url))),
            runner_stats: None,
            clob_timing_stats: None,
            dashboard_title: "Directional Trading Bot".to_string(),
            should_stop: Arc::new(AtomicBool::new(false)),
            trade_counter: 0,
            db_pool: None,
            session_id,
            mode: "paper".to_string(),
            book_source: None,
        }
    }

    /// Creates a new directional executor with database persistence.
    pub fn with_persistence(
        executor: E,
        config: DirectionalExecutorConfig,
        db_pool: PgPool,
        session_id: Option<String>,
        mode: String,
    ) -> Self {
        let sizer = KellySizer::new(
            config.kelly_fraction,
            config.min_bet_size,
            config.max_bet_size,
        );

        let session_id =
            session_id.unwrap_or_else(|| format!("dir-{}", Utc::now().format("%Y%m%d-%H%M%S")));

        let rpc_url = std::env::var("POLYGON_RPC_URL")
            .unwrap_or_else(|_| "https://polygon-rpc.com".to_string());

        Self {
            executor,
            config,
            sizer,
            window_tracker: WindowTracker::default(),
            stats: Arc::new(RwLock::new(DirectionalExecutorStats::default())),
            trades: VecDeque::with_capacity(100),
            pending_settlements: Vec::new(),
            gamma_client: GammaClient::new(),
            http_client: reqwest::Client::new(),
            chainlink_tracker: Arc::new(RwLock::new(ChainlinkWindowTracker::new(&rpc_url))),
            runner_stats: None,
            clob_timing_stats: None,
            dashboard_title: "Directional Trading Bot".to_string(),
            should_stop: Arc::new(AtomicBool::new(false)),
            trade_counter: 0,
            db_pool: Some(db_pool),
            session_id,
            mode,
            book_source: None,
        }
    }

    /// Sets a shared WebSocket book source for instant best_ask lookups.
    ///
    /// When set, the executor reads order book data from the live WebSocket feed
    /// instead of making a REST API call, reducing order placement latency by
    /// ~200-500ms.
    pub fn set_book_source(&mut self, source: SharedBookSource) {
        self.book_source = Some(source);
    }

    /// Sets the runner stats handle for dashboard display (directional-auto mode).
    pub fn set_runner_stats(&mut self, stats: Arc<RwLock<DirectionalRunnerStats>>) {
        self.runner_stats = Some(stats);
    }

    /// Sets the CLOB timing runner stats handle for dashboard display.
    pub fn set_clob_timing_stats(&mut self, stats: Arc<RwLock<ClobTimingRunnerStats>>) {
        self.clob_timing_stats = Some(stats);
    }

    /// Overrides the dashboard title (e.g., "CLOB Timing Strategy").
    pub fn set_dashboard_title(&mut self, title: impl Into<String>) {
        self.dashboard_title = title.into();
    }

    /// Returns the executor stats handle.
    #[must_use]
    pub fn stats(&self) -> Arc<RwLock<DirectionalExecutorStats>> {
        Arc::clone(&self.stats)
    }

    /// Returns a handle to stop the executor.
    #[must_use]
    pub fn stop_handle(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.should_stop)
    }

    /// Runs the executor main loop.
    ///
    /// Consumes signals from the channel, executes orders, checks settlements,
    /// and renders the dashboard on a timer.
    pub async fn run(
        &mut self,
        mut signal_rx: mpsc::Receiver<DirectionalSignal>,
    ) -> Result<(), DirectionalExecutorError> {
        info!(
            observe = self.config.observe_mode,
            kelly = self.config.kelly_fraction,
            max_position = %self.config.max_position_per_window,
            max_trades = self.config.max_trades_per_window,
            "Starting directional executor"
        );

        // Initialize stats
        {
            let balance = self.executor.get_balance().await.unwrap_or(dec!(0));
            let mut stats = self.stats.write().await;
            stats.started_at = Some(Utc::now());
            stats.current_balance = balance;
        }

        // Database lifecycle: create session + load unsettled trades
        self.create_session_record().await;
        self.load_unsettled_trades().await;

        // Immediately settle any loaded trades from previous sessions
        if !self.pending_settlements.is_empty() {
            info!(
                count = self.pending_settlements.len(),
                "Running immediate settlement for loaded trades"
            );
            self.check_settlements().await;
        }

        let mut settlement_tick =
            tokio::time::interval(Duration::from_secs(self.config.settlement_interval_secs));
        let mut dashboard_tick =
            tokio::time::interval(Duration::from_secs(self.config.stats_interval_secs));
        let mut chainlink_tick = tokio::time::interval(Duration::from_secs(10));
        let mut redeem_tick = tokio::time::interval(Duration::from_secs(120));
        // Consume the first immediate ticks
        chainlink_tick.tick().await;
        redeem_tick.tick().await;

        // Cancel any stale open orders from previous sessions
        match self.executor.cancel_all_orders().await {
            Ok(0) => {}
            Ok(n) => info!(cancelled = n, "Cancelled stale open orders on startup"),
            Err(e) => warn!(error = %e, "Failed to cancel stale orders on startup"),
        }

        // Redeem any resolved positions on startup
        match self.executor.redeem_resolved_positions().await {
            Ok(0) => info!("No redeemable positions found on startup"),
            Ok(n) => info!(redeemed = n, "Redeemed {} resolved positions on startup", n),
            Err(e) => warn!(error = %e, "Startup redeem check FAILED"),
        }

        loop {
            tokio::select! {
                biased;

                // Handle incoming signal
                signal = signal_rx.recv() => {
                    match signal {
                        Some(sig) => self.handle_signal(sig).await,
                        None => {
                            info!("Signal channel closed, executor stopping");
                            break;
                        }
                    }
                }

                // Poll Chainlink oracle prices (for fallback settlement)
                _ = chainlink_tick.tick() => {
                    let mut tracker = self.chainlink_tracker.write().await;
                    tracker.poll().await;
                }

                // Check settlements (DB accounting)
                _ = settlement_tick.tick() => {
                    self.check_settlements().await;
                }

                // Redeem resolved positions on-chain (converts winning tokens → USDC)
                _ = redeem_tick.tick() => {
                    match self.executor.redeem_resolved_positions().await {
                        Ok(0) => {}
                        Ok(n) => {
                            info!(redeemed = n, "Auto-redeemed {} resolved positions", n);
                            // Wait for CLOB API to index the on-chain redemption
                            tokio::time::sleep(Duration::from_secs(10)).await;
                            let mut stats = self.stats.write().await;
                            stats.current_balance = self
                                .executor
                                .get_balance()
                                .await
                                .unwrap_or(stats.current_balance);
                            info!(balance = %stats.current_balance, "Balance after redemption");
                        }
                        Err(e) => warn!(error = %e, "Auto-redeem check FAILED"),
                    }
                }

                // Render dashboard
                _ = dashboard_tick.tick() => {
                    self.render_dashboard().await;
                }
            }

            if self.should_stop.load(Ordering::SeqCst) {
                info!("Executor stopped via stop handle");
                break;
            }
        }

        // Database lifecycle: update session with final stats
        self.update_session_record().await;

        // Final summary
        self.print_summary().await;
        Ok(())
    }

    /// Handles a directional signal.
    async fn handle_signal(&mut self, signal: DirectionalSignal) {
        {
            let mut stats = self.stats.write().await;
            stats.signals_received += 1;
        }

        // Observe mode: log only
        if self.config.observe_mode {
            info!(
                coin = signal.coin,
                direction = %signal.direction,
                edge = format!("{:.4}", signal.estimated_edge),
                entry_price = %signal.entry_price,
                confidence = format!("{:.3}", signal.confidence),
                win_prob = format!("{:.3}", signal.win_probability),
                delta = format!("{:+.4}%", signal.delta_pct * 100.0),
                time_left = format!("{}s", signal.time_remaining_secs),
                "OBSERVE: directional signal"
            );
            let mut stats = self.stats.write().await;
            stats.signals_skipped += 1;
            return;
        }

        // Check edge threshold
        if signal.estimated_edge < self.config.min_edge {
            debug!(
                coin = signal.coin,
                edge = format!("{:.4}", signal.estimated_edge),
                min_edge = format!("{:.4}", self.config.min_edge),
                "Signal skipped: edge below threshold"
            );
            let mut stats = self.stats.write().await;
            stats.signals_skipped += 1;
            return;
        }

        // Check window position limits
        // Detect window from signal timestamp
        let window_start_ms = crate::arbitrage::reference_tracker::ReferenceTracker::window_start_for_time(
            signal.timestamp.timestamp_millis(),
        );
        if self.window_tracker.window_start_ms != window_start_ms {
            self.window_tracker.reset(window_start_ms);
        }
        if !self.window_tracker.can_trade(
            self.config.max_position_per_window,
            self.config.max_trades_per_window,
        ) {
            warn!(
                coin = signal.coin,
                window_cost = %self.window_tracker.total_cost,
                window_trades = self.window_tracker.trade_count,
                "Signal skipped: window position limit reached"
            );
            let mut stats = self.stats.write().await;
            stats.signals_skipped += 1;
            return;
        }

        // Size the bet
        let balance = self
            .executor
            .get_balance()
            .await
            .unwrap_or(dec!(0));

        let base_bet = if let Some(fixed) = self.config.fixed_bet_size {
            if fixed > balance {
                warn!(
                    fixed = %fixed,
                    balance = %balance,
                    "Insufficient balance for fixed bet"
                );
                let mut stats = self.stats.write().await;
                stats.signals_skipped += 1;
                return;
            }
            fixed
        } else {
            match self.sizer.size(
                signal.win_probability,
                signal.entry_price,
                balance,
            ) {
                Some(size) => size,
                None => {
                    warn!(
                        coin = signal.coin,
                        win_prob = format!("{:.3}", signal.win_probability),
                        entry_price = %signal.entry_price,
                        balance = %balance,
                        "Signal skipped: Kelly sizer returned no bet"
                    );
                    let mut stats = self.stats.write().await;
                    stats.signals_skipped += 1;
                    return;
                }
            }
        };

        // Apply regime-based bet size multiplier — only when direction aligns with regime.
        // Bullish regime + UP = 2x (high conviction), Bullish regime + DOWN = 1x (conflict).
        // Bearish regime + DOWN = 2x (high conviction), Bearish regime + UP = 1x (conflict).
        let (bet_size, regime_mult) = if !self.config.regime_bet_multipliers.is_empty() {
            let regime_key = signal.regime.as_deref().unwrap_or("NEUTRAL");
            let direction_aligned = matches!(
                (regime_key, &signal.direction),
                ("BULLISH", Direction::Up) | ("BEARISH", Direction::Down) | ("NEUTRAL", _)
            );
            let mult = if direction_aligned {
                self.config
                    .regime_bet_multipliers
                    .get(regime_key)
                    .copied()
                    .unwrap_or(1.0)
            } else {
                info!(
                    coin = signal.coin,
                    regime = regime_key,
                    direction = ?signal.direction,
                    "Regime multiplier skipped: direction conflicts with regime"
                );
                1.0
            };
            let scaled = (base_bet * Decimal::from_str(&format!("{:.2}", mult)).unwrap_or(Decimal::ONE))
                .min(balance);
            if scaled != base_bet {
                info!(
                    coin = signal.coin,
                    regime = regime_key,
                    direction = ?signal.direction,
                    multiplier = format!("{:.1}x", mult),
                    base = %base_bet,
                    scaled = %scaled,
                    "Regime-based bet sizing"
                );
            }
            (scaled, mult)
        } else {
            (base_bet, 1.0)
        };
        let _ = regime_mult; // used in logging above

        // Query the actual order book to get best ask price.
        // Gamma outcomePrices are stale mid/last-traded prices — using them
        // directly causes FAK orders to land below the actual ask and never fill.
        //
        // Priority: WebSocket book (instant) → REST book (~200-500ms) → Gamma + slippage
        let ws_ask = self.book_source.as_ref().and_then(|source| {
            source
                .read()
                .as_ref()
                .and_then(|ws| ws.get_book(&signal.entry_token_id))
                .and_then(|b| b.best_ask())
        });

        let book_ask = if let Some(ask) = ws_ask {
            debug!(
                coin = signal.coin,
                gamma_price = %signal.entry_price,
                ws_ask = %ask,
                "Using WebSocket best_ask (instant)"
            );
            Some(ask)
        } else {
            // Fallback to REST API if WebSocket unavailable
            self.executor
                .get_book(&signal.entry_token_id)
                .await
                .and_then(|b| b.best_ask())
        };

        let base_price = if let Some(ask) = book_ask {
            if ws_ask.is_none() {
                debug!(
                    coin = signal.coin,
                    gamma_price = %signal.entry_price,
                    book_ask = %ask,
                    "Using REST book best_ask (fallback)"
                );
            }
            ask
        } else {
            // Fallback to Gamma price + slippage if both book sources fail
            signal.entry_price + self.config.buy_slippage
        };

        // Round UP to $0.01 tick grid, cap at max_entry_price.
        // When using book ask, add a small buffer (1 cent) to handle latency drift.
        let buffer = if book_ask.is_some() { dec!(0.01) } else { Decimal::ZERO };
        let aggressive_price = ((base_price + buffer) * dec!(100)).ceil() / dec!(100);
        let aggressive_price = aggressive_price.min(self.config.max_entry_price);

        // Calculate shares using the actual order price (not signal price) so that
        // shares * aggressive_price <= bet_size and we don't exceed max_order_value.
        // MUST floor (truncate) to 2dp — round_dp can round UP, causing value > bet_size.
        let shares = if aggressive_price > Decimal::ZERO {
            (bet_size / aggressive_price * dec!(100)).floor() / dec!(100)
        } else {
            warn!(
                coin = signal.coin,
                aggressive_price = %aggressive_price,
                "Signal skipped: aggressive price is zero"
            );
            let mut stats = self.stats.write().await;
            stats.signals_skipped += 1;
            return;
        };

        if shares < dec!(1) {
            warn!(
                coin = signal.coin,
                shares = %shares,
                aggressive_price = %aggressive_price,
                bet_size = %bet_size,
                "Signal skipped: shares below minimum (1)"
            );
            let mut stats = self.stats.write().await;
            stats.signals_skipped += 1;
            return;
        }

        // Submit buy order at slippage-adjusted price.
        // FAK primary mode: better for thin-liquidity markets (partial fills > zero fills).
        let order = if self.config.use_fak_primary {
            OrderParams::buy_fak(&signal.entry_token_id, aggressive_price, shares)
        } else {
            OrderParams::buy_fok(&signal.entry_token_id, aggressive_price, shares)
        };

        info!(
            coin = signal.coin,
            direction = %signal.direction,
            signal_price = %signal.entry_price,
            order_price = %aggressive_price,
            slippage = %self.config.buy_slippage,
            shares = %shares,
            cost = %bet_size,
            edge = format!("{:.4}", signal.estimated_edge),
            "Submitting directional order"
        );

        {
            let mut stats = self.stats.write().await;
            stats.orders_attempted += 1;
        }

        let mut result = match self.executor.submit_order(order).await {
            Ok(r) => r,
            Err(e) => {
                error!(error = %e, "Order submission failed");
                let mut stats = self.stats.write().await;
                stats.orders_failed += 1;
                return;
            }
        };

        // Retry with FAK at more aggressive price if primary order was rejected
        if result.status == OrderStatus::Rejected && self.config.max_retries > 0 {
            for attempt in 1..=self.config.max_retries {
                let retry_price = ((aggressive_price + self.config.buy_slippage * Decimal::from(attempt)) * dec!(100)).ceil() / dec!(100);
                let retry_price = retry_price.min(self.config.max_entry_price);

                info!(
                    coin = signal.coin,
                    attempt = attempt,
                    retry_price = %retry_price,
                    "Retrying with FAK order"
                );

                // Recalculate shares for the retry price (floor to 2dp) so that
                // shares * retry_price <= bet_size and we don't exceed max_order_value.
                let retry_shares = (bet_size / retry_price * dec!(100)).floor() / dec!(100);
                let retry_order = OrderParams::buy_fak(
                    &signal.entry_token_id,
                    retry_price,
                    retry_shares,
                );

                match self.executor.submit_order(retry_order).await {
                    Ok(r) => {
                        result = r;
                        if result.status.has_fills() {
                            break;
                        }
                    }
                    Err(e) => {
                        error!(error = %e, attempt = attempt, "Retry order submission failed");
                        break;
                    }
                }
            }
        }

        // Process result
        if result.status == OrderStatus::Filled || result.status == OrderStatus::PartiallyFilled {
            let actual_cost = result
                .avg_fill_price
                .unwrap_or(signal.entry_price)
                * result.filled_size;

            self.trade_counter += 1;
            let trade = DirectionalTradeRecord {
                trade_id: format!("dir-{}", self.trade_counter),
                coin: signal.coin.clone(),
                direction: signal.direction,
                token_id: signal.entry_token_id.clone(),
                entry_price: result.avg_fill_price.unwrap_or(signal.entry_price),
                shares: result.filled_size,
                cost: actual_cost,
                status: result.status,
                estimated_edge: signal.estimated_edge,
                win_probability: signal.win_probability,
                delta_pct: signal.delta_pct,
                signal_timestamp: signal.timestamp,
                execution_timestamp: Utc::now(),
                settlement: None,
            };

            info!(
                trade_id = trade.trade_id,
                coin = trade.coin,
                direction = %trade.direction,
                price = %trade.entry_price,
                shares = %trade.shares,
                cost = %trade.cost,
                "FILLED directional trade"
            );

            self.window_tracker.record_trade(actual_cost);
            self.pending_settlements.push(trade.clone());

            // Persist to database
            let window_duration_ms = self.config.market_duration.window_secs() as i64 * 1000;
            self.persist_trade(&trade, window_start_ms + window_duration_ms)
                .await;

            // Keep last 100 trades in history
            self.trades.push_back(trade);
            while self.trades.len() > 100 {
                self.trades.pop_front();
            }

            let mut stats = self.stats.write().await;
            stats.orders_filled += 1;
            stats.total_volume += actual_cost;
            stats.pending_settlements = self.pending_settlements.len() as u64;
            stats.current_balance = self
                .executor
                .get_balance()
                .await
                .unwrap_or(stats.current_balance);
            stats.last_trade_at = Some(Utc::now());
        } else {
            let mut stats = self.stats.write().await;
            stats.orders_failed += 1;
        }
    }

    /// Checks pending trades for settlement resolution.
    ///
    /// Uses a three-path cascade (matching cross_market_auto_executor):
    /// 1. CLOB fast-settle: Check token prices ≥0.90 / ≤0.10 (30s after close)
    /// 2. Gamma API: Official UMA resolution (2 min after close)
    /// 3. Chainlink fallback: Oracle price comparison (10 min after close)
    async fn check_settlements(&mut self) {
        if self.pending_settlements.is_empty() {
            return;
        }

        let now_ms = Utc::now().timestamp_millis();
        let mut settled_indices: Vec<usize> = Vec::new();
        let mut to_persist: Vec<(String, bool, Decimal)> = Vec::new();

        for (i, trade) in self.pending_settlements.iter_mut().enumerate() {
            let window_duration_ms = self.config.market_duration.window_secs() * 1000;
            let signal_ms = trade.signal_timestamp.timestamp_millis();
            let window_start = (signal_ms / window_duration_ms) * window_duration_ms;
            let window_end = window_start + window_duration_ms;
            let trade_age_ms = now_ms - window_end;

            // Window hasn't closed yet
            if trade_age_ms < 0 {
                continue;
            }

            // ── Path 1: CLOB fast-settle (30s after window close) ──
            // Check if token price shows decisive resolution.
            if trade_age_ms >= 30_000 {
                if let Some(won) = Self::try_clob_settle(&trade.token_id, &self.http_client).await {
                    let (pnl, outcome_str) = Self::calculate_directional_pnl(
                        won,
                        trade.entry_price,
                        trade.shares,
                        trade.cost,
                        self.config.fee_rate,
                        &trade.direction,
                    );

                    trade.settlement = Some(SettlementResult { won, pnl, settled_at: Utc::now() });
                    info!(
                        trade_id = trade.trade_id,
                        coin = trade.coin,
                        direction = %trade.direction,
                        outcome = %outcome_str,
                        won = won,
                        pnl = %pnl,
                        "SETTLED directional trade via CLOB fast-settle"
                    );
                    Self::apply_settlement_to_stats(
                        won, pnl, trade.cost,
                        &self.executor, &self.stats,
                    ).await;
                    to_persist.push((trade.trade_id.clone(), won, pnl));
                    settled_indices.push(i);
                    continue;
                }
            }

            // ── Path 2: Gamma API (2 min after window close) ──
            if trade_age_ms >= 120_000 {
                let window_end_dt = DateTime::from_timestamp_millis(window_end);
                let coin = Coin::from_slug(&trade.coin);

                if let (Some(window_dt), Some(coin)) = (window_end_dt, coin) {
                    match self.gamma_client.get_market_outcome_for(coin, window_dt, self.config.market_duration).await {
                        Ok(Some(outcome)) => {
                            let won = match trade.direction {
                                Direction::Up => outcome == "UP",
                                Direction::Down => outcome == "DOWN",
                            };
                            let (pnl, _) = Self::calculate_directional_pnl(
                                won,
                                trade.entry_price,
                                trade.shares,
                                trade.cost,
                                self.config.fee_rate,
                                &trade.direction,
                            );

                            trade.settlement = Some(SettlementResult { won, pnl, settled_at: Utc::now() });
                            info!(
                                trade_id = trade.trade_id,
                                coin = trade.coin,
                                direction = %trade.direction,
                                outcome = %outcome,
                                won = won,
                                pnl = %pnl,
                                "SETTLED directional trade via Gamma API"
                            );
                            Self::apply_settlement_to_stats(
                                won, pnl, trade.cost,
                                &self.executor, &self.stats,
                            ).await;
                            to_persist.push((trade.trade_id.clone(), won, pnl));
                            settled_indices.push(i);
                            continue;
                        }
                        Ok(None) => {
                            debug!(
                                trade_id = trade.trade_id,
                                coin = trade.coin,
                                age_secs = trade_age_ms / 1000,
                                "Gamma: market not yet resolved"
                            );
                        }
                        Err(e) => {
                            debug!(
                                trade_id = trade.trade_id,
                                coin = trade.coin,
                                error = %e,
                                "Gamma API error"
                            );
                        }
                    }
                }
            }

            // ── Path 3: Chainlink fallback (10 min after window close) ──
            if trade_age_ms >= 600_000 {
                let tracker = self.chainlink_tracker.read().await;
                let window_start_ts = window_start / 1000; // ms → seconds
                let outcome = tracker.get_outcome(&trade.coin.to_uppercase(), window_start_ts);
                drop(tracker); // release read lock before writing stats

                if let Some(outcome) = outcome {
                    let won = match trade.direction {
                        Direction::Up => outcome == "UP",
                        Direction::Down => outcome == "DOWN",
                    };
                    let (pnl, _) = Self::calculate_directional_pnl(
                        won,
                        trade.entry_price,
                        trade.shares,
                        trade.cost,
                        self.config.fee_rate,
                        &trade.direction,
                    );

                    trade.settlement = Some(SettlementResult { won, pnl, settled_at: Utc::now() });
                    info!(
                        trade_id = trade.trade_id,
                        coin = trade.coin,
                        direction = %trade.direction,
                        outcome = %outcome,
                        won = won,
                        pnl = %pnl,
                        "SETTLED directional trade via Chainlink fallback"
                    );
                    Self::apply_settlement_to_stats(
                        won, pnl, trade.cost,
                        &self.executor, &self.stats,
                    ).await;
                    to_persist.push((trade.trade_id.clone(), won, pnl));
                    settled_indices.push(i);
                    continue;
                }

                // ── Path 4: Gamma relaxed thresholds (30 min after window close) ──
                // Accept outcomePrices >= 0.90 rather than exact 1.0/0.0
                if trade_age_ms >= 1_800_000 {
                    let window_end_dt = DateTime::from_timestamp_millis(window_end);
                    let coin = Coin::from_slug(&trade.coin);

                    if let (Some(window_dt), Some(coin)) = (window_end_dt, coin) {
                        if let Ok(Some(outcome)) =
                            self.gamma_client.get_market_outcome_relaxed_for(coin, window_dt, self.config.market_duration).await
                        {
                            let won = match trade.direction {
                                Direction::Up => outcome == "UP",
                                Direction::Down => outcome == "DOWN",
                            };
                            let (pnl, _) = Self::calculate_directional_pnl(
                                won,
                                trade.entry_price,
                                trade.shares,
                                trade.cost,
                                self.config.fee_rate,
                                &trade.direction,
                            );

                            trade.settlement =
                                Some(SettlementResult { won, pnl, settled_at: Utc::now() });
                            info!(
                                trade_id = trade.trade_id,
                                coin = trade.coin,
                                direction = %trade.direction,
                                outcome = %outcome,
                                won = won,
                                pnl = %pnl,
                                "SETTLED directional trade via Gamma relaxed threshold"
                            );
                            Self::apply_settlement_to_stats(
                                won, pnl, trade.cost,
                                &self.executor, &self.stats,
                            ).await;
                            to_persist.push((trade.trade_id.clone(), won, pnl));
                            settled_indices.push(i);
                            continue;
                        }
                    }
                }

                // ── Path 5: Hard timeout (2h after window close) ──
                // Assume loss to prevent trades stuck forever. The auto-redeem
                // mechanism will still recover any USDC if the position actually won.
                if trade_age_ms >= 7_200_000 {
                    let won = false;
                    let (pnl, _) = Self::calculate_directional_pnl(
                        won,
                        trade.entry_price,
                        trade.shares,
                        trade.cost,
                        self.config.fee_rate,
                        &trade.direction,
                    );

                    trade.settlement =
                        Some(SettlementResult { won, pnl, settled_at: Utc::now() });
                    error!(
                        trade_id = trade.trade_id,
                        coin = trade.coin,
                        direction = %trade.direction,
                        age_mins = trade_age_ms / 60_000,
                        pnl = %pnl,
                        "FORCE-SETTLED trade as LOSS after 2h timeout \
                         (all settlement paths exhausted). \
                         Auto-redeem will recover USDC if position actually won."
                    );
                    Self::apply_settlement_to_stats(
                        won, pnl, trade.cost,
                        &self.executor, &self.stats,
                    ).await;
                    to_persist.push((trade.trade_id.clone(), won, pnl));
                    settled_indices.push(i);
                    continue;
                }

                warn!(
                    trade_id = trade.trade_id,
                    coin = trade.coin,
                    age_mins = trade_age_ms / 60_000,
                    "All settlement paths failed (CLOB + Gamma + Chainlink), will retry"
                );
            }
        }

        // Remove settled trades (iterate in reverse to preserve indices)
        for i in settled_indices.into_iter().rev() {
            self.pending_settlements.remove(i);
        }

        // Persist settlements to database and update dashboard display
        for (trade_id, won, pnl) in to_persist {
            self.persist_settlement(&trade_id, won, pnl).await;

            // Sync settlement result back to the display trades VecDeque
            if let Some(display_trade) = self.trades.iter_mut().find(|t| t.trade_id == trade_id) {
                display_trade.settlement = Some(SettlementResult {
                    won,
                    pnl,
                    settled_at: Utc::now(),
                });
            }
        }

        let mut stats = self.stats.write().await;
        stats.pending_settlements = self.pending_settlements.len() as u64;
    }

    /// Attempts CLOB fast-settle by checking if token price is decisive.
    ///
    /// Returns `Some(true)` if we won (token ≥ 0.90), `Some(false)` if we lost
    /// (token ≤ 0.10), or `None` if not yet decisive.
    async fn try_clob_settle(token_id: &str, http_client: &reqwest::Client) -> Option<bool> {
        let resolved_high = dec!(0.90);
        let resolved_low = dec!(0.10);

        let url = format!(
            "https://clob.polymarket.com/prices?token_ids={}",
            token_id
        );

        let response = match http_client
            .get(&url)
            .header("Accept", "application/json")
            .timeout(Duration::from_secs(5))
            .send()
            .await
        {
            Ok(r) if r.status().is_success() => r,
            Ok(r) => {
                debug!(status = %r.status(), "CLOB price API non-success");
                return None;
            }
            Err(e) => {
                debug!(error = %e, "CLOB price fetch failed");
                return None;
            }
        };

        #[derive(Deserialize)]
        struct PriceResponse {
            price: String,
        }

        let body = response.text().await.ok()?;
        let prices: std::collections::HashMap<String, PriceResponse> =
            serde_json::from_str(&body).ok()?;

        let price = prices
            .get(token_id)
            .and_then(|p| Decimal::from_str(&p.price).ok())?;

        if price >= resolved_high {
            Some(true) // Our token won
        } else if price <= resolved_low {
            Some(false) // Our token lost
        } else {
            None // Not yet decisive
        }
    }

    /// Calculates P&L for a directional trade given the win/loss outcome.
    fn calculate_directional_pnl(
        won: bool,
        entry_price: Decimal,
        shares: Decimal,
        cost: Decimal,
        fee_rate: Decimal,
        direction: &Direction,
    ) -> (Decimal, String) {
        let pnl = if won {
            let gross = (Decimal::ONE - entry_price) * shares;
            gross * (Decimal::ONE - fee_rate)
        } else {
            -cost
        };

        let outcome_str = if won {
            match direction {
                Direction::Up => "UP",
                Direction::Down => "DOWN",
            }
        } else {
            match direction {
                Direction::Up => "DOWN",
                Direction::Down => "UP",
            }
        };

        (pnl, outcome_str.to_string())
    }

    /// Credits balance and updates stats after a settlement.
    async fn apply_settlement_to_stats(
        won: bool,
        pnl: Decimal,
        cost: Decimal,
        executor: &E,
        stats: &Arc<RwLock<DirectionalExecutorStats>>,
    ) {
        if won {
            let winnings = cost + pnl;
            let _ = executor.credit_balance(winnings).await;
        }

        let mut stats = stats.write().await;
        if won {
            stats.wins += 1;
        } else {
            stats.losses += 1;
        }
        stats.realized_pnl += pnl;
        stats.current_balance = executor
            .get_balance()
            .await
            .unwrap_or(stats.current_balance);
    }

    // =========================================================================
    // Database Persistence Methods
    // =========================================================================

    /// Persists a filled trade to the database.
    async fn persist_trade(&self, trade: &DirectionalTradeRecord, window_end_ms: i64) {
        let pool = match &self.db_pool {
            Some(p) => p,
            None => return,
        };

        let window_end = DateTime::from_timestamp_millis(window_end_ms)
            .unwrap_or_else(Utc::now);

        let direction_str = match trade.direction {
            Direction::Up => "UP",
            Direction::Down => "DOWN",
        };

        let result = sqlx::query(
            r#"
            INSERT INTO directional_trades
                (timestamp, trade_id, coin, direction, token_id,
                 entry_price, shares, cost, estimated_edge, win_probability,
                 delta_pct, signal_timestamp, window_end,
                 session_id, mode)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
            "#,
        )
        .bind(trade.execution_timestamp)
        .bind(&trade.trade_id)
        .bind(&trade.coin)
        .bind(direction_str)
        .bind(&trade.token_id)
        .bind(trade.entry_price)
        .bind(trade.shares)
        .bind(trade.cost)
        .bind(Decimal::from_f64_retain(trade.estimated_edge))
        .bind(Decimal::from_f64_retain(trade.win_probability))
        .bind(Decimal::from_f64_retain(trade.delta_pct))
        .bind(trade.signal_timestamp)
        .bind(window_end)
        .bind(&self.session_id)
        .bind(&self.mode)
        .execute(pool)
        .await;

        match result {
            Ok(_) => {
                debug!(
                    trade_id = trade.trade_id,
                    session = %self.session_id,
                    "Trade persisted to database"
                );
            }
            Err(e) => {
                error!(error = %e, trade_id = trade.trade_id, "Failed to persist trade");
            }
        }
    }

    /// Updates a trade's settlement status in the database.
    async fn persist_settlement(&self, trade_id: &str, won: bool, pnl: Decimal) {
        let pool = match &self.db_pool {
            Some(p) => p,
            None => return,
        };

        let result = sqlx::query(
            r#"
            UPDATE directional_trades
            SET settled = TRUE,
                won = $1,
                pnl = $2,
                settled_at = NOW()
            WHERE trade_id = $3
              AND session_id = $4
            "#,
        )
        .bind(won)
        .bind(pnl)
        .bind(trade_id)
        .bind(&self.session_id)
        .execute(pool)
        .await;

        match result {
            Ok(r) if r.rows_affected() > 0 => {
                debug!(trade_id = trade_id, won = won, pnl = %pnl, "Settlement persisted");
            }
            Ok(_) => {
                warn!(trade_id = trade_id, "Settlement update matched no rows");
            }
            Err(e) => {
                error!(error = %e, trade_id = trade_id, "Failed to persist settlement");
            }
        }
    }

    /// Creates a session record at startup.
    async fn create_session_record(&self) {
        let pool = match &self.db_pool {
            Some(p) => p,
            None => return,
        };

        let result = sqlx::query(
            r#"
            INSERT INTO directional_sessions
                (session_id, started_at, mode, coins, status)
            VALUES ($1, NOW(), $2, $3, 'active')
            ON CONFLICT (session_id) DO NOTHING
            "#,
        )
        .bind(&self.session_id)
        .bind(&self.mode)
        .bind(
            &self
                .config
                .observe_mode
                .then(|| "observe".to_string())
                .unwrap_or_else(|| self.mode.clone()),
        )
        .execute(pool)
        .await;

        match result {
            Ok(_) => info!(session_id = %self.session_id, "Session record created"),
            Err(e) => warn!(error = %e, "Failed to create session record"),
        }
    }

    /// Updates the session record with final stats at shutdown.
    async fn update_session_record(&self) {
        let pool = match &self.db_pool {
            Some(p) => p,
            None => return,
        };

        let stats = self.stats.read().await;

        let result = sqlx::query(
            r#"
            UPDATE directional_sessions
            SET ended_at = NOW(),
                signals_received = $2,
                orders_filled = $3,
                wins = $4,
                losses = $5,
                total_pnl = $6,
                status = 'completed'
            WHERE session_id = $1
            "#,
        )
        .bind(&self.session_id)
        .bind(stats.signals_received as i32)
        .bind(stats.orders_filled as i32)
        .bind(stats.wins as i32)
        .bind(stats.losses as i32)
        .bind(stats.realized_pnl)
        .execute(pool)
        .await;

        match result {
            Ok(_) => info!(session_id = %self.session_id, "Session record updated"),
            Err(e) => warn!(error = %e, "Failed to update session record"),
        }
    }

    /// Loads unsettled trades from the database for restart recovery.
    async fn load_unsettled_trades(&mut self) {
        let pool = match &self.db_pool {
            Some(p) => p,
            None => return,
        };

        let rows = sqlx::query_as::<_, (
            String,    // trade_id
            String,    // coin
            String,    // direction
            String,    // token_id
            Decimal,   // entry_price
            Decimal,   // shares
            Decimal,   // cost
            Option<Decimal>, // estimated_edge
            Option<Decimal>, // win_probability
            Option<Decimal>, // delta_pct
            DateTime<Utc>, // signal_timestamp
            DateTime<Utc>, // timestamp (execution)
        )>(
            r#"
            SELECT trade_id, coin, direction, token_id,
                   entry_price, shares, cost,
                   estimated_edge, win_probability, delta_pct,
                   signal_timestamp, timestamp
            FROM directional_trades
            WHERE settled = FALSE
              AND timestamp > NOW() - INTERVAL '2 hours'
            ORDER BY timestamp ASC
            "#,
        )
        .fetch_all(pool)
        .await;

        match rows {
            Ok(rows) => {
                let count = rows.len();
                for row in rows {
                    let direction = match row.2.as_str() {
                        "UP" => Direction::Up,
                        _ => Direction::Down,
                    };

                    let trade = DirectionalTradeRecord {
                        trade_id: row.0,
                        coin: row.1,
                        direction,
                        token_id: row.3,
                        entry_price: row.4,
                        shares: row.5,
                        cost: row.6,
                        status: OrderStatus::Filled,
                        estimated_edge: row.7
                            .and_then(|d| d.to_string().parse::<f64>().ok())
                            .unwrap_or(0.0),
                        win_probability: row.8
                            .and_then(|d| d.to_string().parse::<f64>().ok())
                            .unwrap_or(0.5),
                        delta_pct: row.9
                            .and_then(|d| d.to_string().parse::<f64>().ok())
                            .unwrap_or(0.0),
                        signal_timestamp: row.10,
                        execution_timestamp: row.11,
                        settlement: None,
                    };

                    self.pending_settlements.push(trade.clone());
                    self.trades.push_back(trade);
                }

                if count > 0 {
                    info!(
                        count = count,
                        "Loaded unsettled trades from database for recovery"
                    );
                    let mut stats = self.stats.write().await;
                    stats.pending_settlements = self.pending_settlements.len() as u64;
                }
            }
            Err(e) => {
                warn!(error = %e, "Failed to load unsettled trades");
            }
        }
    }

    /// Renders the live dashboard to stdout.
    async fn render_dashboard(&self) {
        let stats = self.stats.read().await;
        let runner_stats = if let Some(ref rs) = self.runner_stats {
            Some(rs.read().await.clone())
        } else {
            None
        };
        let clob_stats = if let Some(ref cs) = self.clob_timing_stats {
            Some(cs.read().await.clone())
        } else {
            None
        };

        // Clear screen and move cursor to top
        print!("\x1b[2J\x1b[H");

        // Pad title to fit in the 66-char box
        let title = &self.dashboard_title;
        let pad = 64_usize.saturating_sub(8 + title.len());
        println!("\x1b[36m╔══════════════════════════════════════════════════════════════════╗\x1b[0m");
        println!(
            "\x1b[36m║\x1b[0m        \x1b[1;37m{}\x1b[0m{}\x1b[36m║\x1b[0m",
            title,
            " ".repeat(pad)
        );
        println!("\x1b[36m╚══════════════════════════════════════════════════════════════════╝\x1b[0m");
        println!();

        // Mode
        if self.config.observe_mode {
            println!("  \x1b[2mMode:\x1b[0m          \x1b[36mOBSERVE (no trading)\x1b[0m");
        } else if self.config.fixed_bet_size.is_some() {
            println!(
                "  \x1b[2mMode:\x1b[0m          LIVE (fixed ${})",
                self.config.fixed_bet_size.unwrap()
            );
        } else {
            println!(
                "  \x1b[2mMode:\x1b[0m          LIVE (Kelly {:.0}%)",
                self.config.kelly_fraction * 100.0
            );
        }

        // Uptime
        if let Some(started) = stats.started_at {
            let uptime = Utc::now() - started;
            let mins = uptime.num_minutes();
            let secs = uptime.num_seconds() % 60;
            println!("  \x1b[2mUptime:\x1b[0m        {}m {}s", mins, secs);
        }
        println!();

        // CLOB prices from clob-timing runner
        if let Some(ref cs) = clob_stats {
            if !cs.current_up_prices.is_empty() {
                println!("\x1b[1;37m  CLOB Prices:\x1b[0m");
                let mut coins: Vec<_> = cs.current_up_prices.keys().collect();
                coins.sort();
                for coin in coins {
                    let up = cs.current_up_prices.get(coin).copied().unwrap_or(dec!(0));
                    let down = cs.current_down_prices.get(coin).copied().unwrap_or(dec!(0));
                    let displacement = if up > dec!(0.50) {
                        up - dec!(0.50)
                    } else {
                        dec!(0.50) - up
                    };
                    let dir_arrow = if up > dec!(0.50) { "\x1b[32m▲\x1b[0m" } else if up < dec!(0.50) { "\x1b[31m▼\x1b[0m" } else { " " };
                    println!(
                        "    {:<4} Up:{:<6} Dn:{:<6} {} disp:{}",
                        coin, up, down, dir_arrow, displacement,
                    );
                }
                println!(
                    "    \x1b[2mWindows:{} Signals:{} Errors:{}\x1b[0m",
                    cs.windows_seen, cs.signals_emitted, cs.errors
                );
                println!();
            }
        }

        // Spot prices from directional runner
        if let Some(ref rs) = runner_stats {
            println!("\x1b[1;37m  Spot Prices:\x1b[0m");
            for (coin, price) in &rs.current_spot_prices {
                let ref_price = rs.current_reference_prices.get(coin);
                let delta = ref_price.map(|r| (price - r) / r * 100.0);
                let up_ask = rs.current_up_asks.get(coin);
                let down_ask = rs.current_down_asks.get(coin);

                print!(
                    "    {:<4} ${:<10.2}",
                    coin,
                    price,
                );
                if let Some(d) = delta {
                    if d > 0.0 {
                        print!("  \x1b[32m{:+.3}%\x1b[0m", d);
                    } else {
                        print!("  \x1b[31m{:+.3}%\x1b[0m", d);
                    }
                }
                if let (Some(u), Some(d)) = (up_ask, down_ask) {
                    print!("  Up:{} Dn:{}", u, d);
                }
                println!();
            }
            println!();
        }

        // Execution stats
        println!("\x1b[1;37m  Execution:\x1b[0m");
        println!(
            "    Signals:    {} received, {} skipped",
            stats.signals_received, stats.signals_skipped
        );
        println!(
            "    Orders:     {} filled / {} attempted ({:.0}% fill rate)",
            stats.orders_filled,
            stats.orders_attempted,
            stats.fill_rate() * 100.0
        );
        println!(
            "    Volume:     ${}",
            stats.total_volume.round_dp(2)
        );
        println!();

        // P&L
        println!("\x1b[1;37m  P&L:\x1b[0m");
        let pnl_color = if stats.realized_pnl >= Decimal::ZERO {
            "\x1b[32m"
        } else {
            "\x1b[31m"
        };
        println!(
            "    Realized:   {}${}\x1b[0m",
            pnl_color,
            stats.realized_pnl.round_dp(2)
        );
        println!(
            "    Win Rate:   {:.1}% ({}/{} settled)",
            stats.win_rate() * 100.0,
            stats.wins,
            stats.wins + stats.losses
        );
        println!(
            "    Pending:    {} settlements",
            stats.pending_settlements
        );
        println!(
            "    Balance:    ${}",
            stats.current_balance.round_dp(2)
        );
        println!();

        // Recent trades
        if !self.trades.is_empty() {
            println!("\x1b[1;37m  Recent Trades:\x1b[0m");
            let recent: Vec<_> = self.trades.iter().rev().take(10).collect();
            for trade in recent {
                let status = match &trade.settlement {
                    Some(s) if s.won => format!("\x1b[32mWIN  {}\x1b[0m", s.pnl.round_dp(2)),
                    Some(s) => format!("\x1b[31mLOSS {}\x1b[0m", s.pnl.round_dp(2)),
                    None => "\x1b[33mPENDING\x1b[0m".to_string(),
                };
                println!(
                    "    {} {:<4} {:<4} @ {} ({} shares) → {}",
                    trade.execution_timestamp.format("%H:%M:%S"),
                    trade.coin.to_uppercase(),
                    trade.direction,
                    trade.entry_price,
                    trade.shares,
                    status,
                );
            }
        }
        println!();
        println!("  \x1b[2mPress Ctrl+C to stop\x1b[0m");
    }

    /// Prints final session summary.
    async fn print_summary(&self) {
        let stats = self.stats.read().await;

        println!();
        println!("\x1b[36m═══════════════════════════════════════════════════════════════════\x1b[0m");
        println!("\x1b[1;37mSession Summary\x1b[0m");
        println!();

        if let Some(started) = stats.started_at {
            let duration = Utc::now() - started;
            println!("  Duration:     {}m", duration.num_minutes());
        }

        println!("  Signals:      {} received", stats.signals_received);
        println!(
            "  Trades:       {} filled / {} attempted",
            stats.orders_filled, stats.orders_attempted
        );
        println!(
            "  Volume:       ${}",
            stats.total_volume.round_dp(2)
        );
        println!(
            "  Win Rate:     {:.1}% ({}/{})",
            stats.win_rate() * 100.0,
            stats.wins,
            stats.wins + stats.losses
        );

        let pnl_color = if stats.realized_pnl >= Decimal::ZERO {
            "\x1b[32m"
        } else {
            "\x1b[31m"
        };
        println!(
            "  Realized P&L: {}${}\x1b[0m",
            pnl_color,
            stats.realized_pnl.round_dp(2)
        );
        println!(
            "  Final Balance: ${}",
            stats.current_balance.round_dp(2)
        );
        println!(
            "  Pending:      {} unsettled trades",
            stats.pending_settlements
        );
        println!();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_config_default() {
        let config = DirectionalExecutorConfig::default();
        assert!((config.kelly_fraction - 0.25).abs() < 0.001);
        assert_eq!(config.min_bet_size, dec!(5));
        assert_eq!(config.max_bet_size, dec!(10));
        assert!((config.min_edge - 0.03).abs() < 0.001);
        assert_eq!(config.max_position_per_window, dec!(200));
        assert_eq!(config.max_trades_per_window, 1);
        assert!(!config.observe_mode);
        assert_eq!(config.fee_rate, dec!(0.10));
        assert_eq!(config.buy_slippage, dec!(0.05));
        assert_eq!(config.max_retries, 1);
        assert_eq!(config.max_entry_price, dec!(0.85));
    }

    #[test]
    fn test_kelly_sizer_positive_edge() {
        let sizer = KellySizer::new(0.25, dec!(5), dec!(100));

        // Win prob 0.60 at price 0.45 → edge = 0.15
        let bet = sizer.size(0.60, dec!(0.45), dec!(1000));
        assert!(bet.is_some());
        let bet = bet.unwrap();
        assert!(bet >= dec!(5)); // Above minimum
        assert!(bet <= dec!(100)); // Below maximum
    }

    #[test]
    fn test_kelly_sizer_no_edge() {
        let sizer = KellySizer::new(0.25, dec!(5), dec!(100));

        // Win prob 0.40 at price 0.50 → negative edge
        let bet = sizer.size(0.40, dec!(0.50), dec!(1000));
        assert!(bet.is_none());
    }

    #[test]
    fn test_kelly_sizer_below_minimum() {
        let sizer = KellySizer::new(0.01, dec!(50), dec!(100));

        // Very small Kelly fraction with small bankroll → below min
        let bet = sizer.size(0.55, dec!(0.45), dec!(100));
        // At 0.01 Kelly fraction, the bet would be tiny
        assert!(bet.is_none());
    }

    #[test]
    fn test_window_tracker() {
        let mut tracker = WindowTracker::default();
        tracker.reset(1000);

        assert!(tracker.can_trade(dec!(100), 5));

        tracker.record_trade(dec!(50));
        assert!(tracker.can_trade(dec!(100), 5));
        assert_eq!(tracker.trade_count, 1);

        tracker.record_trade(dec!(60));
        assert!(!tracker.can_trade(dec!(100), 5)); // Over 100 limit

        tracker.reset(2000);
        assert!(tracker.can_trade(dec!(100), 5)); // Reset
    }

    #[test]
    fn test_window_tracker_trade_limit() {
        let mut tracker = WindowTracker::default();
        tracker.reset(1000);

        for _ in 0..3 {
            tracker.record_trade(dec!(10));
        }

        assert!(!tracker.can_trade(dec!(1000), 3)); // At trade limit
        assert!(tracker.can_trade(dec!(1000), 4)); // Below trade limit
    }

    #[test]
    fn test_stats_win_rate() {
        let mut stats = DirectionalExecutorStats::default();
        assert_eq!(stats.win_rate(), 0.0);

        stats.wins = 3;
        stats.losses = 7;
        assert!((stats.win_rate() - 0.3).abs() < 0.001);
    }

    #[test]
    fn test_stats_fill_rate() {
        let mut stats = DirectionalExecutorStats::default();
        assert_eq!(stats.fill_rate(), 0.0);

        stats.orders_attempted = 10;
        stats.orders_filled = 8;
        assert!((stats.fill_rate() - 0.8).abs() < 0.001);
    }
}
