-- Track execution of position review actions
ALTER TABLE position_reviews ADD COLUMN IF NOT EXISTS executed_at TIMESTAMPTZ;
ALTER TABLE position_reviews ADD COLUMN IF NOT EXISTS executed_status TEXT;
