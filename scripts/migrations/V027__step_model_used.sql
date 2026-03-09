-- Track which LLM model was used for each workflow step.
ALTER TABLE workflow_step_logs ADD COLUMN IF NOT EXISTS model_used TEXT;
