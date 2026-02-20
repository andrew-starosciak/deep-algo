-- Backfill existing theses (all were saved only when approved)
UPDATE theses SET status = 'approved' WHERE status = 'scored' OR status IS NULL;

-- Add rejection_reason column for filtered/rejected theses
ALTER TABLE theses ADD COLUMN IF NOT EXISTS rejection_reason TEXT;
