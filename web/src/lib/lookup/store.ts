// Live lookups in Supabase (public.lookups, server-only since migration 0004) and the hand-off to
// the Render worker. The site never runs a lookup itself: it records it, wakes the worker, and
// reads back what the worker wrote.
import "server-only";

import { createHash, randomBytes } from "node:crypto";

import { createClient } from "@supabase/supabase-js";

import { projectUrl } from "../supabase-url";

export type LookupStatus = "queued" | "running" | "done" | "failed" | "daily";
export type LookupRow = {
  id: string;
  query: string;
  domain: string | null;
  status: LookupStatus;
  mode: "live" | "daily";
  progress: { step: string; at: string }[];
  result: LookupResult | null;
  error: string | null;
  cost_usd: number | null;
  created_at: string;
  started_at: string | null;
  updated_at: string;
};
export type LookupSignal = { type: string; text: string; amount: string; date: string; url: string; points: number }; // = lookup.SignalOut
export type LookupResult = {
  query: string; name: string; domain: string | null; hq_state: string | null; firm_type: string | null;
  in_universe: boolean; verdict: "PURSUE NOW" | "WATCH" | "NOT A FIT" | "LOW CONFIDENCE"; reasons: string[]; score: number | null;
  display_score: number | null; tier: string | null; rank_today: number | null; out_of: number | null;
  signals: LookupSignal[]; hiring_roles: string[]; could_not_check: string[]; as_of: string; seconds: number;
  cost_usd: number; cached: boolean;
  checks?: Partial<Record<"sec" | "website" | "hiring" | "news", boolean>>; // live lookups only
  board_queued?: boolean; // the job board failed here; the next daily run reads it in full
};

const CACHE_DAYS = 7;

function db() {
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!key) throw new Error("SUPABASE_SERVICE_ROLE_KEY must be set (server only)");
  return createClient(projectUrl(process.env.NEXT_PUBLIC_SUPABASE_URL), key, {
    auth: { persistSession: false },
    global: { fetch: (input, init) => fetch(input, { ...init, cache: "no-store" }) },
  });
}

export function lookupHash(company: string, domain?: string | null): string {
  const n = company.toLowerCase().replace(/[^a-z0-9]+/g, " ").replace(/\b(inc|corp|co|llc|lp|ltd|the)\b/g, "").replace(/\s+/g, " ").trim();
  return createHash("sha256").update(`${n}|${(domain ?? "").toLowerCase()}`).digest("hex");
}

/** A finished lookup from the last 7 days, or one still in progress (so a repeat doesn't run twice). */
export async function findLookup(hash: string): Promise<LookupRow | null> {
  const since = new Date(Date.now() - CACHE_DAYS * 86_400_000).toISOString();
  const { data, error } = await db()
    .from("lookups")
    .select("*")
    .eq("query_hash", hash)
    .in("status", ["done", "queued", "running", "daily"])
    .gte("created_at", since)
    .order("created_at", { ascending: false })
    .limit(1);
  if (error) throw new Error(`lookups: ${error.message}`);
  return (data?.[0] as LookupRow) ?? null;
}

export async function createLookup(company: string, domain: string | null, hash: string, mode: "live" | "daily"): Promise<LookupRow> {
  const id = randomBytes(8).toString("base64url");
  const row = { id, query_hash: hash, query: company, domain, mode, status: mode === "daily" ? "daily" : "queued", progress: [] };
  const { data, error } = await db().from("lookups").insert(row).select("*").single();
  if (error) throw new Error(`lookups: ${error.message}`);
  return data as LookupRow;
}

export async function getLookup(id: string): Promise<LookupRow | null> {
  if (!/^[A-Za-z0-9_-]{6,40}$/.test(id)) return null;
  const { data, error } = await db().from("lookups").select("*").eq("id", id).limit(1);
  if (error) throw new Error(`lookups: ${error.message}`);
  return (data?.[0] as LookupRow) ?? null;
}

/** Finished public lookups from the last 7 days (for the agent's get_lookup). */
export async function recentLookups(): Promise<LookupRow[]> {
  const since = new Date(Date.now() - CACHE_DAYS * 86_400_000).toISOString();
  const { data, error } = await db().from("lookups").select("*").eq("status", "done").gte("created_at", since).order("created_at", { ascending: false }).limit(200);
  if (error) throw new Error(`lookups: ${error.message}`);
  return (data ?? []) as LookupRow[];
}

export async function failLookup(id: string, why: string): Promise<void> {
  await db().from("lookups").update({ status: "failed", error: why, updated_at: new Date().toISOString() }).eq("id", id);
}

/** Hand a lookup to the worker. A sleeping free instance takes ~30-60 s to wake; this call wakes
 *  it, and the status poll re-sends until the worker accepts (it runs each id once). */
export async function sendToWorker(row: Pick<LookupRow, "id" | "query" | "domain">, timeoutMs = 8_000): Promise<"accepted" | "busy" | "asleep"> {
  const url = process.env.LOOKUP_WORKER_URL;
  const token = process.env.WORKER_TOKEN;
  if (!url || !token) return "asleep";
  try {
    const r = await fetch(`${url.replace(/\/+$/, "")}/lookups`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ id: row.id, company: row.query, ...(row.domain ? { domain: row.domain } : {}) }),
      cache: "no-store",
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (r.status === 202) return "accepted";
    if (r.status === 429) return "busy";
    return "asleep";
  } catch {
    return "asleep";
  }
}
