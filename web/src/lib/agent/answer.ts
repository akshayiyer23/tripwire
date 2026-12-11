// Turns the model's `answer` call into what the page shows. The model names ids; the server looks
// them up. A fact survives only if every id it cites came back from a tool in this conversation,
// and each source's link and date come from the data, never from the model's text.
import type { Dataset } from "./tools";

export type AnswerKind = "answer" | "no_data" | "refused";

export type Source = { id: string; url: string; date: string | null; label: string };
export type Fact = { text: string; sources: Source[] };
export type Card = { id: string; name: string; tier: string; score: number; rank: number; why_now: string };

export type Answer = {
  kind: AnswerKind;
  summary: string;
  facts: Fact[];
  cards: Card[];
  dropped: number; // facts removed for citing nothing the tools returned
  published_at: string;
  lookup?: string | null; // a firm the visitor can look up live (offered by start_lookup)
};

type Raw = { kind?: unknown; summary?: unknown; facts?: unknown; firm_ids?: unknown };

const host = (url: string) => {
  try {
    return new URL(url).host.replace(/^www\./, "");
  } catch {
    return "source";
  }
};

/** Plain words: no em dashes in anything we show. */
export function plain(text: string): string {
  return text.replace(/\s*\u2014\s*/g, ", ").replace(/\s+/g, " ").trim();
}

function source(d: Dataset, id: string): Source | null {
  const s = d.signals.find((x) => x.id === id);
  if (s) return { id, url: s.source_url, date: s.signal_date, label: host(s.source_url) };
  const f = d.firms.find((x) => x.id === id);
  if (f) return { id, url: `/firm/${f.id}`, date: d.publishedAt.slice(0, 10), label: "tripwire score" };
  if (id.startsWith("lookup:")) {
    const [, lid, n] = id.split(":");
    const l = d.lookups?.find((x) => x.id === lid);
    if (!l) return null;
    const sig = n !== undefined ? l.result.signals[Number(n)] : undefined;
    if (n !== undefined) return sig ? { id, url: sig.url, date: sig.date || l.result.as_of, label: host(sig.url) } : null;
    return { id, url: `/lookup?id=${l.id}`, date: l.result.as_of, label: "live lookup" };
  }
  if (id.startsWith("change:")) {
    const c = d.changes.find((x) => `change:${x.id}` === id);
    if (c) return { id, url: c.firm_id ? `/firm/${c.firm_id}` : "/dashboard#feed", date: c.day, label: "daily run" };
  }
  return null;
}

/** Numbers in the summary must appear in a kept fact (or the summary is an uncited claim). */
export function unbackedNumbers(summary: string, facts: { text: string }[]): string[] {
  const nums = summary.match(/\d[\d,.]*\d|\d/g) ?? [];
  const backed = facts.map((f) => f.text).join(" ");
  return nums.filter((n) => !backed.includes(n));
}

export function buildAnswer(d: Dataset, raw: Raw, seen: Set<string>): Answer {
  const kind: AnswerKind = raw.kind === "no_data" || raw.kind === "refused" ? raw.kind : "answer";
  const rawFacts = Array.isArray(raw.facts) ? raw.facts : [];
  let dropped = 0;
  const facts: Fact[] = [];
  for (const f of rawFacts.slice(0, 8)) {
    const text = typeof f?.text === "string" ? plain(f.text).slice(0, 400) : "";
    const ids: string[] = Array.isArray(f?.sources) ? f.sources.filter((x: unknown) => typeof x === "string") : [];
    const sources = ids.every((id) => seen.has(id)) ? ids.map((id) => source(d, id)) : [];
    if (!text || !sources.length || sources.some((s) => s === null)) {
      dropped++;
      continue;
    }
    // one link per source page
    const unique = [...new Map((sources as Source[]).map((s) => [s.url, s])).values()];
    facts.push({ text, sources: unique });
  }
  const cardIds = (Array.isArray(raw.firm_ids) ? raw.firm_ids : []).filter((id): id is string => typeof id === "string" && seen.has(id));
  const cards = [...new Set(cardIds)]
    .map((id) => d.firms.find((f) => f.id === id))
    .filter((f) => f !== undefined)
    .slice(0, 3)
    .map((f) => ({ id: f.id, name: f.name, tier: f.tier, score: f.display_score, rank: f.rank, why_now: f.why_now }));

  let summary = typeof raw.summary === "string" ? plain(raw.summary).slice(0, 400) : "";
  let finalKind = kind;
  if (kind === "answer" && !facts.length) {
    finalKind = "no_data";
    summary = "I couldn't find data in tripwire that answers this.";
  }
  if (unbackedNumbers(summary, facts).length) summary = summary.replace(/[^.]*\d[^.]*\.?\s*/g, "").trim() || "Here is what the data shows.";
  return { kind: finalKind, summary, facts: finalKind === "refused" ? [] : facts, cards: finalKind === "refused" ? [] : cards, dropped, published_at: d.publishedAt };
}
