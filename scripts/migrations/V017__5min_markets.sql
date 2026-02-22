-- V017: Add support for 5-minute crypto markets alongside existing 15-minute markets.
-- Adds window_duration_secs to window_settlements and market_type to clob_price_snapshots.

-- 1. Window settlements: add duration column
ALTER TABLE window_settlements
    ADD COLUMN window_duration_secs INTEGER NOT NULL DEFAULT 900;

-- Drop old unique constraint (window_start, coin) and recreate with duration
ALTER TABLE window_settlements
    DROP CONSTRAINT IF EXISTS window_settlements_pkey;
ALTER TABLE window_settlements
    DROP CONSTRAINT IF EXISTS window_settlements_window_start_coin_key;

-- Recreate unique constraint including duration
ALTER TABLE window_settlements
    ADD CONSTRAINT window_settlements_window_start_coin_duration_key
    UNIQUE (window_start, coin, window_duration_secs);

-- Index for querying by duration
CREATE INDEX IF NOT EXISTS idx_window_settlements_duration
    ON window_settlements (window_duration_secs);

-- 2. CLOB price snapshots: add market_type column
ALTER TABLE clob_price_snapshots
    ADD COLUMN market_type TEXT NOT NULL DEFAULT '15m';

-- Drop old unique constraint (timestamp, coin) and recreate with market_type
ALTER TABLE clob_price_snapshots
    DROP CONSTRAINT IF EXISTS clob_price_snapshots_pkey;
ALTER TABLE clob_price_snapshots
    DROP CONSTRAINT IF EXISTS clob_price_snapshots_timestamp_coin_key;

-- Recreate unique constraint including market_type
ALTER TABLE clob_price_snapshots
    ADD CONSTRAINT clob_price_snapshots_timestamp_coin_market_type_key
    UNIQUE (timestamp, coin, market_type);

-- Index for querying by market_type
CREATE INDEX IF NOT EXISTS idx_clob_price_snapshots_market_type
    ON clob_price_snapshots (market_type);
