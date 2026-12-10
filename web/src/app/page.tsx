import Image from "next/image";
import Link from "next/link";

import { getFirms, getSiteFacts } from "@/lib/data";
import { TYPE_LABEL } from "@/lib/format";
import { ScoreBar, SectionTitle, StatTile, TierBadge } from "@/components/ui";

import firmDark from "../../public/screens/firm-dark.png";
import firmLight from "../../public/screens/firm-light.png";

// The firm in the screenshots (retake them with ?theme=light|dark when the page changes).
const SCREENSHOT_FIRM = "prologis-ecd761";

const EXAMPLES = [
  "What's happening at Prologis?",
  "Which firms are hiring AI or data teams?",
  "New funds raised in the last 30 days",
  "Texas multifamily firms with a new CIO",
  "New firms discovered this week",
  "Is Bridge Investment Group worth pursuing?",
];

export default async function Home() {
  const [firms, facts] = await Promise.all([getFirms(), getSiteFacts()]);
  const s = facts.stats;
  const lift = facts.backtest.find((b) => b.horizon_days === 90);
  const top = firms.slice(0, 5);

  return (
    <div className="space-y-14">
      <section className="pt-4">
        <p className="mb-3 text-xs font-medium uppercase tracking-widest text-accent">Account signals for commercial real estate</p>
        <h1 className="max-w-3xl text-3xl font-semibold leading-tight tracking-tight sm:text-5xl">
          See which CRE firms are about to buy, before they announce it.
        </h1>
        <p className="mt-4 max-w-2xl text-base leading-relaxed text-muted">
          tripwire reads SEC filings, company job boards and press releases every weekday, scores{" "}
          <span className="num text-text">{Math.round(s.firms_tracked?.value ?? firms.length)}</span> US real estate investors on
          hiring, deals, new funds and new leaders, and links every claim to its source.
        </p>

        <form action="/ask" className="mt-8 max-w-2xl">
          <label htmlFor="q" className="sr-only">Ask tripwire</label>
          <div className="flex gap-2 rounded-xl border border-border-strong bg-surface p-1.5 shadow-sm focus-within:border-accent-strong">
            <input
              id="q"
              name="q"
              placeholder="Ask about a firm, a signal, or a market"
              className="min-w-0 flex-1 bg-transparent px-3 py-2 text-base outline-none placeholder:text-faint"
              autoComplete="off"
            />
            <button
              type="submit"
              className="cursor-pointer rounded-lg bg-accent-strong px-4 py-2 text-sm font-medium text-white transition-opacity duration-150 hover:opacity-90"
            >
              Ask tripwire
            </button>
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            {EXAMPLES.map((q) => (
              <Link
                key={q}
                href={`/ask?q=${encodeURIComponent(q)}`}
                className="rounded-full border border-border bg-surface px-3 py-1.5 text-xs text-muted transition-colors duration-150 hover:border-accent hover:text-text"
              >
                {q}
              </Link>
            ))}
          </div>
        </form>
      </section>

      <section aria-label="Live numbers" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatTile value={String(Math.round(s.firms_tracked?.value ?? 0))} label="firms tracked" note="US real estate investors" />
        <StatTile value={String(Math.round(s.signals_7d?.value ?? 0))} label="signals in the last 7 days" note="each with a source link" />
        <StatTile value={String(Math.round(s.discovered_7d?.value ?? 0))} label="new firms discovered this week" note={`${Math.round(s.discovered_total?.value ?? 0)} found by discovery so far`} />
        <StatTile
          value={lift ? `${lift.lift.toFixed(1)}x` : "n/a"}
          label="backtest lift, top 25 vs random 25"
          note={lift ? `95% interval ${lift.lift_ci_lo.toFixed(1)}x to ${lift.lift_ci_hi.toFixed(1)}x, 90 days` : undefined}
        />
      </section>

      <section>
        <SectionTitle hint="updated every weekday">Top accounts right now</SectionTitle>
        <ol className="divide-y divide-border rounded-lg border border-border bg-surface">
          {top.map((f) => (
            <li key={f.id}>
              <Link href={`/firm/${f.id}`} className="grid grid-cols-[2rem_1fr_auto] items-center gap-3 px-4 py-3 transition-colors duration-150 hover:bg-surface-2 sm:grid-cols-[2rem_14rem_1fr_6rem]">
                <span className="num text-sm text-faint">{f.rank}</span>
                <span className="flex min-w-0 items-center gap-2">
                  <TierBadge tier={f.tier} />
                  <span className="truncate font-medium">{f.name}</span>
                </span>
                <span className="col-span-3 line-clamp-2 text-sm text-muted sm:col-span-1">{f.why_now}</span>
                <span className="hidden items-center gap-2 sm:flex">
                  <span className="num w-7 text-right text-sm">{f.display_score}</span>
                  <ScoreBar fit={f.fit_points ?? 0} hiring={f.hiring_points ?? 0} deal={f.event_points ?? 0} leader={f.leader_points ?? 0} />
                </span>
              </Link>
            </li>
          ))}
        </ol>
        <div className="mt-3 flex items-center justify-between text-sm">
          <span className="text-faint">{TYPE_LABEL.reit}s, real estate PE, investment managers</span>
          <Link href="/dashboard" className="text-accent hover:underline">See all accounts</Link>
        </div>
      </section>

      <section>
        <SectionTitle>How it works</SectionTitle>
        <div className="grid gap-3 md:grid-cols-3">
          {[
            ["1. Sources", "SEC 8-Ks and Form Ds, 15+ job board systems, company newsrooms and real estate wires. Public pages only, robots.txt respected, one request a second per site."],
            ["2. Scoring", "Fit to the profile, then timing: hiring, deals and funds, new leaders, each fading with age. Patterns like new capital plus hiring add a bonus. Every point traces to a source."],
            ["3. Daily delivery", "A weekday digest of who moved, who is new, and why now. Firms not on the list are found by discovery and judged with the same score."],
          ].map(([t, d]) => (
            <div key={t} className="rounded-lg border border-border bg-surface p-4">
              <h3 className="text-sm font-semibold">{t}</h3>
              <p className="mt-1.5 text-sm leading-relaxed text-muted">{d}</p>
            </div>
          ))}
        </div>
        <figure className="mt-3">
          <Link href={`/firm/${SCREENSHOT_FIRM}`} className="block overflow-hidden rounded-lg border border-border shadow-sm transition-opacity duration-150 hover:opacity-95">
            <Image src={firmLight} alt="A tripwire firm page: why now, the score breakdown, and every open role with its source link" className="block h-auto w-full dark:hidden" sizes="(min-width: 1152px) 1120px, 100vw" placeholder="blur" />
            <Image src={firmDark} alt="A tripwire firm page: why now, the score breakdown, and every open role with its source link" className="hidden h-auto w-full dark:block" sizes="(min-width: 1152px) 1120px, 100vw" placeholder="blur" />
          </Link>
          <figcaption className="mt-2 text-xs text-faint">A firm page. Every point in the score traces to a signal, and every signal links to its source.</figcaption>
        </figure>
        <p className="mt-3 text-sm">
          <Link href="/how" className="text-accent hover:underline">The full method, the backtest and its caveats</Link>
        </p>
      </section>
    </div>
  );
}
