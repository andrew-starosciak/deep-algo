//! CLI command for CLOB first-move timing strategy.
//!
//! This command runs the CLOB timing system, connecting the
//! `ClobTimingRunner` (signal detection) to `DirectionalExecutor` (order execution).
//!
//! # Example
//!
//! ```bash
//! # Paper trading with BTC and ETH for 4 hours
//! algo-trade clob-timing --mode paper --duration 4h
//!
//! # Live trading with $10 fixed bets
//! algo-trade clob-timing --mode live --coins btc,eth --bet-size 10
//! ```

use algo_trade_polymarket::arbitrage::clob_timing_runner::{
    ClobTimingConfig, ClobTimingRunner, DirectionFilter, RegimeFilter,
};
use algo_trade_polymarket::arbitrage::directional_executor::{
    DirectionalExecutor, DirectionalExecutorConfig,
};
use algo_trade_polymarket::arbitrage::{
    HardLimits, LiveExecutor, LiveExecutorConfig, PaperExecutor, PaperExecutorConfig,
    PolymarketExecutor,
};
use algo_trade_polymarket::models::{Coin, MarketDuration};
use algo_trade_polymarket::GammaClient;
use anyhow::Result;
use clap::Args;
use rust_decimal::Decimal;
use rust_decimal_macros::dec;
use sqlx::PgPool;
use std::collections::HashMap;
use std::str::FromStr;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tracing::{error, info};

use super::collect_signals::parse_duration;
use super::directional_auto::ExecutionMode;

/// Arguments for the clob-timing command.
#[derive(Args, Debug)]
pub struct ClobTimingArgs {
    /// Market duration: "5m" or "15m" (default: 15m).
    #[arg(long, default_value = "15m")]
    pub market_duration: String,

    /// Execution mode: paper (default) or live.
    #[arg(long, default_value = "paper")]
    pub mode: String,

    /// Duration to run (e.g., "30m", "1h", "4h", "12h").
    #[arg(short, long, default_value = "4h")]
    pub duration: String,

    /// Coins to monitor (comma-separated, e.g., "btc,eth").
    #[arg(long, default_value = "btc,eth")]
    pub coins: String,

    /// Fixed bet size in USDC (overrides Kelly if set).
    #[arg(long)]
    pub bet_size: Option<f64>,

    /// Kelly fraction (0.0 to 1.0). Default: 0.25 (quarter Kelly).
    #[arg(long, default_value = "0.25")]
    pub kelly_fraction: f64,

    /// Seconds into window to start checking.
    /// Default: 150 (2.5 min) for 15m, 15 for 5m.
    #[arg(long)]
    pub observation_delay: Option<u64>,

    /// Seconds into window to stop checking.
    /// Default: 300 (5 min) for 15m, 60 for 5m.
    #[arg(long)]
    pub observation_end: Option<u64>,

    /// Minimum CLOB displacement from 0.50.
    /// Default: 0.15 for 15m, 0.10 for 5m.
    #[arg(long)]
    pub min_displacement: Option<f64>,

    /// Maximum entry price (default: 0.85).
    #[arg(long, default_value = "0.85")]
    pub max_entry_price: f64,

    /// Initial paper balance in USDC (paper mode only).
    #[arg(long, default_value = "1000")]
    pub paper_balance: f64,

    /// Maximum position per window in USDC. Default: 10.
    #[arg(long, default_value = "10")]
    pub max_position: f64,

    /// Maximum trades per 15-minute window. Default: 1.
    #[arg(long, default_value = "1")]
    pub max_trades_per_window: u32,

    /// Minimum edge required to trade (0.0 to 1.0). Default: 0.05 (5%).
    #[arg(long, default_value = "0.05")]
    pub min_edge: f64,

    /// Persist trades and sessions to database.
    #[arg(long)]
    pub persist: bool,

    /// Show verbose output (logs instead of dashboard).
    #[arg(short, long)]
    pub verbose: bool,

    /// Session ID for grouping trades (auto-generated if not set).
    #[arg(long)]
    pub session_id: Option<String>,

    /// UTC hours to skip signal generation (comma-separated, e.g., "4,9,21,22,23").
    #[arg(long, default_value = "4,9,21,22,23")]
    pub exclude_hours: String,

    /// Use FAK (Fill-and-Kill) as primary order type instead of FOK.
    /// Allows partial fills — better when book liquidity is thin.
    #[arg(long)]
    pub use_fak: bool,

    /// Require all displaced coins in a window to agree on direction.
    /// Solo coins are always allowed. Disagreement = skip minority.
    #[arg(long)]
    pub require_agreement: bool,

    /// Direction filter: "both" (default), "down-only", or "up-only".
    /// Analysis shows DOWN-only trades have 67.4% win rate vs 61.9% for UP.
    #[arg(long, default_value = "both")]
    pub direction_filter: String,

    /// Regime filter based on recent window outcomes: "none" (default),
    /// "non-bearish", "non-bullish", "bullish-only", "bearish-only".
    /// "non-bearish" + "down-only" is the best combo: 73% win rate.
    #[arg(long, default_value = "none")]
    pub regime_filter: String,

    /// Number of recent windows to consider for regime classification (default: 4).
    #[arg(long, default_value = "4")]
    pub regime_lookback: u32,

    /// Bet size multiplier for BULLISH regime (default: 1.0).
    /// e.g., 2.0 means 2x bet size when regime is bullish.
    #[arg(long, default_value = "1.0")]
    pub regime_mult_bullish: f64,

    /// Bet size multiplier for NEUTRAL regime (default: 1.0).
    #[arg(long, default_value = "1.0")]
    pub regime_mult_neutral: f64,

    /// Bet size multiplier for BEARISH regime (default: 1.0).
    /// Set to 0 to skip bearish regime entirely (same as regime-filter).
    #[arg(long, default_value = "1.0")]
    pub regime_mult_bearish: f64,

    /// Enable trend-following override on top of direction+regime filters.
    /// When macro trend is clear (3+ of last 4 windows same direction) and
    /// 3+ coins are displaced matching the trend, overrides direction and
    /// regime filters to take the trend trade.
    #[arg(long)]
    pub trend_following: bool,

    /// Max consecutive all-DOWN 5-min windows before suppressing mean-reversion override.
    /// When the streak reaches this threshold, UP trades during BEARISH macro are blocked.
    /// Set to 0 to disable the streak guard entirely.
    #[arg(long, default_value = "4")]
    pub mean_reversion_max_streak: u32,
}

impl ClobTimingArgs {
    /// Parses the market duration.
    pub fn parsed_market_duration(&self) -> Result<MarketDuration> {
        MarketDuration::from_str(&self.market_duration)
            .ok_or_else(|| anyhow::anyhow!("Invalid market duration '{}'. Use '5m' or '15m'", self.market_duration))
    }

    /// Parses the execution mode.
    pub fn execution_mode(&self) -> Result<ExecutionMode> {
        ExecutionMode::from_str(&self.mode).map_err(|e| anyhow::anyhow!(e))
    }

    /// Parses the duration string.
    pub fn parsed_duration(&self) -> Result<Duration> {
        parse_duration(&self.duration)
    }

    /// Parses the coins list.
    pub fn parsed_coins(&self) -> Vec<Coin> {
        self.coins
            .split(',')
            .filter_map(|s| Coin::from_slug(s.trim()))
            .collect()
    }

    /// Returns the fixed bet size as Decimal if set.
    pub fn fixed_bet_size(&self) -> Option<Decimal> {
        self.bet_size
            .map(|v| Decimal::from_str(&format!("{:.2}", v)).unwrap_or_default())
    }

    /// Parses the excluded hours string into a Vec<u8>.
    pub fn parsed_exclude_hours(&self) -> Vec<u8> {
        self.exclude_hours
            .split(',')
            .filter_map(|s| s.trim().parse::<u8>().ok())
            .filter(|&h| h < 24)
            .collect()
    }
}

/// Runs the clob-timing command.
pub async fn run(args: ClobTimingArgs) -> Result<()> {
    let market_duration = args.parsed_market_duration()?;
    let mode = args.execution_mode()?;
    let duration = args.parsed_duration()?;
    let coins = args.parsed_coins();

    if coins.is_empty() {
        anyhow::bail!("No valid coins specified. Use --coins btc,eth,sol,xrp");
    }

    // Apply duration-specific defaults when user didn't explicitly set values
    let is_5m = market_duration == MarketDuration::FiveMin;
    let observation_delay = args.observation_delay.unwrap_or(if is_5m { 60 } else { 150 });
    let observation_end = args.observation_end.unwrap_or(if is_5m { 150 } else { 300 });
    let min_displacement = args.min_displacement.unwrap_or(if is_5m { 0.05 } else { 0.15 });

    // Parse filters early so we know if DB is needed
    let direction_filter = DirectionFilter::from_str(&args.direction_filter)
        .map_err(|e| anyhow::anyhow!(e))?;
    let regime_filter = RegimeFilter::from_str(&args.regime_filter)
        .map_err(|e| anyhow::anyhow!(e))?;
    let needs_db = args.persist || regime_filter != RegimeFilter::None || args.trend_following;

    // Connect to database if persistence is enabled or regime filter needs it
    let db_pool = if needs_db {
        let db_reason = if args.persist && (regime_filter != RegimeFilter::None || args.trend_following) {
            "trade persistence + trend/regime filter"
        } else if args.persist {
            "trade persistence"
        } else if args.trend_following {
            "trend-following"
        } else {
            "regime filter"
        };
        let database_url = std::env::var("DATABASE_URL")
            .map_err(|_| anyhow::anyhow!("DATABASE_URL env var required for {}", db_reason))?;
        let pool = PgPool::connect(&database_url).await?;
        info!(reason = db_reason, "Database connected");
        Some(pool)
    } else {
        None
    };

    let session_id = args.session_id.clone();
    let mode_str = args.mode.clone();

    let excluded_hours = args.parsed_exclude_hours();

    info!(
        market_duration = %market_duration,
        mode = ?mode,
        coins = ?coins.iter().map(|c| c.slug_prefix()).collect::<Vec<_>>(),
        duration = ?duration,
        observation_delay = observation_delay,
        observation_end = observation_end,
        min_displacement = min_displacement,
        excluded_hours = ?excluded_hours,
        direction_filter = %direction_filter,
        regime_filter = %regime_filter,
        regime_lookback = args.regime_lookback,
        trend_following = args.trend_following,
        mean_reversion_max_streak = args.mean_reversion_max_streak,
        "Starting CLOB timing strategy"
    );

    // Build runner config
    let runner_config = ClobTimingConfig {
        coins: coins.clone(),
        market_duration,
        observation_start_secs: observation_delay,
        observation_end_secs: observation_end,
        min_displacement: Decimal::from_str(&format!("{:.2}", min_displacement))
            .unwrap_or(dec!(0.15)),
        max_entry_price: Decimal::from_str(&format!("{:.2}", args.max_entry_price))
            .unwrap_or(dec!(0.65)),
        poll_interval_secs: 5,
        gamma_rate_limit: 30,
        signal_buffer_size: 100,
        excluded_hours_utc: excluded_hours,
        require_agreement: args.require_agreement,
        direction_filter,
        regime_filter,
        regime_lookback: args.regime_lookback,
        trend_following: args.trend_following,
        mean_reversion_max_streak: args.mean_reversion_max_streak,
    };

    // Build executor config
    let executor_config = DirectionalExecutorConfig {
        kelly_fraction: args.kelly_fraction,
        fixed_bet_size: args.fixed_bet_size(),
        min_bet_size: dec!(5),
        max_bet_size: dec!(50),
        min_edge: args.min_edge,
        max_position_per_window: Decimal::from_str(&format!("{:.2}", args.max_position))
            .unwrap_or(dec!(10)),
        max_trades_per_window: args.max_trades_per_window,
        observe_mode: false,
        fee_rate: dec!(0.10),
        stats_interval_secs: 5,
        settlement_interval_secs: 30,
        buy_slippage: dec!(0.05),
        max_retries: 1,
        max_entry_price: Decimal::from_str(&format!("{:.2}", args.max_entry_price))
            .unwrap_or(dec!(0.85)),
        market_duration,
        use_fak_primary: args.use_fak || is_5m,
        regime_bet_multipliers: {
            let mut m = HashMap::new();
            if (args.regime_mult_bullish - 1.0).abs() > f64::EPSILON {
                m.insert("BULLISH".to_string(), args.regime_mult_bullish);
            }
            if (args.regime_mult_neutral - 1.0).abs() > f64::EPSILON {
                m.insert("NEUTRAL".to_string(), args.regime_mult_neutral);
            }
            if (args.regime_mult_bearish - 1.0).abs() > f64::EPSILON {
                m.insert("BEARISH".to_string(), args.regime_mult_bearish);
            }
            m
        },
    };

    if !executor_config.regime_bet_multipliers.is_empty() {
        info!(
            multipliers = ?executor_config.regime_bet_multipliers,
            "Regime-based tiered sizing enabled"
        );
    }

    // Create runner (returns shared WebSocket book source for executor)
    // Pass db_pool clone if regime filter needs it
    let runner_pool = if regime_filter != RegimeFilter::None || args.trend_following {
        db_pool.clone()
    } else {
        None
    };
    let (runner, signal_rx, book_source) = ClobTimingRunner::new(runner_config, runner_pool);
    let runner_stop = runner.stop_handle();
    let runner_stats = runner.stats();

    match mode {
        ExecutionMode::Paper => {
            let paper_config = PaperExecutorConfig {
                initial_balance: Decimal::from_str(&format!("{:.2}", args.paper_balance))
                    .unwrap_or(dec!(1000)),
                ..Default::default()
            };
            let paper_executor = PaperExecutor::new(paper_config);
            run_with_executor(
                paper_executor,
                executor_config,
                runner,
                runner_stop,
                runner_stats,
                signal_rx,
                duration,
                db_pool,
                session_id,
                mode_str,
                Some(book_source),
            )
            .await
        }
        ExecutionMode::Live => {
            let mut live_config = LiveExecutorConfig::mainnet();
            live_config.hard_limits = HardLimits::micro_testing();
            live_config.hard_limits.max_order_value = dec!(50);
            live_config.hard_limits.max_daily_volume = Decimal::MAX;
            // 15-min crypto markets have feesEnabled=true with 10% taker fee.
            // neg_risk is false for these markets (standard CTF exchange).
            live_config.clob_config.taker_fee_bps = 1000;
            let mut live_executor = LiveExecutor::new(live_config).await?;
            live_executor.authenticate().await?;

            // Try to query the taker fee rate from the CLOB API to confirm.
            // If it fails, we already have the correct defaults above.
            let gamma = GammaClient::new();
            let probe_markets = gamma.get_markets_for_coins_with_duration(&coins, market_duration).await;
            if let Some(token) = probe_markets.first().and_then(|m| m.up_token()) {
                if let Err(e) = live_executor.configure_fee_rate(&token.token_id).await {
                    info!("Fee rate API unavailable, using default 1000 bps for {} crypto", market_duration);
                    tracing::debug!(error = %e, "Fee rate query detail");
                }
            }

            run_with_executor(
                live_executor,
                executor_config,
                runner,
                runner_stop,
                runner_stats,
                signal_rx,
                duration,
                db_pool,
                session_id,
                mode_str,
                Some(book_source),
            )
            .await
        }
    }
}

/// Runs the system with a specific executor type.
async fn run_with_executor<E: PolymarketExecutor + 'static>(
    executor: E,
    config: DirectionalExecutorConfig,
    runner: ClobTimingRunner,
    runner_stop: Arc<AtomicBool>,
    runner_stats: Arc<tokio::sync::RwLock<algo_trade_polymarket::arbitrage::clob_timing_runner::ClobTimingRunnerStats>>,
    signal_rx: tokio::sync::mpsc::Receiver<algo_trade_polymarket::arbitrage::directional_detector::DirectionalSignal>,
    duration: Duration,
    db_pool: Option<PgPool>,
    session_id: Option<String>,
    mode: String,
    book_source: Option<algo_trade_polymarket::arbitrage::clob_timing_runner::SharedBookSource>,
) -> Result<()> {
    let duration_label = config.market_duration.slug_label().to_uppercase();
    let mut dir_executor = match db_pool {
        Some(pool) => DirectionalExecutor::with_persistence(executor, config, pool, session_id, mode),
        None => DirectionalExecutor::new(executor, config),
    };
    dir_executor.set_dashboard_title(&format!("CLOB {} First-Move Timing Strategy", duration_label));
    dir_executor.set_clob_timing_stats(runner_stats);
    if let Some(source) = book_source {
        dir_executor.set_book_source(source);
    }
    let executor_stop = dir_executor.stop_handle();

    // Spawn runner
    let runner_handle = tokio::spawn(async move {
        if let Err(e) = runner.run().await {
            error!("CLOB timing runner error: {}", e);
        }
    });

    // Duration timer
    let stop_clone = executor_stop.clone();
    let runner_stop_clone = runner_stop.clone();
    tokio::spawn(async move {
        tokio::time::sleep(duration).await;
        info!("Duration elapsed, stopping...");
        stop_clone.store(true, Ordering::SeqCst);
        runner_stop_clone.store(true, Ordering::SeqCst);
    });

    // Ctrl+C handler
    let stop_ctrlc = executor_stop.clone();
    let runner_stop_ctrlc = runner_stop.clone();
    tokio::spawn(async move {
        if tokio::signal::ctrl_c().await.is_ok() {
            info!("Ctrl+C received, shutting down...");
            stop_ctrlc.store(true, Ordering::SeqCst);
            runner_stop_ctrlc.store(true, Ordering::SeqCst);
        }
    });

    // Run executor (blocks until done)
    dir_executor.run(signal_rx).await?;

    // Cleanup
    runner_stop.store(true, Ordering::SeqCst);
    runner_handle.abort();

    Ok(())
}
