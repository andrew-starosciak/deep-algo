-- Recalculate PnL for all settled directional trades using the correct 10% fee.
--
-- Bug: fee_rate was hardcoded as 0.02 (2%) instead of 0.10 (10%).
--   Win PnL formula: (1 - entry_price) * shares * (1 - fee_rate)
--   Loss PnL formula: -cost
--
-- Run with: psql $DATABASE_URL -f scripts/resettle_directional_trades.sql

BEGIN;

-- Show before state
SELECT trade_id, coin, direction, won, entry_price, shares, cost, pnl AS old_pnl,
       CASE WHEN won THEN (1.0 - entry_price) * shares * 0.90 ELSE -cost END AS new_pnl
FROM directional_trades
WHERE settled = TRUE
ORDER BY signal_timestamp;

-- Recalculate PnL for winning trades with correct 10% fee
UPDATE directional_trades
SET pnl = (1.0 - entry_price) * shares * 0.90
WHERE settled = TRUE AND won = TRUE;

-- Recalculate PnL for losing trades (should be -cost, but fix in case of drift)
UPDATE directional_trades
SET pnl = -cost
WHERE settled = TRUE AND won = FALSE;

-- Show after state
SELECT trade_id, coin, direction, won, entry_price, shares, cost, pnl AS corrected_pnl
FROM directional_trades
WHERE settled = TRUE
ORDER BY signal_timestamp;

COMMIT;
