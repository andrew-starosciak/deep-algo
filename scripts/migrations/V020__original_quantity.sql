-- Track original position size so profit target 1 (sell half) only fires once.
-- After PT1 reduces quantity, subsequent ticks see quantity < original_quantity
-- and skip PT1, waiting for PT2 (+100%) instead.
ALTER TABLE options_positions ADD COLUMN IF NOT EXISTS original_quantity INTEGER;
UPDATE options_positions SET original_quantity = quantity WHERE original_quantity IS NULL;
