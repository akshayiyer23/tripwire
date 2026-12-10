import type { Metadata } from "next";

import { Dashboard } from "@/components/dashboard";
import { getChanges, getFirms, getSignals, getSiteFacts } from "@/lib/data";

export const metadata: Metadata = { title: "Dashboard" };

export default async function DashboardPage() {
  const [firms, signals, changes, facts] = await Promise.all([getFirms(), getSignals(), getChanges(), getSiteFacts()]);
  const names = Object.fromEntries(firms.map((f) => [f.id, f.name]));
  // Only what the tables show travels to the browser.
  const slimFirms = firms.map((f) => ({
    id: f.id, name: f.name, hq_state: f.hq_state, company_type: f.company_type, property_types: f.property_types,
    display_score: f.display_score, score: f.score, tier: f.tier, rank: f.rank, why_now: f.why_now,
    fit_points: f.fit_points ?? 0, hiring_points: f.hiring_points ?? 0, event_points: f.event_points ?? 0,
    leader_points: f.leader_points ?? 0, is_discovered: f.is_discovered, discovered_on: f.discovered_on,
    is_lender: f.is_lender,
  }));
  const types = new Map<string, Set<string>>();
  for (const s of signals) {
    if (s.geography === "non-US" && s.points == null) continue; // shown on the firm page, never scored
    if (!types.has(s.firm_id)) types.set(s.firm_id, new Set());
    types.get(s.firm_id)!.add(s.signal_type);
  }
  const recent = signals.slice(0, 120).map((s) => ({ ...s, firm_name: names[s.firm_id] ?? "" }));
  return (
    <Dashboard
      firms={slimFirms.map((f) => ({ ...f, signal_types: [...(types.get(f.id) ?? [])] }))}
      recent={recent}
      changes={changes}
      weights={facts.weights}
      publishedAt={firms[0]?.published_at ?? null}
    />
  );
}
