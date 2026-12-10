// Row shapes of the public tables. No imports, so any code (agent, tests, eval) can use them.

export type Tier = "A" | "B" | "C";

export type Firm = {
  id: string;
  name: string;
  domain: string | null;
  hq_state: string | null;
  company_type: string | null;
  property_types: string[];
  score: number;
  display_score: number;
  tier: Tier;
  rank: number;
  why_now: string;
  patterns: string;
  score_breakdown: string;
  hiring_points: number | null;
  event_points: number | null;
  leader_points: number | null;
  fit_points: number | null;
  hiring_volume: number | null;
  is_discovered: boolean;
  discovered_on: string | null;
  is_lender: boolean;
  published_at: string;
  publish_id: string;
};

export type SignalType = "hiring" | "acquisition_or_fund_close" | "new_leader";

export type Signal = {
  id: string;
  firm_id: string;
  signal_type: SignalType;
  subtype: string | null;
  headline: string;
  amount_usd: number | null;
  signal_date: string | null;
  source_url: string;
  source: string | null;
  points: number | null;
  geography: string | null;
  location: string | null;
  role_category: string | null; // hiring only: investments, data_ai, ...
};

export type Change = { id: number; day: string; firm_id: string | null; firm_name: string | null; change_type: string; detail: string | null };
export type Funnel = {
  run_id: string; run_on: string; candidates: number; by_source: Record<string, number>; known: number;
  excluded: number; after_dedupe: number; accepted: number; review: number; rejected: number; deferred: number;
  rejected_by_reason: Record<string, number>;
};
export type Backtest = {
  horizon_days: number; as_of: string; top_n: number; model_rate: number; model_ci_lo: number; model_ci_hi: number;
  base_rate: number; lift: number; lift_ci_lo: number; lift_ci_hi: number; eligible: number;
};
export type EvalRow = {
  metric: string; model: number; model_ci_lo: number; model_ci_hi: number; baseline: number;
  baseline_ci_lo: number; baseline_ci_hi: number; n: number; caveats: string;
};
export type Run = { run_id: string; mode: string; started_at: string; finished_at: string | null; status: string; runtime_s: number | null; claude_usd: number | null; http_calls: number | null; n_companies: number | null };
export type SourceHealth = { source: string; kind: string; read: number; total: number; rate: number | null; last_refreshed: string | null };
export type Weight = { signal_type: string; weight: number; half_life_days: number | null; lookback_days: number | null; note: string | null };
export type Stat = { key: string; value: number; caption: string };
