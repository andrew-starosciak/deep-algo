-- TimescaleDB hypertables don't support standard UNIQUE constraints
-- across chunks. Use a unique INDEX instead.
CREATE UNIQUE INDEX IF NOT EXISTS idx_directional_trades_trade_id_unique
    ON directional_trades (trade_id);
