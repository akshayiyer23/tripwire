import type { Metadata } from "next";

import { getSiteFacts } from "@/lib/data";
import { day, pct } from "@/lib/format";
import { SectionTitle, StatTile } from "@/components/ui";

export const metadata: Metadata = { title: "Health", description: "Source success rates, coverage, last run and cost per run." };

const KIND_LABEL: Record<string, string> = { jobs: "Job boards", events: "Filings and news", import: "Weekly imports", tenk: "Annual report (10-K) checks" };
const SOURCE_LABEL: Record<string, string> = {
  edgar_8k: "SEC 8-K", form_d: "SEC Form D", newsroom: "Company newsrooms", prnewswire: "PR Newswire",
  clay: "Clay (web research)", clay_predictleads: "PredictLeads (via Clay)",
  externally_managed: "Run by an outside manager (no staff or job board of its own)",
  lender: "Mostly a lender (scored at half weight)",
};

export default async function HealthPage() {
  const { stats, health, runs } = await getSiteFacts();
  const last = runs.find((r) => r.mode === "full") ?? runs[0];
  const groups = ["jobs", "events", "import", "tenk"].map((k) => ({ kind: k, rows: health.filter((h) => h.kind === k) }));

  return (
    <div className="space-y-10">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Health</h1>
        <p className="mt-2 text-muted">Is every source still working, and when was each last refreshed?</p>
      </header>

      <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatTile value={pct((stats.hiring_coverage_top80?.value ?? 0) / 100, 1)} label="hiring coverage, top 80 firms" note="job list read for the firms that fit best" />
        <StatTile value={pct((stats.hiring_coverage_all?.value ?? 0) / 100, 0)} label="hiring coverage, all firms" />
        <StatTile value={last ? day(last.finished_at ?? last.started_at) : "n/a"} label="last full run" note={last ? `status: ${last.status}` : undefined} />
        <StatTile value={last?.claude_usd != null ? `$${last.claude_usd.toFixed(3)}` : "n/a"} label="Claude cost, last run" note={last?.runtime_s ? `${Math.round(last.runtime_s / 60)} min` : undefined} />
      </section>

      {groups.map((g) =>
        g.rows.length ? (
          <section key={g.kind}>
            <SectionTitle hint={g.kind === "tenk" ? "not job boards: these firms are skipped or scored at half" : undefined}>{KIND_LABEL[g.kind]}</SectionTitle>
            <div className="overflow-x-auto rounded-lg border border-border bg-surface">
              <table className="w-full text-sm">
                <thead className="bg-surface-2 text-left text-xs uppercase tracking-wide text-faint">
                  <tr>
                    <th className="px-3 py-2 font-medium">Source</th>
                    <th className="px-3 py-2 font-medium">{g.kind === "jobs" ? "Firms read" : g.kind === "import" ? "Firms covered" : g.kind === "tenk" ? "Firms found" : "Items"}</th>
                    {g.kind === "jobs" ? <th className="px-3 py-2 font-medium">Success</th> : null}
                    <th className="px-3 py-2 font-medium">Last refreshed</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {g.rows.map((h) => {
                    const name = h.source.split(":")[1] ?? h.source;
                    const rate = h.rate ?? null;
                    return (
                      <tr key={h.source}>
                        <td className="px-3 py-2">{SOURCE_LABEL[name] ?? name}</td>
                        <td className="num px-3 py-2">{g.kind === "jobs" ? `${h.read} / ${h.total}` : h.read}</td>
                        {g.kind === "jobs" ? (
                          <td className="px-3 py-2">
                            <span className={`num ${rate == null ? "text-faint" : rate >= 0.8 ? "text-ok" : "text-bad"}`}>{pct(rate)}</span>
                          </td>
                        ) : null}
                        <td className="num px-3 py-2 text-muted">{day(h.last_refreshed)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        ) : null,
      )}

      <section>
        <SectionTitle hint="newest first">Recent runs</SectionTitle>
        <div className="overflow-x-auto rounded-lg border border-border bg-surface">
          <table className="w-full text-sm">
            <thead className="bg-surface-2 text-left text-xs uppercase tracking-wide text-faint">
              <tr>
                <th className="px-3 py-2 font-medium">Started</th>
                <th className="px-3 py-2 font-medium">Kind</th>
                <th className="px-3 py-2 font-medium">Status</th>
                <th className="px-3 py-2 font-medium">Minutes</th>
                <th className="px-3 py-2 font-medium">Claude $</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {runs.slice(0, 15).map((r) => (
                <tr key={r.run_id}>
                  <td className="num px-3 py-2 text-muted">{day(r.started_at)}</td>
                  <td className="px-3 py-2">{r.mode}</td>
                  <td className={`px-3 py-2 ${r.status === "success" ? "text-ok" : "text-bad"}`}>{r.status}</td>
                  <td className="num px-3 py-2">{r.runtime_s != null ? (r.runtime_s / 60).toFixed(1) : ""}</td>
                  <td className="num px-3 py-2">{r.claude_usd != null ? r.claude_usd.toFixed(3) : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
