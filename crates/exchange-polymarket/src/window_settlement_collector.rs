//! Window settlement collector.
//!
//! Polls the Gamma API every 30 seconds to check for resolved
//! market windows and records the settlement outcome.

use algo_trade_data::WindowSettlementRecord;
use chrono::{DateTime, Duration, Utc};
use std::collections::HashSet;
use tokio::sync::mpsc;

use crate::gamma::GammaClient;
use crate::models::{Coin, MarketDuration};

/// Collector that polls for resolved window settlements.
pub struct WindowSettlementCollector {
    gamma: GammaClient,
    coins: Vec<Coin>,
    tx: mpsc::Sender<WindowSettlementRecord>,
    session_id: Option<String>,
    duration: MarketDuration,
    /// Set of (coin_slug, window_start_ts) already settled — avoids duplicates.
    settled: HashSet<(String, i64)>,
}

impl WindowSettlementCollector {
    /// Creates a new settlement collector for 15-minute markets (default).
    pub fn new(
        gamma: GammaClient,
        coins: Vec<Coin>,
        tx: mpsc::Sender<WindowSettlementRecord>,
    ) -> Self {
        Self {
            gamma,
            coins,
            tx,
            session_id: None,
            duration: MarketDuration::FifteenMin,
            settled: HashSet::new(),
        }
    }

    /// Sets the market duration for this collector.
    #[must_use]
    pub fn with_duration(mut self, duration: MarketDuration) -> Self {
        self.duration = duration;
        self
    }

    /// Sets an optional session ID for tagging records.
    #[must_use]
    pub fn with_session_id(mut self, session_id: String) -> Self {
        self.session_id = Some(session_id);
        self
    }

    /// Runs the collector loop, polling every 30 seconds.
    pub async fn run(&mut self) -> anyhow::Result<()> {
        let mut interval = tokio::time::interval(std::time::Duration::from_secs(30));

        loop {
            interval.tick().await;

            let now = Utc::now();
            self.check_settlements(now).await;
            self.prune_old_entries(now);
        }
    }

    /// Checks all recent closed windows for settlements.
    async fn check_settlements(&mut self, now: DateTime<Utc>) {
        let window_secs = self.duration.window_secs();
        // Look back ~2 hours: 8 windows for 15m, 24 windows for 5m
        let window_count: i64 = 7200 / window_secs;

        for coin in self.coins.clone() {
            for i in 1..=window_count {
                let window_end_approx = now - Duration::seconds(window_secs * (i - 1));
                let window_start_ts = GammaClient::calculate_window_timestamp_for(
                    window_end_approx - Duration::seconds(window_secs),
                    self.duration,
                );
                let window_end_ts = window_start_ts + window_secs;

                let window_start =
                    DateTime::from_timestamp(window_start_ts, 0).unwrap_or(now);
                let window_end =
                    DateTime::from_timestamp(window_end_ts, 0).unwrap_or(now);

                // Skip if window hasn't been closed long enough (need 2+ min for resolution)
                let min_settle_time = window_end + Duration::minutes(2);
                if now < min_settle_time {
                    continue;
                }

                // Skip if already settled
                let key = (coin.slug_prefix().to_string(), window_start_ts);
                if self.settled.contains(&key) {
                    continue;
                }

                // Query Gamma API for outcome
                match self
                    .gamma
                    .get_market_outcome_for(coin, window_end, self.duration)
                    .await
                {
                    Ok(Some(outcome)) => {
                        let slug = GammaClient::generate_event_slug_for(
                            coin,
                            window_start_ts,
                            self.duration,
                        );
                        let condition_id = self
                            .gamma
                            .get_event(coin, window_start, self.duration)
                            .await
                            .ok()
                            .and_then(|event| {
                                event
                                    .markets
                                    .first()
                                    .map(|m| m.condition_id.clone())
                            });

                        let record = WindowSettlementRecord {
                            window_start,
                            coin: coin.slug_prefix().to_string(),
                            window_end,
                            outcome,
                            settlement_source: "gamma".to_string(),
                            gamma_slug: Some(slug),
                            condition_id,
                            settled_at: Utc::now(),
                            session_id: self.session_id.clone(),
                            window_duration_secs: window_secs as i32,
                        };

                        if self.tx.send(record).await.is_err() {
                            tracing::info!(
                                "Settlement collector channel closed, stopping"
                            );
                            return;
                        }

                        self.settled.insert(key);

                        tracing::info!(
                            coin = coin.slug_prefix(),
                            duration = %self.duration,
                            window_start = %window_start,
                            "Recorded window settlement"
                        );
                    }
                    Ok(None) => {
                        tracing::debug!(
                            coin = coin.slug_prefix(),
                            duration = %self.duration,
                            window_start = %window_start,
                            "Window not yet resolved"
                        );
                    }
                    Err(e) => {
                        tracing::warn!(
                            coin = coin.slug_prefix(),
                            duration = %self.duration,
                            window_start = %window_start,
                            error = %e,
                            "Failed to check settlement"
                        );
                    }
                }
            }
        }
    }

    /// Removes entries older than 3 hours from the settled set.
    fn prune_old_entries(&mut self, now: DateTime<Utc>) {
        let cutoff = now.timestamp() - 3 * 3600; // 3 hours ago
        self.settled.retain(|(_coin, ts)| *ts > cutoff);
    }
}
