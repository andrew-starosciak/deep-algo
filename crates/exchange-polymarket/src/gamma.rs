//! Gamma API client for 15-minute market discovery.
//!
//! Uses the Gamma API to discover 15-minute Up/Down binary markets
//! that are not available through the CLOB API.

use crate::models::{Coin, GammaEvent, Market, MarketDuration};
use anyhow::{anyhow, Result};
use chrono::{DateTime, Utc};
use rust_decimal::Decimal;
use rust_decimal_macros::dec;
use governor::{Quota, RateLimiter};
use nonzero_ext::nonzero;
use reqwest::Client;
use std::num::NonZeroU32;
use std::sync::Arc;

/// Gamma API base URL.
pub const GAMMA_API_URL: &str = "https://gamma-api.polymarket.com";

/// Gamma API client for 15-minute market discovery.
pub struct GammaClient {
    /// HTTP client
    http: Client,
    /// Base URL for API
    base_url: String,
    /// Rate limiter (requests per minute)
    rate_limiter: Arc<
        RateLimiter<
            governor::state::NotKeyed,
            governor::state::InMemoryState,
            governor::clock::DefaultClock,
        >,
    >,
}

impl GammaClient {
    /// Creates a new client with default settings.
    ///
    /// Rate limited to 30 requests per minute by default.
    pub fn new() -> Self {
        Self::with_rate_limit(nonzero!(30u32))
    }

    /// Creates a new client with custom rate limit.
    pub fn with_rate_limit(requests_per_minute: NonZeroU32) -> Self {
        let quota = Quota::per_minute(requests_per_minute);
        let rate_limiter = Arc::new(RateLimiter::direct(quota));

        Self {
            http: Client::new(),
            base_url: GAMMA_API_URL.to_string(),
            rate_limiter,
        }
    }

    /// Sets a custom base URL (useful for testing).
    #[must_use]
    pub fn with_base_url(mut self, url: impl Into<String>) -> Self {
        self.base_url = url.into();
        self
    }

    /// Returns the base URL.
    #[must_use]
    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    /// Waits for rate limit and makes a GET request.
    async fn get<T: serde::de::DeserializeOwned>(&self, path: &str) -> Result<T> {
        self.rate_limiter.until_ready().await;

        let url = format!("{}{}", self.base_url, path);
        tracing::debug!("GET {}", url);

        let response = self
            .http
            .get(&url)
            .header("Accept", "application/json")
            .send()
            .await?;

        if !response.status().is_success() {
            let status = response.status();
            let text = response.text().await.unwrap_or_default();
            return Err(anyhow!("Gamma API error {}: {}", status, text));
        }

        let body = response.json::<T>().await?;
        Ok(body)
    }

    // ========================================================================
    // Duration-parameterized methods (work for both 5m and 15m markets)
    // ========================================================================

    /// Calculates the window timestamp for a given time and duration.
    ///
    /// Returns the start of the current window as Unix timestamp.
    /// Formula: `timestamp = (unix_time / window_secs) * window_secs`
    #[must_use]
    pub fn calculate_window_timestamp_for(time: DateTime<Utc>, duration: MarketDuration) -> i64 {
        let unix_time = time.timestamp();
        let secs = duration.window_secs();
        (unix_time / secs) * secs
    }

    /// Generates the event slug for a coin, timestamp, and duration.
    ///
    /// Format: `{coin}-updown-{duration_label}-{timestamp}`
    #[must_use]
    pub fn generate_event_slug_for(
        coin: Coin,
        window_timestamp: i64,
        duration: MarketDuration,
    ) -> String {
        format!(
            "{}-updown-{}-{}",
            coin.slug_prefix(),
            duration.slug_label(),
            window_timestamp
        )
    }

    /// Gets the market event for a specific coin, time, and duration.
    pub async fn get_event(
        &self,
        coin: Coin,
        time: DateTime<Utc>,
        duration: MarketDuration,
    ) -> Result<GammaEvent> {
        let window_timestamp = Self::calculate_window_timestamp_for(time, duration);
        let slug = Self::generate_event_slug_for(coin, window_timestamp, duration);
        let path = format!("/events?slug={}", slug);

        tracing::debug!(
            coin = coin.slug_prefix(),
            duration = %duration,
            window_timestamp = window_timestamp,
            slug = %slug,
            "Fetching market event"
        );

        let events: Vec<GammaEvent> = self.get(&path).await?;

        events
            .into_iter()
            .next()
            .ok_or_else(|| anyhow!("No event found for slug: {}", slug))
    }

    /// Gets the current market for a coin and duration.
    pub async fn get_current_market(
        &self,
        coin: Coin,
        duration: MarketDuration,
    ) -> Result<Market> {
        let now = Utc::now();
        let event = self.get_event(coin, now, duration).await?;

        event
            .markets
            .into_iter()
            .next()
            .and_then(|m| m.to_market())
            .ok_or_else(|| anyhow!("No valid market in event"))
    }

    /// Gets the outcome of a resolved market for a given duration.
    pub async fn get_market_outcome_for(
        &self,
        coin: Coin,
        window_end: DateTime<Utc>,
        duration: MarketDuration,
    ) -> Result<Option<String>> {
        let window_secs = duration.window_secs();
        let window_timestamp = Self::calculate_window_timestamp_for(
            window_end - chrono::Duration::seconds(window_secs),
            duration,
        );
        let slug = Self::generate_event_slug_for(coin, window_timestamp, duration);
        let path = format!("/events?slug={}", slug);

        tracing::debug!(
            coin = coin.slug_prefix(),
            duration = %duration,
            window_timestamp = window_timestamp,
            slug = %slug,
            "Fetching resolved market outcome"
        );

        let events: Vec<GammaEvent> = match self.get(&path).await {
            Ok(e) => e,
            Err(e) => {
                tracing::debug!(error = %e, "Failed to fetch event for outcome");
                return Ok(None);
            }
        };

        let event = match events.into_iter().next() {
            Some(e) => e,
            None => {
                tracing::debug!(slug = %slug, "No event found for outcome");
                return Ok(None);
            }
        };

        for gamma_market in &event.markets {
            if let Some(market) = gamma_market.to_market() {
                for token in &market.tokens {
                    if let Some(is_winner) = token.winner {
                        if is_winner {
                            let outcome = token.outcome.to_uppercase();
                            tracing::info!(
                                coin = coin.slug_prefix(),
                                duration = %duration,
                                outcome = %outcome,
                                token_id = %token.token_id,
                                "Got market outcome from Gamma API (token winner)"
                            );
                            return Ok(Some(outcome));
                        }
                    }
                }
            }

            if let Some((up_price, down_price)) = gamma_market.parse_outcome_prices() {
                if up_price == Decimal::ONE && down_price == Decimal::ZERO {
                    return Ok(Some("UP".to_string()));
                } else if up_price == Decimal::ZERO && down_price == Decimal::ONE {
                    return Ok(Some("DOWN".to_string()));
                }
            }
        }

        Ok(None)
    }

    /// Gets markets for specific coins and duration.
    pub async fn get_markets_for_coins_with_duration(
        &self,
        coins: &[Coin],
        duration: MarketDuration,
    ) -> Vec<Market> {
        let futures: Vec<_> = coins
            .iter()
            .map(|coin| async move {
                match self.get_current_market(*coin, duration).await {
                    Ok(market) => Some(market),
                    Err(e) => {
                        tracing::warn!(
                            coin = coin.slug_prefix(),
                            duration = %duration,
                            error = %e,
                            "Failed to fetch market"
                        );
                        None
                    }
                }
            })
            .collect();

        futures_util::future::join_all(futures)
            .await
            .into_iter()
            .flatten()
            .collect()
    }

    /// Gets market outcome using relaxed thresholds for a given duration.
    pub async fn get_market_outcome_relaxed_for(
        &self,
        coin: Coin,
        window_end: DateTime<Utc>,
        duration: MarketDuration,
    ) -> Result<Option<String>> {
        let window_secs = duration.window_secs();
        let window_timestamp = Self::calculate_window_timestamp_for(
            window_end - chrono::Duration::seconds(window_secs),
            duration,
        );
        let slug = Self::generate_event_slug_for(coin, window_timestamp, duration);
        let path = format!("/events?slug={}", slug);

        let events: Vec<GammaEvent> = match self.get(&path).await {
            Ok(e) => e,
            Err(e) => {
                tracing::debug!(error = %e, "Failed to fetch event for relaxed outcome");
                return Ok(None);
            }
        };

        let event = match events.into_iter().next() {
            Some(e) => e,
            None => return Ok(None),
        };

        let threshold_high = dec!(0.90);
        let threshold_low = dec!(0.10);

        for gamma_market in &event.markets {
            if let Some((up_price, down_price)) = gamma_market.parse_outcome_prices() {
                if up_price >= threshold_high && down_price <= threshold_low {
                    tracing::info!(
                        coin = coin.slug_prefix(),
                        duration = %duration,
                        outcome = "UP",
                        up_price = %up_price,
                        down_price = %down_price,
                        "Got market outcome from Gamma API (relaxed threshold)"
                    );
                    return Ok(Some("UP".to_string()));
                } else if down_price >= threshold_high && up_price <= threshold_low {
                    tracing::info!(
                        coin = coin.slug_prefix(),
                        duration = %duration,
                        outcome = "DOWN",
                        up_price = %up_price,
                        down_price = %down_price,
                        "Got market outcome from Gamma API (relaxed threshold)"
                    );
                    return Ok(Some("DOWN".to_string()));
                }
            }
        }

        Ok(None)
    }

    // ========================================================================
    // 15-minute convenience wrappers (backwards-compatible)
    // ========================================================================

    /// Calculates the 15-minute window timestamp for a given time.
    ///
    /// Returns the start of the current 15-minute window as Unix timestamp.
    /// Formula: `timestamp = (unix_time / 900) * 900`
    #[must_use]
    pub fn calculate_window_timestamp(time: DateTime<Utc>) -> i64 {
        Self::calculate_window_timestamp_for(time, MarketDuration::FifteenMin)
    }

    /// Generates the event slug for a coin and timestamp (15-minute).
    ///
    /// Format: `{coin}-updown-15m-{timestamp}`
    #[must_use]
    pub fn generate_event_slug(coin: Coin, window_timestamp: i64) -> String {
        Self::generate_event_slug_for(coin, window_timestamp, MarketDuration::FifteenMin)
    }

    /// Gets the 15-minute market event for a specific coin and time.
    pub async fn get_15min_event(&self, coin: Coin, time: DateTime<Utc>) -> Result<GammaEvent> {
        self.get_event(coin, time, MarketDuration::FifteenMin).await
    }

    /// Gets the current 15-minute market for a coin.
    pub async fn get_current_15min_market(&self, coin: Coin) -> Result<Market> {
        self.get_current_market(coin, MarketDuration::FifteenMin).await
    }

    /// Gets current 15-minute markets for all supported coins.
    pub async fn get_all_current_15min_markets(&self) -> Vec<Market> {
        let mut markets = Vec::new();

        for coin in Coin::all() {
            match self.get_current_15min_market(*coin).await {
                Ok(market) => {
                    tracing::debug!(
                        coin = coin.slug_prefix(),
                        condition_id = %market.condition_id,
                        up_price = ?market.up_price(),
                        down_price = ?market.down_price(),
                        "Discovered 15-min market"
                    );
                    markets.push(market);
                }
                Err(e) => {
                    tracing::warn!(
                        coin = coin.slug_prefix(),
                        error = %e,
                        "Failed to fetch 15-min market"
                    );
                }
            }
        }

        markets
    }

    /// Gets 15-minute markets for specific coins only.
    pub async fn get_15min_markets_for_coins(&self, coins: &[Coin]) -> Vec<Market> {
        let futures: Vec<_> = coins
            .iter()
            .map(|coin| async move {
                match self.get_current_15min_market(*coin).await {
                    Ok(market) => Some(market),
                    Err(e) => {
                        tracing::warn!(
                            coin = coin.slug_prefix(),
                            error = %e,
                            "Failed to fetch 15-min market"
                        );
                        None
                    }
                }
            })
            .collect();

        futures_util::future::join_all(futures)
            .await
            .into_iter()
            .flatten()
            .collect()
    }

    /// Gets the outcome of a resolved 15-minute market.
    pub async fn get_market_outcome(
        &self,
        coin: Coin,
        window_end: DateTime<Utc>,
    ) -> Result<Option<String>> {
        self.get_market_outcome_for(coin, window_end, MarketDuration::FifteenMin)
            .await
    }

    /// Gets market outcome using relaxed thresholds for stuck settlements.
    pub async fn get_market_outcome_relaxed(
        &self,
        coin: Coin,
        window_end: DateTime<Utc>,
    ) -> Result<Option<String>> {
        let window_timestamp =
            Self::calculate_window_timestamp(window_end - chrono::Duration::minutes(15));
        let slug = Self::generate_event_slug(coin, window_timestamp);
        let path = format!("/events?slug={}", slug);

        let events: Vec<GammaEvent> = match self.get(&path).await {
            Ok(e) => e,
            Err(e) => {
                tracing::debug!(error = %e, "Failed to fetch event for relaxed outcome");
                return Ok(None);
            }
        };

        let event = match events.into_iter().next() {
            Some(e) => e,
            None => return Ok(None),
        };

        let threshold_high = dec!(0.90);
        let threshold_low = dec!(0.10);

        for gamma_market in &event.markets {
            if let Some((up_price, down_price)) = gamma_market.parse_outcome_prices() {
                if up_price >= threshold_high && down_price <= threshold_low {
                    tracing::info!(
                        coin = coin.slug_prefix(),
                        outcome = "UP",
                        up_price = %up_price,
                        down_price = %down_price,
                        "Got market outcome from Gamma API (relaxed threshold)"
                    );
                    return Ok(Some("UP".to_string()));
                } else if down_price >= threshold_high && up_price <= threshold_low {
                    tracing::info!(
                        coin = coin.slug_prefix(),
                        outcome = "DOWN",
                        up_price = %up_price,
                        down_price = %down_price,
                        "Got market outcome from Gamma API (relaxed threshold)"
                    );
                    return Ok(Some("DOWN".to_string()));
                }
            }
        }

        Ok(None)
    }

    /// Gets outcomes for multiple coins at once.
    pub async fn get_market_outcomes(
        &self,
        coins: &[Coin],
        window_end: DateTime<Utc>,
    ) -> std::collections::HashMap<Coin, String> {
        let mut outcomes = std::collections::HashMap::new();

        for coin in coins {
            if let Ok(Some(outcome)) = self.get_market_outcome(*coin, window_end).await {
                outcomes.insert(*coin, outcome);
            }
        }

        outcomes
    }
}

impl Default for GammaClient {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::MarketDuration;
    use chrono::TimeZone;
    use rust_decimal_macros::dec;
    use wiremock::matchers::{method, path, query_param};
    use wiremock::{Mock, MockServer, ResponseTemplate};

    #[test]
    fn test_calculate_window_timestamp_aligned() {
        // 2026-01-31 12:00:00 UTC - already aligned
        let time = Utc.with_ymd_and_hms(2026, 1, 31, 12, 0, 0).unwrap();
        let ts = GammaClient::calculate_window_timestamp(time);
        assert_eq!(ts % 900, 0);
    }

    #[test]
    fn test_calculate_window_timestamp_mid_window() {
        // 2026-01-31 12:07:30 UTC - mid-window
        let time = Utc.with_ymd_and_hms(2026, 1, 31, 12, 7, 30).unwrap();
        let ts = GammaClient::calculate_window_timestamp(time);
        assert_eq!(ts % 900, 0);

        // Should round down to :00
        let expected = Utc.with_ymd_and_hms(2026, 1, 31, 12, 0, 0).unwrap();
        assert_eq!(ts, expected.timestamp());
    }

    #[test]
    fn test_calculate_window_timestamp_next_window() {
        // 2026-01-31 12:15:00 UTC - next window
        let time = Utc.with_ymd_and_hms(2026, 1, 31, 12, 15, 0).unwrap();
        let ts = GammaClient::calculate_window_timestamp(time);
        assert_eq!(ts % 900, 0);
        assert_eq!(ts, time.timestamp());
    }

    #[test]
    fn test_generate_event_slug() {
        let ts = 1769860800;

        assert_eq!(
            GammaClient::generate_event_slug(Coin::Btc, ts),
            "btc-updown-15m-1769860800"
        );
        assert_eq!(
            GammaClient::generate_event_slug(Coin::Eth, ts),
            "eth-updown-15m-1769860800"
        );
        assert_eq!(
            GammaClient::generate_event_slug(Coin::Sol, ts),
            "sol-updown-15m-1769860800"
        );
        assert_eq!(
            GammaClient::generate_event_slug(Coin::Xrp, ts),
            "xrp-updown-15m-1769860800"
        );
    }

    #[test]
    fn test_client_creation() {
        let client = GammaClient::new();
        assert_eq!(client.base_url(), GAMMA_API_URL);
    }

    #[test]
    fn test_client_with_base_url() {
        let client = GammaClient::new().with_base_url("http://localhost:8080");
        assert_eq!(client.base_url(), "http://localhost:8080");
    }

    #[tokio::test]
    async fn test_get_15min_event_success() {
        let mock_server = MockServer::start().await;

        // Calculate the expected timestamp for 2026-01-31 12:05:00
        let time = Utc.with_ymd_and_hms(2026, 1, 31, 12, 5, 0).unwrap();
        let expected_ts = GammaClient::calculate_window_timestamp(time);
        let expected_slug = format!("btc-updown-15m-{}", expected_ts);

        Mock::given(method("GET"))
            .and(path("/events"))
            .and(query_param("slug", &expected_slug))
            .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!([
                {
                    "slug": expected_slug,
                    "title": "BTC 15-min Up/Down",
                    "markets": [{
                        "conditionId": "0xabc123",
                        "outcomePrices": "[\"0.53\", \"0.47\"]",
                        "clobTokenIds": "[\"token1\", \"token2\"]",
                        "liquidity": "10000.00",
                        "endDate": "2026-01-31T12:15:00Z",
                        "question": "Will BTC go up?",
                        "active": true
                    }]
                }
            ])))
            .mount(&mock_server)
            .await;

        let client = GammaClient::new().with_base_url(mock_server.uri());

        let event = client.get_15min_event(Coin::Btc, time).await.unwrap();

        assert_eq!(event.slug, expected_slug);
        assert_eq!(event.markets.len(), 1);
        assert_eq!(event.markets[0].condition_id, "0xabc123");
    }

    #[tokio::test]
    async fn test_get_15min_event_not_found() {
        let mock_server = MockServer::start().await;

        Mock::given(method("GET"))
            .and(path("/events"))
            .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!([])))
            .mount(&mock_server)
            .await;

        let client = GammaClient::new().with_base_url(mock_server.uri());

        let result = client.get_15min_event(Coin::Btc, Utc::now()).await;
        assert!(result.is_err());
        assert!(result.unwrap_err().to_string().contains("No event found"));
    }

    #[tokio::test]
    async fn test_get_current_15min_market() {
        let mock_server = MockServer::start().await;

        Mock::given(method("GET"))
            .and(path("/events"))
            .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!([
                {
                    "slug": "btc-updown-15m-test",
                    "title": "BTC 15-min",
                    "markets": [{
                        "conditionId": "0xmarket1",
                        "outcomePrices": "[\"0.60\", \"0.40\"]",
                        "clobTokenIds": "[\"up-id\", \"down-id\"]",
                        "liquidity": "15000.00",
                        "question": "BTC Up or Down",
                        "active": true
                    }]
                }
            ])))
            .mount(&mock_server)
            .await;

        let client = GammaClient::new().with_base_url(mock_server.uri());

        let market = client.get_current_15min_market(Coin::Btc).await.unwrap();

        assert_eq!(market.condition_id, "0xmarket1");
        assert!(market.is_15min_market());
        assert_eq!(market.up_price(), Some(dec!(0.60)));
        assert_eq!(market.down_price(), Some(dec!(0.40)));
        assert_eq!(market.liquidity, Some(dec!(15000.00)));
    }

    #[tokio::test]
    async fn test_get_all_current_15min_markets() {
        let mock_server = MockServer::start().await;

        // This will match all requests to /events
        Mock::given(method("GET"))
            .and(path("/events"))
            .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!([
                {
                    "slug": "test-market",
                    "markets": [{
                        "conditionId": "0xtest",
                        "outcomePrices": "[\"0.50\", \"0.50\"]",
                        "clobTokenIds": "[\"up\", \"down\"]",
                        "active": true
                    }]
                }
            ])))
            .mount(&mock_server)
            .await;

        let client = GammaClient::new().with_base_url(mock_server.uri());

        let markets = client.get_all_current_15min_markets().await;

        // Should get 4 markets (one per coin)
        assert_eq!(markets.len(), 4);
        for market in &markets {
            assert!(market.is_15min_market());
        }
    }

    #[tokio::test]
    async fn test_get_15min_markets_for_coins() {
        let mock_server = MockServer::start().await;

        Mock::given(method("GET"))
            .and(path("/events"))
            .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!([
                {
                    "slug": "test",
                    "markets": [{
                        "conditionId": "0xtest",
                        "outcomePrices": "[\"0.55\", \"0.45\"]",
                        "clobTokenIds": "[\"up\", \"down\"]",
                        "active": true
                    }]
                }
            ])))
            .mount(&mock_server)
            .await;

        let client = GammaClient::new().with_base_url(mock_server.uri());

        let markets = client
            .get_15min_markets_for_coins(&[Coin::Btc, Coin::Eth])
            .await;

        // Should get 2 markets (BTC and ETH only)
        assert_eq!(markets.len(), 2);
    }

    // ========== Duration-parameterized tests ==========

    #[test]
    fn test_calculate_window_timestamp_for_5m() {
        // 2026-01-31 12:03:00 UTC - mid 5-min window
        let time = Utc.with_ymd_and_hms(2026, 1, 31, 12, 3, 0).unwrap();
        let ts = GammaClient::calculate_window_timestamp_for(time, MarketDuration::FiveMin);
        assert_eq!(ts % 300, 0);

        // Should round down to 12:00:00
        let expected = Utc.with_ymd_and_hms(2026, 1, 31, 12, 0, 0).unwrap();
        assert_eq!(ts, expected.timestamp());
    }

    #[test]
    fn test_calculate_window_timestamp_for_5m_aligned() {
        // 2026-01-31 12:05:00 UTC - exactly on boundary
        let time = Utc.with_ymd_and_hms(2026, 1, 31, 12, 5, 0).unwrap();
        let ts = GammaClient::calculate_window_timestamp_for(time, MarketDuration::FiveMin);
        assert_eq!(ts, time.timestamp());
    }

    #[test]
    fn test_calculate_window_timestamp_for_15m_matches_legacy() {
        let time = Utc.with_ymd_and_hms(2026, 1, 31, 12, 7, 30).unwrap();
        let legacy = GammaClient::calculate_window_timestamp(time);
        let parameterized =
            GammaClient::calculate_window_timestamp_for(time, MarketDuration::FifteenMin);
        assert_eq!(legacy, parameterized);
    }

    #[test]
    fn test_generate_event_slug_for_5m() {
        let ts = 1769860800;
        assert_eq!(
            GammaClient::generate_event_slug_for(Coin::Btc, ts, MarketDuration::FiveMin),
            "btc-updown-5m-1769860800"
        );
        assert_eq!(
            GammaClient::generate_event_slug_for(Coin::Sol, ts, MarketDuration::FiveMin),
            "sol-updown-5m-1769860800"
        );
    }

    #[test]
    fn test_generate_event_slug_for_15m_matches_legacy() {
        let ts = 1769860800;
        let legacy = GammaClient::generate_event_slug(Coin::Btc, ts);
        let parameterized =
            GammaClient::generate_event_slug_for(Coin::Btc, ts, MarketDuration::FifteenMin);
        assert_eq!(legacy, parameterized);
    }

    #[tokio::test]
    async fn test_get_event_5m() {
        let mock_server = MockServer::start().await;

        let time = Utc.with_ymd_and_hms(2026, 1, 31, 12, 2, 0).unwrap();
        let expected_ts =
            GammaClient::calculate_window_timestamp_for(time, MarketDuration::FiveMin);
        let expected_slug = format!("btc-updown-5m-{}", expected_ts);

        Mock::given(method("GET"))
            .and(path("/events"))
            .and(query_param("slug", &expected_slug))
            .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!([
                {
                    "slug": expected_slug,
                    "title": "BTC 5-min Up/Down",
                    "markets": [{
                        "conditionId": "0x5min123",
                        "outcomePrices": "[\"0.48\", \"0.52\"]",
                        "clobTokenIds": "[\"token1\", \"token2\"]",
                        "liquidity": "5000.00",
                        "endDate": "2026-01-31T12:05:00Z",
                        "question": "Will BTC go up? (5m)",
                        "active": true
                    }]
                }
            ])))
            .mount(&mock_server)
            .await;

        let client = GammaClient::new().with_base_url(mock_server.uri());

        let event = client
            .get_event(Coin::Btc, time, MarketDuration::FiveMin)
            .await
            .unwrap();

        assert_eq!(event.slug, expected_slug);
        assert_eq!(event.markets.len(), 1);
        assert_eq!(event.markets[0].condition_id, "0x5min123");
    }

    #[tokio::test]
    async fn test_api_error_handling() {
        let mock_server = MockServer::start().await;

        Mock::given(method("GET"))
            .and(path("/events"))
            .respond_with(ResponseTemplate::new(500).set_body_string("Internal Server Error"))
            .mount(&mock_server)
            .await;

        let client = GammaClient::new().with_base_url(mock_server.uri());

        let result = client.get_15min_event(Coin::Btc, Utc::now()).await;

        assert!(result.is_err());
        let err = result.unwrap_err().to_string();
        assert!(err.contains("500") || err.contains("Internal Server Error"));
    }
}
