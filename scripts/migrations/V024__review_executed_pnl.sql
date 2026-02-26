-- Track realized P&L from reduce/close execution on the review itself.
ALTER TABLE position_reviews ADD COLUMN IF NOT EXISTS executed_pnl NUMERIC;
