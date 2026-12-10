import type { Metadata } from "next";

import { getSiteFacts } from "@/lib/data";
import { pct } from "@/lib/format";
import { Mermaid } from "@/components/mermaid";
import { SectionTitle } from "@/components/ui";

export const metadata: Metadata = {
  title: "How it works",
  description: "Sources, compliance, scoring, discovery, the backtest and its caveats, and what a run costs.",
};

const ARCH = `flowchart LR
  subgraph Sources["Public sources"]
    SEC["SEC 8-K and Form D"]
    ATS["Company job boards"]
    NEWS["Newsrooms and wires"]
    DISC["Discovery: firms not on the list"]
  end
  SEC --> BR[("Bronze: raw facts")]
  ATS --> BR
  NEWS --> BR
  DISC --> BR
  BR --> SI["Silver: cleaned, deduped"]
  SI --> GO["Gold: scores, why-now, tiers"]
  GO --> PUB["Publish (companies only)"]
  PUB --> DB[("Supabase")]
  DB --> WEB["This site"]
  DB --> ASK["Ask tripwire"]`;

const REASONS: Record<string, string> = {
  small: "offering under $10M",
  "single-asset vehicle": "one property, not a firm",
  "not real estate": "not real estate",
  "non-US": "based outside the US",
  "cre lender": "lender only",
  "lender-only": "lender only",
  "non cre": "not commercial real estate",
  "cre broker": "broker",
  "access platform": "feeds other managers' funds",
};

export default async function HowPage() {
  const { funnel, backtest, evals, runs } = await getSiteFacts();
  const full = runs.filter((r) => r.mode === "full" && r.claude_usd != null);
  const avgCost = full.length ? full.reduce((a, r) => a + (r.claude_usd ?? 0), 0) / full.length : null;
  const avgMin = full.length ? full.reduce((a, r) => a + (r.runtime_s ?? 0), 0) / full.length / 60 : null;
  const evAll = evals.find((e) => e.metric === "pairwise_all");
  const evHold = evals.find((e) => e.metric === "pairwise_holdout");
  const rejected = funnel
    ? Object.entries(funnel.rejected_by_reason).reduce<Record<string, number>>((acc, [k, n]) => {
        const label = REASONS[k] ?? k;
        acc[label] = (acc[label] ?? 0) + n;
        return acc;
      }, {})
    : {};

  return (
    <div className="max-w-4xl space-y-12">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">How it works</h1>
        <p className="mt-2 text-muted">Where the data comes from, how a firm is scored, how well that predicts, and what it costs.</p>
      </header>

      <section>
        <SectionTitle>Architecture</SectionTitle>
        <Mermaid code={ARCH} label="Sources flow into raw, cleaned and scored layers, are published to a database, and feed this site and the Ask agent." />
      </section>

      <section>
        <SectionTitle>Sources and compliance</SectionTitle>
        <ul className="space-y-2 text-sm leading-relaxed text-muted">
          <li><span className="text-text">SEC EDGAR:</span> 8-K items 2.01 (acquisitions) and 5.02 (new officers), and Form D fund raises. Under SEC&apos;s fair-access limit, with a real contact email in every request.</li>
          <li><span className="text-text">Job boards:</span> the firm&apos;s own careers system (Workday, Greenhouse, Lever, iCIMS, UKG and 10+ more). Public listings only. Never LinkedIn or Indeed.</li>
          <li><span className="text-text">News:</span> company newsrooms and real estate press-release feeds.</li>
          <li><span className="text-text">Rules:</span> robots.txt respected everywhere, one request a second per site, every page fetch capped at 15 seconds. Public data only.</li>
          <li><span className="text-text">Privacy:</span> this site shows companies and their signals. People&apos;s names, contact details and drafted outreach never leave the private side.</li>
        </ul>
      </section>

      <section>
        <SectionTitle>Scoring</SectionTitle>
        <div className="rounded-lg border border-border bg-surface p-4">
          <p className="num text-sm">score = fit_gate x (fit + timing x breadth x patterns)</p>
          <ul className="mt-3 space-y-1.5 text-sm text-muted">
            <li><span className="text-text">Fit:</span> the firm matches the profile (type and size). Firms below the bar score 0.</li>
            <li><span className="text-text">Timing:</span> hiring (weight 40), deals and funds (30), new leaders (20). Each signal fades by half over its half-life; only signals inside the look-back count.</li>
            <li><span className="text-text">Breadth:</span> +10% for each extra kind of signal.</li>
            <li><span className="text-text">Patterns:</span> signals picking up (+10%), new capital plus hiring (+15%), a new leader building a team (+15%).</li>
            <li><span className="text-text">US only:</span> tripwire ranks US buyers. A job or deal outside the US is shown on the firm&apos;s page, marked &quot;non-US, not scored&quot;, and adds nothing.</li>
            <li><span className="text-text">Discounts:</span> support roles (accounting, tax, general IT, admin) count half and interns a quarter; mostly-lender firms score at half; single-property raises and sales count half.</li>
            <li><span className="text-text">Tiers:</span> set from the real score distribution (A is the top tenth).</li>
          </ul>
        </div>
      </section>

      {funnel ? (
        <section>
          <SectionTitle hint={`latest clean run, ${funnel.run_on}`}>Discovery funnel</SectionTitle>
          <ol className="grid gap-2 sm:grid-cols-4">
            {[
              [funnel.candidates, "candidates", Object.entries(funnel.by_source).map(([k, v]) => `${v} ${k === "form_d" ? "Form D" : k === "edgar_8k" ? "8-K" : "wire"}`).join(", ")],
              [funnel.after_dedupe, "new firms after dedupe", `${funnel.known} already known, ${funnel.excluded} excluded`],
              [funnel.accepted + funnel.review, "pass the rules and checks", `${funnel.rejected} rejected`],
              [funnel.accepted, "accepted and scored", `${funnel.review} to a private review queue, ${funnel.deferred} deferred`],
            ].map(([n, label, note], i) => (
              <li key={i} className="rounded-lg border border-border bg-surface p-3">
                <div className="num text-xl font-semibold">{n as number}</div>
                <div className="text-sm">{label as string}</div>
                <div className="mt-1 text-xs text-faint">{note as string}</div>
              </li>
            ))}
          </ol>
          <p className="mt-3 text-xs text-faint">
            Rejected because: {Object.entries(rejected).sort((a, b) => b[1] - a[1]).map(([k, n]) => `${k} (${n})`).join(", ")}.
          </p>
        </section>
      ) : null}

      <section>
        <SectionTitle>Does it work? The backtest</SectionTitle>
        <p className="mb-3 text-sm text-muted">
          Point in time: rebuild the scores as they would have been on a past date, using only signals known then, and check
          which firms filed a new deal, fund or leadership change with the SEC in the next 90 days.
        </p>
        <div className="overflow-x-auto rounded-lg border border-border bg-surface">
          <table className="w-full text-sm">
            <thead className="bg-surface-2 text-left text-xs uppercase tracking-wide text-faint">
              <tr>
                <th className="px-3 py-2 font-medium">As of</th>
                <th className="px-3 py-2 font-medium">tripwire top 25</th>
                <th className="px-3 py-2 font-medium">Random 25</th>
                <th className="px-3 py-2 font-medium">Lift (95% interval)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {backtest.map((b) => (
                <tr key={b.horizon_days}>
                  <td className="px-3 py-2">{b.horizon_days} days ago <span className="num text-xs text-faint">({b.as_of})</span></td>
                  <td className="num px-3 py-2">{pct(b.model_rate)} <span className="text-xs text-faint">({pct(b.model_ci_lo)} to {pct(b.model_ci_hi)})</span></td>
                  <td className="num px-3 py-2">{pct(b.base_rate)}</td>
                  <td className="num px-3 py-2 font-medium">{b.lift.toFixed(2)}x <span className="text-xs font-normal text-faint">({b.lift_ci_lo.toFixed(2)}x to {b.lift_ci_hi.toFixed(2)}x)</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <ul className="mt-3 space-y-1 text-xs text-faint">
          <li>25 firms per test, so the intervals are wide.</li>
          <li>The outcome is an SEC filing only, so it means the same thing at every horizon. Hiring-only rankings can&apos;t be measured that far back (no job history).</li>
          <li>Firms found by discovery are left out: they&apos;re on the list because they filed recently, which would inflate the random baseline.</li>
        </ul>
      </section>

      {evAll ? (
        <section>
          <SectionTitle>Hand labels</SectionTitle>
          <p className="text-sm text-muted">
            A person graded {evAll.n} accounts (great, okay or poor). For every two firms graded differently, does the ranking
            put the better one first?
          </p>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            {[evAll, evHold].filter(Boolean).map((e) => (
              <div key={e!.metric} className="rounded-lg border border-border bg-surface p-4">
                <div className="text-xs text-faint">{e!.metric === "pairwise_all" ? `All ${e!.n} labels` : `${e!.n} held-out labels`}</div>
                <div className="mt-1 flex items-baseline gap-3">
                  <span className="num text-2xl font-semibold">{pct(e!.model)}</span>
                  <span className="text-sm text-muted">tripwire</span>
                  <span className="num text-lg text-muted">{pct(e!.baseline)}</span>
                  <span className="text-sm text-faint">hiring only</span>
                </div>
                <div className="num mt-1 text-xs text-faint">
                  intervals {pct(e!.model_ci_lo)} to {pct(e!.model_ci_hi)} vs {pct(e!.baseline_ci_lo)} to {pct(e!.baseline_ci_hi)}
                </div>
              </div>
            ))}
          </div>
          <p className="mt-3 text-xs leading-relaxed text-faint">
            Caveats: {evAll.caveats} Precision at 5 and 25 can&apos;t separate the two rankings yet, since nearly every labeled
            top-25 firm was accepted. The backtest above is the headline.
          </p>
        </section>
      ) : null}

      <section>
        <SectionTitle>What a run costs</SectionTitle>
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="rounded-lg border border-border bg-surface p-4">
            <div className="num text-xl font-semibold">{avgCost != null ? `$${avgCost.toFixed(3)}` : "n/a"}</div>
            <div className="text-sm text-muted">Claude per full run (average)</div>
            <div className="text-xs text-faint">capped at $0.10 in the daily cloud run</div>
          </div>
          <div className="rounded-lg border border-border bg-surface p-4">
            <div className="num text-xl font-semibold">{avgMin != null ? `${avgMin.toFixed(0)} min` : "n/a"}</div>
            <div className="text-sm text-muted">per full run (average)</div>
          </div>
          <div className="rounded-lg border border-border bg-surface p-4">
            <div className="num text-xl font-semibold">$0</div>
            <div className="text-sm text-muted">hosting and data</div>
            <div className="text-xs text-faint">free tiers; public sources only</div>
          </div>
        </div>
      </section>
    </div>
  );
}
