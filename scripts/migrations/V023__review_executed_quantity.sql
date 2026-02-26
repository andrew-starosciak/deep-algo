-- Track how many contracts were actually sold during reduce/close execution.
ALTER TABLE position_reviews ADD COLUMN IF NOT EXISTS executed_quantity INTEGER;
