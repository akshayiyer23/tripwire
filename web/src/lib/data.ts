// Every read the public pages make. Server-only, cached for hours and tagged "site", so the
// daily publish can refresh everything at once (POST /api/revalidate). The browser never talks
// to Supabase for these pages; the publishable key here is read-only by RLS anyway.
import "server-only";

import { createClient } from "@supabase/supabase-js";
import { cacheLife, cacheTag } from "next/cache";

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

/** The project URL only ("https://<ref>.supabase.co"): a pasted REST URL ("/rest/v1/") loses its
 *  path, and anything that isn't https fails here with a clear message instead of a vague 404. */
export function projectUrl(raw: string | undefined): string {
  const value = (raw ?? "").trim();
  let u: URL;
  try {
    u = new URL(value);
  } catch {
    throw new Error("NEXT_PUBLIC_SUPABASE_URL is not a URL. Use the project URL, like https://<ref>.supabase.co");
  }
  if (u.protocol !== "https:") throw new Error("NEXT_PUBLIC_SUPABASE_URL must start with https://");
  return u.origin;
}

function db() {
  const key = process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY;
  if (!key) throw new Error("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY must be set");
  return createClient(projectUrl(process.env.NEXT_PUBLIC_SUPABASE_URL), key, { auth: { persistSession: false } });
}

async function rows<T>(table: string, build?: (q: any) => any): Promise<T[]> { // eslint-disable-line @typescript-eslint/no-explicit-any
  let q = db().from(table).select("*");
  if (build) q = build(q);
  const { data, error } = await q;
  if (error) throw new Error(`${table}: ${error.message}`);
  return (data ?? []) as T[];
}

export async function getFirms(): Promise<Firm[]> {
  "use cache";
  cacheLife("hours");
  cacheTag("site");
  return rows<Firm>("firms", (q) => q.order("rank"));
}

export async function getFirm(id: string): Promise<{ firm: Firm | null; signals: Signal[] }> {
  "use cache";
  cacheLife("hours");
  cacheTag("site");
  const [firms, signals] = await Promise.all([
    rows<Firm>("firms", (q) => q.eq("id", id).limit(1)),
    rows<Signal>("signals", (q) => q.eq("firm_id", id).order("signal_date", { ascending: false })),
  ]);
  return { firm: firms[0] ?? null, signals };
}

export async function getSignals(): Promise<Signal[]> {
  "use cache";
  cacheLife("hours");
  cacheTag("site");
  return rows<Signal>("signals", (q) => q.order("signal_date", { ascending: false }));
}

export async function getChanges(): Promise<Change[]> {
  "use cache";
  cacheLife("hours");
  cacheTag("site");
  return rows<Change>("daily_changes", (q) => q.order("day", { ascending: false }).limit(200));
}

export async function getSiteFacts() {
  "use cache";
  cacheLife("hours");
  cacheTag("site");
  const [stats, funnel, backtest, evals, runs, health, weights] = await Promise.all([
    rows<Stat>("site_stats"),
    rows<Funnel>("discovery_funnel", (q) => q.order("run_on", { ascending: false }).limit(1)),
    rows<Backtest>("backtest", (q) => q.order("horizon_days")),
    rows<EvalRow>("eval_summary"),
    rows<Run>("runs", (q) => q.order("started_at", { ascending: false }).limit(30)),
    rows<SourceHealth>("source_health", (q) => q.order("source")),
    rows<Weight>("weights"),
  ]);
  return {
    stats: Object.fromEntries(stats.map((s) => [s.key, s])) as Record<string, Stat>,
    funnel: funnel[0] ?? null,
    backtest,
    evals,
    runs,
    health,
    weights,
  };
}
