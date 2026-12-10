import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { getFirm, getFirms, type Signal } from "@/lib/data";
import { PROPERTY_LABEL, SIGNAL_LABEL, TIER_NOTE, TYPE_LABEL, day, money } from "@/lib/format";
import { ScoreBar, SectionTitle, SignalPill, SignalTags, SourceLink, TierBadge, isScored } from "@/components/ui";

export async function generateStaticParams() {
  const firms = await getFirms();
  return firms.map((f) => ({ id: f.id }));
}

export async function generateMetadata({ params }: PageProps<"/firm/[id]">): Promise<Metadata> {
  const { id } = await params;
  const { firm } = await getFirm(id);
  return firm ? { title: firm.name, description: firm.why_now || `${firm.name} on tripwire` } : { title: "Firm not found" };
}

// The whole page must be static: an id that wasn't prerendered is generated before anything is
// sent (no fallback shell), so an id that isn't a firm gets a real 404.
export const ensureStatic = "navigation";

// params are awaited before anything renders (no Suspense around them): an id that isn't a firm
// gets notFound() before the response starts, so it is a real 404, not a 200 "not found" page.
export default async function FirmPage({ params }: PageProps<"/firm/[id]">) {
  const { id } = await params;
  const { firm, signals } = await getFirm(id);
  if (!firm) notFound();

  // key roles first, then support roles, then interns; non-US roles last (shown, not scored)
  const order = (x: Signal) => (isScored(x) ? 0 : 3) + (x.subtype === "support" ? 1 : x.subtype === "intern" ? 2 : 0);
  const hiring = signals.filter((s) => s.signal_type === "hiring").sort((a, b) => order(a) - order(b) || (b.points ?? 0) - (a.points ?? 0));
  const keyRoles = hiring.filter((h) => isScored(h) && h.subtype !== "support" && h.subtype !== "intern").length;
  const parts = [
    { label: "Fit", value: firm.fit_points ?? 0, color: "bg-faint/50" },
    { label: "Hiring", value: firm.hiring_points ?? 0, color: "bg-hiring" },
    { label: "Deals and funds", value: firm.event_points ?? 0, color: "bg-deal" },
    { label: "New leaders", value: firm.leader_points ?? 0, color: "bg-leader" },
  ];
  const byMonth = new Map<string, Signal[]>();
  for (const s of signals) {
    const m = (s.signal_date ?? "undated").slice(0, 7);
    if (!byMonth.has(m)) byMonth.set(m, []);
    byMonth.get(m)!.push(s);
  }

  return (
    <article className="space-y-10">
      <header>
        <Link href="/dashboard" className="text-sm text-muted hover:text-accent">Dashboard</Link>
        <div className="mt-3 flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="flex items-center gap-3 text-2xl font-semibold tracking-tight sm:text-3xl">
              <TierBadge tier={firm.tier} className="h-6 min-w-6 text-sm" /> {firm.name}
            </h1>
            <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted">
              <span>Rank <span className="num text-text">#{firm.rank}</span></span>
              {firm.hq_state ? <span>HQ {firm.hq_state}</span> : null}
              {firm.company_type ? <span>{TYPE_LABEL[firm.company_type] ?? firm.company_type}</span> : null}
              {firm.property_types.length ? (
                <span title="Approximate: from the firm's name, filings and fund names">
                  {firm.property_types.map((p) => PROPERTY_LABEL[p] ?? p).join(", ")} <span className="text-faint">(approx)</span>
                </span>
              ) : null}
              {firm.domain ? (
                <a href={`https://${firm.domain}`} target="_blank" rel="noopener noreferrer" className="hover:text-accent">{firm.domain}</a>
              ) : null}
            </div>
            <div className="mt-2 flex flex-wrap gap-2 text-xs">
              {firm.is_discovered ? <span className="rounded bg-accent-soft px-1.5 py-0.5 text-accent">Discovered {day(firm.discovered_on)}</span> : null}
              {firm.is_lender ? <span className="rounded bg-surface-2 px-1.5 py-0.5 text-muted">Mostly a lender: scored at half weight</span> : null}
            </div>
          </div>
          <div className="text-right">
            <div className="num text-4xl font-semibold tracking-tight">{firm.display_score}</div>
            <div className="text-xs text-faint">{TIER_NOTE[firm.tier]}</div>
          </div>
        </div>
      </header>

      <section>
        <SectionTitle>Why now</SectionTitle>
        <p className="max-w-3xl text-base leading-relaxed">{firm.why_now || "No live signal in the look-back window. The firm fits the profile but nothing is happening yet."}</p>
      </section>

      <section>
        <SectionTitle hint="score = fit + timing x breadth x patterns">Score breakdown</SectionTitle>
        <ScoreBar fit={parts[0].value} hiring={parts[1].value} deal={parts[2].value} leader={parts[3].value} max={Math.max(100, firm.score)} height="h-3" />
        <dl className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
          {parts.map((p) => (
            <div key={p.label} className="flex items-center gap-2 rounded-md border border-border bg-surface px-3 py-2">
              <span className={`h-2.5 w-2.5 rounded-sm ${p.color}`} aria-hidden />
              <dt className="text-sm text-muted">{p.label}</dt>
              <dd className="num ml-auto text-sm">{p.value.toFixed(1)}</dd>
            </div>
          ))}
        </dl>
        <p className="num mt-2 text-xs text-faint">{firm.score_breakdown}</p>
        {firm.patterns ? <p className="mt-1 text-sm text-muted">Pattern: {firm.patterns}</p> : null}
      </section>

      {hiring.length ? (
        <section>
          <SectionTitle hint={`${hiring.length} open role${hiring.length === 1 ? "" : "s"}, ${keyRoles} key`}>Hiring</SectionTitle>
          <ul className="grid gap-2 sm:grid-cols-2">
            {hiring.map((h) => (
              <li key={h.id} className="rounded-md border border-border bg-surface px-3 py-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-sm font-medium">{h.headline}</span>
                  <SignalTags s={h} />
                </div>
                <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-faint">
                  {h.location ? <span>{h.location}</span> : null}
                  <span className="num">{day(h.signal_date)}</span>
                  <SourceLink url={h.source_url}>{isCareersPage(h.source_url) ? "careers page" : "job posting"}</SourceLink>
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section>
        <SectionTitle hint="every signal links to its source">Signal timeline</SectionTitle>
        {signals.length ? (
          <ol className="relative space-y-6 border-l border-border pl-5">
            {[...byMonth.entries()].map(([month, list]) => (
              <li key={month}>
                <span className="absolute -left-[5px] mt-1 h-2.5 w-2.5 rounded-full border-2 border-bg bg-accent-strong" aria-hidden />
                <h3 className="num text-xs font-medium text-faint">{month}</h3>
                <ul className="mt-2 space-y-2">
                  {list.map((s) => (
                    <li key={s.id} className="rounded-md border border-border bg-surface px-3 py-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <SignalPill type={s.signal_type} />
                        <span className="num text-xs text-faint">{day(s.signal_date)}</span>
                        {s.amount_usd ? <span className="num text-xs text-muted">{money(s.amount_usd)}</span> : null}
                        <SignalTags s={s} />
                        {s.points != null ? <span className="num ml-auto text-xs text-muted">+{s.points.toFixed(1)}</span> : null}
                      </div>
                      <p className="mt-1 text-sm">{s.headline}</p>
                      <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-faint">
                        {s.location ? <span>{s.location}</span> : null}
                        <SourceLink url={s.source_url} />
                      </div>
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ol>
        ) : (
          <p className="text-sm text-muted">No live signals.</p>
        )}
      </section>

      {signals.length ? (
        <section>
          <SectionTitle>Sources</SectionTitle>
          <ul className="space-y-1">
            {[...new Map(signals.map((s) => [s.source_url, s])).values()].map((s) => (
              <li key={s.source_url} className="flex gap-2 text-sm">
                <span className="w-24 shrink-0 text-xs text-faint">{SIGNAL_LABEL[s.signal_type]}</span>
                <a href={s.source_url} target="_blank" rel="noopener noreferrer" className="break-all text-muted hover:text-accent">{s.source_url}</a>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </article>
  );
}

// An imported job whose only link was LinkedIn points at the firm's careers page instead.
function isCareersPage(url: string) {
  try {
    const path = new URL(url).pathname.replace(/\/+$/, "");
    return path === "" || /\/(careers?|jobs)$/i.test(path);
  } catch {
    return false;
  }
}
