-- V020: Trending OI snapshots for smart money positioning analysis.
-- Tracks ATM +/- 7 strikes OI changes over time to determine trend direction,
-- detect reversals, and feed into options_positioning scoring.

CREATE TABLE IF NOT EXISTS trending_oi_snapshots (
    timestamp TIMESTAMPTZ NOT NULL,
    ticker TEXT NOT NULL,
    expiry DATE NOT NULL,
    underlying_price DECIMAL NOT NULL,
    atm_strike DECIMAL NOT NULL,

    -- Filtered OI totals (ATM +/- 7 strikes only)
    total_call_oi BIGINT NOT NULL,
    total_put_oi BIGINT NOT NULL,

    -- Changes from previous snapshot (NULL for first reading of the day)
    call_oi_change BIGINT,
    put_oi_change BIGINT,

    -- Core signal: put_oi_change - call_oi_change (positive = bullish)
    difference BIGINT,

    -- Filtered PCR: total_put_oi / total_call_oi
    net_pcr DECIMAL,

    -- Derived sentiment
    sentiment TEXT NOT NULL DEFAULT 'neutral',

    -- Reversal detection: TRUE when abs(difference) shrinks for 3+ consecutive readings
    reversal_detected BOOLEAN NOT NULL DEFAULT FALSE,

    -- How many consecutive readings the difference has been shrinking
    shrink_streak INT NOT NULL DEFAULT 0,

    -- Per-strike breakdown (JSON array of {strike, call_oi, put_oi, call_oi_change, put_oi_change})
    strike_detail JSONB
);

SELECT create_hypertable('trending_oi_snapshots', 'timestamp', if_not_exists => TRUE);

CREATE INDEX idx_trending_oi_ticker_ts
    ON trending_oi_snapshots (ticker, timestamp DESC);

CREATE INDEX idx_trending_oi_ticker_expiry
    ON trending_oi_snapshots (ticker, expiry, timestamp DESC);

-- Compress after 30 days (OI snapshots accumulate fast)
ALTER TABLE trending_oi_snapshots SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'ticker'
);
SELECT add_compression_policy('trending_oi_snapshots', INTERVAL '30 days');
