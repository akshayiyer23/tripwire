// The agent's tools. Each one runs a fixed lookup over the published data (the same rows the site
// shows); the model only fills in parameters and never writes SQL. Every result carries ids
// (firm_id, signal_id, change_id) so the answer can cite them, and the server turns those ids into
// source links and dates, never the model.
import type Anthropic from "@anthropic-ai/sdk";

import type { Change, Firm, Signal } from "../data-types";

/** A finished public live lookup (from public.lookups), as the agent may cite it. */
export type CachedLookup = {
  id: string;
  query: string;
  created_at: string;
  result: {
    name: string; verdict: string; score: number | null; display_score: number | null; tier: string | null;
    rank_today: number | null; out_of: number | null; reasons: string[]; as_of: string; hq_state: string | null;
    firm_type: string | null; signals: { type: string; text: string; amount: string; date: string; url: string; points: number }[];
    could_not_check?: string[];
  };
};

export type Dataset = {
  firms: Firm[];
  signals: Signal[];
  changes: Change[];
  publishedAt: string;
  publishId: string;
  lookups?: CachedLookup[];
};

export const ROLE_CATEGORIES = [
  "investments",
  "asset_portfolio_management",
  "investor_relations",
  "data_ai",
  "finance_accounting",
  "it_software",
  "property_operations",
  "other",
] as const;

export const SIGNAL_TYPES = ["hiring", "acquisition_or_fund_close", "new_leader"] as const;

/** Kinds of acquisition_or_fund_close signal: capital_redeploy is a $100M+ sale or financing. */
export const DEAL_KINDS = ["acquisition", "fund_raise", "fund_close", "capital_redeploy"] as const;

export const PROPERTY_TYPES = [
  "multifamily", "industrial", "office", "retail", "net_lease", "self_storage", "healthcare",
  "hospitality", "data_centers", "student_housing", "manufactured_housing", "land",
] as const;

export const TOOLS: Anthropic.Tool[] = [
  {
    name: "search_firms",
    description: "Find tracked firms by name (partial names and tickers work). Returns firm_ids to use with the other tools.",
    input_schema: {
      type: "object",
      properties: { name: { type: "string", description: "Firm name or part of it, e.g. 'Prologis' or 'Starwood'" } },
      required: ["name"],
      additionalProperties: false,
    },
  },
  {
    name: "get_firm",
    description:
      "One firm in full: score, tier, rank, why-now, score breakdown, and its recent signals (hiring, deals and funds, new leaders) with dates. Signals marked scored=false are outside the US and add no points.",
    input_schema: {
      type: "object",
      properties: { firm_id: { type: "string" } },
      required: ["firm_id"],
      additionalProperties: false,
    },
  },
  {
    name: "filter_firms",
    description:
      "Firms matching filters, best score first. Signal filters (signal_types, deal_kinds, role_categories, days) keep firms with at least one matching US signal and return those signals. All filters are optional.",
    input_schema: {
      type: "object",
      properties: {
        signal_types: { type: "array", items: { type: "string", enum: [...SIGNAL_TYPES] } },
        deal_kinds: {
          type: "array",
          items: { type: "string", enum: [...DEAL_KINDS] },
          description: "Kinds of deal / fund signal. New funds or capital raised = fund_raise and fund_close.",
        },
        role_categories: {
          type: "array",
          items: { type: "string", enum: [...ROLE_CATEGORIES] },
          description: "Hiring teams. data_ai = data, analytics and AI roles; investments = acquisitions, underwriting, capital markets.",
        },
        states: { type: "array", items: { type: "string" }, description: "HQ state codes, e.g. ['TX']" },
        property_types: {
          type: "array",
          items: { type: "string", enum: [...PROPERTY_TYPES] },
          description: "Approximate tags; many firms have none.",
        },
        min_score: { type: "number", description: "0 to 100" },
        days: { type: "integer", description: "Only signals (or discoveries) from the last N days" },
        discovered_only: { type: "boolean", description: "Only firms found by discovery (not on the starting list)" },
        limit: { type: "integer", description: "Default 10, max 25" },
      },
      additionalProperties: false,
    },
  },
  {
    name: "list_changes",
    description: "What changed in the daily runs: new signals, firms moving up or down, new A-tier firms, discoveries.",
    input_schema: {
      type: "object",
      properties: { days: { type: "integer", description: "Look back this many days (default 1, max 30)" } },
      additionalProperties: false,
    },
  },
  {
    name: "compare_firms",
    description: "Two to four firms side by side: score, tier, rank, why-now and their strongest signals.",
    input_schema: {
      type: "object",
      properties: { firm_ids: { type: "array", items: { type: "string" }, minItems: 2, maxItems: 4 } },
      required: ["firm_ids"],
      additionalProperties: false,
    },
  },
  {
    name: "get_lookup",
    description: "A recent live lookup (last 7 days) of a firm that isn't tracked: verdict, score and signals. Try this before start_lookup.",
    input_schema: {
      type: "object",
      properties: { name: { type: "string" } },
      required: ["name"],
      additionalProperties: false,
    },
  },
  {
    name: "start_lookup",
    description:
      "Offer the visitor a live lookup of a firm that isn't tracked and has no recent lookup. It doesn't run anything itself: the page shows them a button (it takes about a minute). Then answer kind no_data and say the button is there.",
    input_schema: {
      type: "object",
      properties: { name: { type: "string" } },
      required: ["name"],
      additionalProperties: false,
    },
  },
  {
    name: "answer",
    description:
      "Give the final answer. Always finish by calling this exactly once. Every fact must list the ids (signal_id, firm_id or change_id) from tool results that support it. Facts are claims about firms, signals or changes only; what you searched for and didn't find goes in the summary, never in facts.",
    input_schema: {
      type: "object",
      properties: {
        kind: { type: "string", enum: ["answer", "no_data", "refused"] },
        summary: { type: "string", description: "One or two short plain sentences. No numbers that aren't in the facts." },
        facts: {
          type: "array",
          maxItems: 8,
          items: {
            type: "object",
            properties: {
              text: { type: "string" },
              sources: { type: "array", items: { type: "string" }, minItems: 1 },
            },
            required: ["text", "sources"],
            additionalProperties: false,
          },
        },
        firm_ids: { type: "array", items: { type: "string" }, maxItems: 3, description: "Firms to show as cards" },
      },
      required: ["kind", "summary", "facts", "firm_ids"],
      additionalProperties: false,
    },
  },
];

// -- inputs (the model's JSON is checked, never trusted) ----------------------------------------------

const str = (v: unknown, max = 120) => (typeof v === "string" ? v.trim().slice(0, max) : "");
const int = (v: unknown, lo: number, hi: number, dflt: number) => {
  const n = typeof v === "number" && Number.isFinite(v) ? Math.round(v) : dflt;
  return Math.min(hi, Math.max(lo, n));
};
const list = <T extends string>(v: unknown, allowed?: readonly T[]): T[] =>
  Array.isArray(v)
    ? (v.filter((x) => typeof x === "string").map((x) => x.trim()) as T[]).filter((x) => !allowed || allowed.includes(x))
    : [];

// -- shapes the model sees ---------------------------------------------------------------------------

const DAY = 86_400_000;
const daysAgo = (d: string | null, today: number) => (d ? Math.floor((today - Date.parse(d)) / DAY) : Infinity);

function firmBrief(f: Firm) {
  return {
    firm_id: f.id, name: f.name, rank: f.rank, tier: f.tier, score: f.display_score, hq_state: f.hq_state,
    discovered: f.is_discovered,
  };
}

function signalBrief(s: Signal) {
  return {
    signal_id: s.id,
    type: s.signal_type,
    date: s.signal_date,
    headline: s.headline,
    ...(s.amount_usd ? { amount_usd: s.amount_usd } : {}),
    ...(s.location ? { location: s.location } : {}),
    ...(s.signal_type === "hiring"
      ? { role: s.subtype === "support" ? "support role" : s.subtype === "intern" ? "intern" : "key role", team: s.role_category }
      : {}),
    scored: !(s.geography === "non-US" && s.points == null),
  };
}

const isScored = (s: Signal) => !(s.geography === "non-US" && s.points == null);

// -- the tools ---------------------------------------------------------------------------------------

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9 ]+/g, " ").replace(/\s+/g, " ").trim();
const STOP = new Set(["inc", "corp", "co", "the", "llc", "lp", "group", "trust", "reit", "properties", "realty"]);

export function searchFirms(d: Dataset, input: unknown) {
  const q = norm(str((input as { name?: unknown })?.name));
  if (!q) return { error: "name is required" };
  const words = q.split(" ").filter((w) => w && !STOP.has(w));
  const scored = d.firms
    .map((f) => {
      const n = norm(f.name);
      const hit = n === q ? 3 : n.includes(q) ? 2 : words.length && words.every((w) => n.split(" ").includes(w)) ? 1 : 0;
      return { f, hit };
    })
    .filter((x) => x.hit > 0)
    .sort((a, b) => b.hit - a.hit || a.f.rank - b.f.rank)
    .slice(0, 8);
  return { matches: scored.map((x) => firmBrief(x.f)), note: scored.length ? undefined : "No tracked firm matches that name." };
}

function notCounted(sigs: Signal[]): string | null {
  const out = sigs.filter((x) => !isScored(x));
  if (!out.length) return null;
  return `${out.length} signal${out.length > 1 ? "s" : ""} outside the US ${out.length > 1 ? "are" : "is"} not counted in the score (tripwire scores US activity only): ${out.map((x) => x.headline).join("; ")}`;
}

export function getFirm(d: Dataset, input: unknown) {
  const id = str((input as { firm_id?: unknown })?.firm_id);
  const f = d.firms.find((x) => x.id === id);
  if (!f) return { error: `No tracked firm with firm_id '${id}'. Use search_firms first.` };
  const sigs = d.signals
    .filter((s) => s.firm_id === f.id)
    .sort((a, b) => (b.signal_date ?? "").localeCompare(a.signal_date ?? ""))
    .slice(0, 20);
  return {
    firm: {
      ...firmBrief(f),
      company_type: f.company_type,
      property_types_approx: f.property_types,
      why_now: f.why_now,
      score_breakdown: f.score_breakdown,
      patterns: f.patterns,
      mostly_lender_half_weight: f.is_lender,
      discovered_on: f.discovered_on,
      // next to the score, in words, so an explanation of the score (or a drop) can't miss it
      not_counted_in_score: notCounted(sigs),
    },
    // Only US signals score. Non-US ones are listed apart so they're never mistaken for "no signal".
    signals: sigs.filter(isScored).map(signalBrief),
    not_scored_outside_us: sigs.filter((x) => !isScored(x)).map(signalBrief),
    note: "The score counts US signals only. Signals in not_scored_outside_us are real but add no points.",
  };
}

export function filterFirms(d: Dataset, input: unknown, today = Date.now()) {
  const i = (input ?? {}) as Record<string, unknown>;
  const types = list(i.signal_types, SIGNAL_TYPES);
  const roles = list(i.role_categories, ROLE_CATEGORIES);
  const deals = list(i.deal_kinds, DEAL_KINDS);
  const states = list(i.states).map((s) => s.toUpperCase());
  const ptypes = list(i.property_types, PROPERTY_TYPES);
  const minScore = typeof i.min_score === "number" ? i.min_score : 0;
  const days = typeof i.days === "number" ? int(i.days, 1, 365, 90) : null;
  const discovered = i.discovered_only === true;
  const limit = int(i.limit, 1, 25, 10);
  const signalFilter = types.length > 0 || roles.length > 0 || deals.length > 0 || (days !== null && !discovered);

  const rows = [];
  for (const f of [...d.firms].sort((a, b) => a.rank - b.rank)) {
    if (f.display_score < minScore) continue;
    if (states.length && !states.includes((f.hq_state ?? "").toUpperCase())) continue;
    if (ptypes.length && !ptypes.some((p) => f.property_types.includes(p))) continue;
    if (discovered && (!f.is_discovered || (days !== null && daysAgo(f.discovered_on, today) > days))) continue;
    let matching: Signal[] = [];
    if (signalFilter) {
      matching = d.signals.filter(
        (s) =>
          s.firm_id === f.id &&
          isScored(s) &&
          (!types.length || types.includes(s.signal_type)) &&
          (!deals.length || (s.signal_type === "acquisition_or_fund_close" && deals.includes((s.subtype ?? "") as (typeof DEAL_KINDS)[number]))) &&
          (!roles.length || (s.signal_type === "hiring" && roles.includes((s.role_category ?? "other") as (typeof ROLE_CATEGORIES)[number]))) &&
          (days === null || daysAgo(s.signal_date, today) <= days),
      );
      if (!matching.length) continue;
    }
    rows.push({ ...firmBrief(f), ...(f.is_discovered ? { discovered_on: f.discovered_on } : {}), matching_signals: matching.slice(0, 3).map(signalBrief) });
  }
  return { total: rows.length, firms: rows.slice(0, limit), note: rows.length ? undefined : "No firm matches all of these filters." };
}

export function listChanges(d: Dataset, input: unknown, today = Date.now()) {
  const days = int((input as { days?: unknown })?.days, 1, 30, 1);
  const latest = d.changes.reduce((m, c) => (c.day > m ? c.day : m), "");
  // "since yesterday" means the latest daily run, even when it ran a few days ago
  const cutoff = Math.min(today, latest ? Date.parse(latest) : today) - (days - 1) * DAY;
  const rows = d.changes.filter((c) => Date.parse(c.day) >= cutoff).slice(0, 40);
  return {
    latest_run_day: latest || null,
    changes: rows.map((c) => ({ change_id: `change:${c.id}`, day: c.day, firm_id: c.firm_id, firm_name: c.firm_name, change_type: c.change_type, detail: c.detail })),
  };
}

export function compareFirms(d: Dataset, input: unknown) {
  const ids = list((input as { firm_ids?: unknown })?.firm_ids).slice(0, 4);
  const firms = ids.map((id) => d.firms.find((f) => f.id === id));
  const missing = ids.filter((_, k) => !firms[k]);
  if (missing.length) return { error: `Unknown firm_id(s): ${missing.join(", ")}. Use search_firms first.` };
  return {
    firms: (firms as Firm[]).map((f) => ({
      ...firmBrief(f),
      why_now: f.why_now,
      score_breakdown: f.score_breakdown,
      top_signals: d.signals
        .filter((s) => s.firm_id === f.id && isScored(s))
        .sort((a, b) => (b.points ?? 0) - (a.points ?? 0))
        .slice(0, 3)
        .map(signalBrief),
    })),
  };
}

export function getLookup(d: Dataset, input: unknown) {
  const q = norm(str((input as { name?: unknown })?.name));
  if (!q) return { error: "name is required" };
  const words = q.split(" ").filter((w) => w && !STOP.has(w));
  const hit = (d.lookups ?? []).find((l) => {
    const n = norm(`${l.query} ${l.result.name}`);
    return n.includes(q) || (words.length > 0 && words.every((w) => n.split(" ").includes(w)));
  });
  if (!hit) return { found: false, note: "No live lookup of this firm in the last 7 days." };
  const r = hit.result;
  return {
    found: true,
    lookup_id: `lookup:${hit.id}`,
    name: r.name, verdict: r.verdict, score: r.display_score, tier: r.tier, rank_today: r.rank_today, out_of: r.out_of,
    hq_state: r.hq_state, firm_type: r.firm_type, as_of: r.as_of, reasons: r.reasons,
    note: "A live lookup, scored the same way as tracked firms but not on the tracked list.",
    could_not_check: (r.could_not_check ?? []).slice(0, 5), // say what's missing (e.g. hiring) when it matters
    signals: r.signals.slice(0, 8).map((x, i) => ({ signal_id: `lookup:${hit.id}:${i}`, type: x.type, date: x.date, headline: x.text, amount: x.amount || undefined })),
  };
}

function offerLookup(input: unknown) {
  const name = str((input as { name?: unknown })?.name, 80);
  if (!name) return { error: "name is required" };
  return { offered: true, name, message: `The page now shows the visitor a button to look up ${name} live (about a minute). Answer kind no_data and say so.` };
}

export type ToolRun = { result: unknown; ids: string[] };

/** Run one tool. Returns its result and every id in it (the ids an answer may cite). */
export function runTool(d: Dataset, name: string, input: unknown, today = Date.now()): ToolRun {
  let result: unknown;
  switch (name) {
    case "search_firms": result = searchFirms(d, input); break;
    case "get_firm": result = getFirm(d, input); break;
    case "filter_firms": result = filterFirms(d, input, today); break;
    case "list_changes": result = listChanges(d, input, today); break;
    case "compare_firms": result = compareFirms(d, input); break;
    case "get_lookup": result = getLookup(d, input); break;
    case "start_lookup": result = offerLookup(input); break;
    default: result = { error: `Unknown tool ${name}` };
  }
  return { result, ids: collectIds(result) };
}

function collectIds(v: unknown, out: string[] = []): string[] {
  if (Array.isArray(v)) v.forEach((x) => collectIds(x, out));
  else if (v && typeof v === "object") {
    for (const [k, x] of Object.entries(v)) {
      if ((k === "firm_id" || k === "signal_id" || k === "change_id" || k === "lookup_id") && typeof x === "string") out.push(x);
      else collectIds(x, out);
    }
  }
  return out;
}
