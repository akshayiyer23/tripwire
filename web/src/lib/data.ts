// Every read the public pages make. Server-only, cached for hours and tagged "site", so the
// daily publish can refresh everything at once (POST /api/revalidate). The browser never talks
// to Supabase for these pages; the publishable key here is read-only by RLS anyway.
import "server-only";

import { createClient } from "@supabase/supabase-js";
import { cacheLife, cacheTag } from "next/cache";

export * from "./data-types";
export { projectUrl } from "./supabase-url";
import { projectUrl } from "./supabase-url";
import type { Backtest, Change, EvalRow, Firm, Funnel, Run, Signal, SourceHealth, Stat, Weight } from "./data-types";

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

/** Everything the Ask agent's tools read, in one cached load (the same data the pages show). */
export async function getAgentDataset() {
  "use cache";
  cacheLife("hours");
  cacheTag("site");
  const [firms, signals, changes] = await Promise.all([getFirms(), getSignals(), rows<Change>("daily_changes", (q) => q.order("day", { ascending: false }).limit(500))]);
  return { firms, signals, changes, publishedAt: firms[0]?.published_at ?? "", publishId: firms[0]?.publish_id ?? "" };
}
