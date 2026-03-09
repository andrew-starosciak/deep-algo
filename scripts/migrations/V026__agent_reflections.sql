-- Per-role agent reflections: lessons learned from closed positions.
CREATE TABLE agent_reflections (
    id BIGSERIAL PRIMARY KEY,
    thesis_id BIGINT REFERENCES theses(id),
    agent_role TEXT NOT NULL,
    reflection TEXT NOT NULL,
    outcome_pnl DECIMAL,
    outcome_direction TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_agent_reflections_role_created
    ON agent_reflections(agent_role, created_at DESC);

CREATE INDEX idx_agent_reflections_thesis
    ON agent_reflections(thesis_id);
