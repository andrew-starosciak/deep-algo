-- Dual IB account management: paper + live accounts tracked separately.

ALTER TABLE options_positions
    ADD COLUMN IF NOT EXISTS account_type TEXT NOT NULL DEFAULT 'paper';

CREATE INDEX IF NOT EXISTS idx_positions_account
    ON options_positions(account_type, status);

ALTER TABLE equity_snapshots
    ADD COLUMN IF NOT EXISTS account_type TEXT NOT NULL DEFAULT 'paper';

-- Recreate PK to allow one snapshot per account per timestamp.
ALTER TABLE equity_snapshots DROP CONSTRAINT IF EXISTS equity_snapshots_pkey;
ALTER TABLE equity_snapshots ADD PRIMARY KEY (timestamp, account_type);

-- Auto-link flag for synthetic recommendations created by position sync.
ALTER TABLE trade_recommendations
    ADD COLUMN IF NOT EXISTS auto_linked BOOLEAN NOT NULL DEFAULT FALSE;
