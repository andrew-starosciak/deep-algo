export interface Position {
  id: number;
  recommendation_id: number | null;
  ticker: string;
  right: "call" | "put";
  strike: string;
  expiry: string;
  quantity: number;
  avg_fill_price: string;
  current_price: string;
  cost_basis: string;
  unrealized_pnl: string;
  realized_pnl: string;
  status: string;
  ib_con_id: number | null;
  account_type?: string;
  opened_at: string;
  closed_at: string | null;
  close_reason: string | null;
  original_quantity?: number;
  add_events?: AddEvent[];
}

export interface PortfolioOverview {
  account_equity: string;
  open_positions: number;
  closed_trades: number;
  total_unrealized_pnl: string;
  total_realized_pnl: string;
  total_options_exposure: string;
  total_cost_basis: string;
  calls_count: number;
  puts_count: number;
  positions: Position[];
}

export interface EquitySnapshot {
  timestamp: string;
  net_liquidation: string;
  total_unrealized_pnl: string;
  total_realized_pnl: string;
  open_positions_count: number;
  total_options_exposure: string;
  account_type?: string;
}

export interface PortfolioHistory {
  days: number;
  snapshots: EquitySnapshot[];
}

export interface ResearchTechnicals {
  price: number;
  ma_20: number;
  ma_50: number;
  rsi_14: number;
  adx: number;
  atr: number;
  trend_duration_days: number;
  weekly_trend: "bullish" | "bearish" | "neutral";
  trend: "bullish" | "bearish" | "neutral";
  support: number;
  resistance: number;
  volume_ratio: number;
  return_5d_pct: number;
  return_20d_pct: number;
}

export interface ResearchSummaryData {
  technicals?: ResearchTechnicals;
  options_flow?: {
    put_call_ratio: number;
    iv_skew: number;
    volume_oi_ratio: number;
  };
  iv_rank?: number;
  key_observations?: string[];
}

export interface Thesis {
  id: number;
  run_id: number;
  ticker: string;
  direction: string;
  thesis_text: string;
  catalyst: unknown;
  scores: Record<string, number | Record<string, number>> | string;
  supporting_evidence: unknown;
  risks: unknown;
  overall_score: number;
  analyst_reasoning: string | null;
  critic_reasoning: string | null;
  status: "approved" | "filtered" | "rejected";
  rejection_reason: string | null;
  created_at: string;
  research_summary?: ResearchSummaryData | null;
}

export interface Recommendation {
  id: number;
  thesis_id: number;
  run_id: number;
  ticker: string;
  right: string;
  strike: number;
  expiry: string;
  entry_price_low: number;
  entry_price_high: number;
  position_size_pct: number;
  position_size_usd: number;
  exit_targets: string[] | string;
  stop_loss: string;
  max_hold_days: number;
  status: string;
  created_at: string;
  approved_at: string | null;
}

export interface WatchlistItem {
  ticker: string;
  sector: string;
  notes: string | null;
  added_at: string;
}

export interface WorkflowRun {
  id: number;
  workflow_id: string;
  trigger: string;
  status: string;
  started_at: string;
  completed_at: string | null;
}

export interface SystemStatus {
  db_connected: boolean;
  recent_workflows: WorkflowRun[];
}

export interface WorkflowStep {
  step_id: string;
  agent: string;
  passed_gate: boolean;
  duration_ms: number;
  attempt: number;
  failure_reason: string | null;
  model_used: string | null;
}

export interface WorkflowRunWithSteps extends WorkflowRun {
  duration_ms: number | null;
  steps: WorkflowStep[];
  fail_category: "filtered" | "rejected" | "error" | null;
}

export interface WorkflowStats {
  total_runs: number;
  completed: number;
  failed: number;
  avg_duration_ms: number;
  runs_today: number;
}

export interface WorkflowsResponse {
  runs: WorkflowRunWithSteps[];
  stats: WorkflowStats;
  last_equity_tick: string | null;
}

export interface PositionReview {
  id: number;
  position_id: number;
  run_id: number;
  review_type: string;
  thesis_still_valid: boolean;
  recommended_action: string;
  reasoning: string;
  executed_status: string | null;
  executed_at: string | null;
  created_at: string;
  review_research: Record<string, unknown> | null;
}

export interface TickerReview extends PositionReview {
  ticker: string;
  right: "call" | "put";
  strike: string;
  expiry: string;
  unrealized_pnl: string;
  quantity: number;
  position_status: string;
}

export interface PositionResearch {
  position: Position;
  recommendation: Recommendation | null;
  thesis: Thesis | null;
  research_summary: Record<string, unknown> | null;
  reviews: PositionReview[];
}

export interface AddEvent {
  id: number;
  position_id: number;
  created_at: string;
  reasoning: string;
  executed_at: string | null;
}

export interface TrendingOISnapshot {
  timestamp: string;
  total_call_oi: number;
  total_put_oi: number;
  call_oi_change: number | null;
  put_oi_change: number | null;
  difference: number | null;
  net_pcr: number;
  sentiment: "bullish" | "bearish" | "neutral";
  reversal_detected: boolean;
}

export interface TrendingOIResponse {
  ticker: string;
  snapshots: TrendingOISnapshot[];
  latest: TrendingOISnapshot | null;
}

export interface ResearchMemoryStats {
  total_research: number;
  total_theses: number;
  theses_with_outcome: number;
  winning_theses: number;
  losing_theses: number;
  total_outcome_pnl: string;
  tickers_analyzed: number;
  total_recommendations: number;
  approved_recommendations: number;
  filled_recommendations: number;
  total_reflections: number;
}

export interface AgentReflection {
  id: number;
  thesis_id: number;
  agent_role: string;
  reflection: string;
  outcome_pnl: string | null;
  outcome_direction: string | null;
  ticker: string | null;
  created_at: string;
}
