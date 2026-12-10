"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import type { Change, Signal, SignalType, Tier, Weight } from "@/lib/data";
import { PROPERTY_LABEL, SIGNAL_LABEL, TIER_NOTE, TYPE_LABEL, day } from "@/lib/format";
import { ScoreBar, SectionTitle, SignalPill, SignalRow, TierBadge } from "@/components/ui";

export type DashFirm = {
  id: string; name: string; hq_state: string | null; company_type: string | null; property_types: string[];
  display_score: number; score: number; tier: Tier; rank: number; why_now: string; fit_points: number;
  hiring_points: number; event_points: number; leader_points: number; is_discovered: boolean;
  discovered_on: string | null; is_lender: boolean; signal_types: string[];
};

const TABS = [
  { id: "top", label: "Top accounts" },
  { id: "new", label: "New firms discovered" },
  { id: "feed", label: "Today's feed" },
  { id: "signals", label: "Signals and weights" },
] as const;
type TabId = (typeof TABS)[number]["id"];

const CHANGE_LABEL: Record<string, string> = {
  new_signal: "New signal",
  moved_up: "Moved up",
  moved_down: "Moved down",
  new_a: "New A tier",
  entered_top: "Entered the top 25",
  discovered: "Discovered",
};

export function Dashboard({
  firms,
  recent,
  changes,
  weights,
  publishedAt,
}: {
  firms: DashFirm[];
  recent: (Signal & { firm_name: string })[];
  changes: Change[];
  weights: Weight[];
  publishedAt: string | null;
}) {
  const [tab, setTab] = useState<TabId>("top");
  useEffect(() => {
    const h = window.location.hash.slice(1) as TabId;
    if (TABS.some((t) => t.id === h)) setTab(h); // eslint-disable-line react-hooks/set-state-in-effect
  }, []);
  function choose(id: TabId) {
    setTab(id);
    history.replaceState(null, "", `#${id}`);
  }

  return (
    <div>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Dashboard</h1>
          <p className="mt-1 text-sm text-muted">
            {firms.length} firms, ranked by score. Published <span className="num">{publishedAt ? `${publishedAt.slice(0, 16).replace("T", " ")} UTC` : ""}</span>.
          </p>
        </div>
      </div>
      <div role="tablist" aria-label="Dashboard views" className="mb-5 flex gap-1 overflow-x-auto border-b border-border">
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => choose(t.id)}
            className={`-mb-px cursor-pointer whitespace-nowrap border-b-2 px-3 py-2 text-sm transition-colors duration-150 ${
              tab === t.id ? "border-accent-strong text-text" : "border-transparent text-muted hover:text-text"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === "top" && <TopAccounts firms={firms} />}
      {tab === "new" && <Discovered firms={firms.filter((f) => f.is_discovered)} />}
      {tab === "feed" && <Feed recent={recent} changes={changes} />}
      {tab === "signals" && <Taxonomy weights={weights} />}
    </div>
  );
}

type SortKey = "rank" | "name" | "hq_state";

function TopAccounts({ firms }: { firms: DashFirm[] }) {
  const [q, setQ] = useState("");
  const [tiers, setTiers] = useState<Set<Tier>>(new Set());
  const [signal, setSignal] = useState("");
  const [state, setState] = useState("");
  const [ptype, setPtype] = useState("");
  const [hideLenders, setHideLenders] = useState(false);
  const [sort, setSort] = useState<SortKey>("rank");

  const states = useMemo(() => [...new Set(firms.map((f) => f.hq_state).filter(Boolean))].sort() as string[], [firms]);
  const ptypes = useMemo(() => [...new Set(firms.flatMap((f) => f.property_types))].sort(), [firms]);

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const out = firms.filter(
      (f) =>
        (!needle || f.name.toLowerCase().includes(needle)) &&
        (!tiers.size || tiers.has(f.tier)) &&
        (!signal || f.signal_types.includes(signal)) &&
        (!state || f.hq_state === state) &&
        (!ptype || f.property_types.includes(ptype)) &&
        (!hideLenders || !f.is_lender),
    );
    return out.sort((a, b) =>
      sort === "rank" ? a.rank - b.rank : sort === "name" ? a.name.localeCompare(b.name) : (a.hq_state ?? "").localeCompare(b.hq_state ?? ""),
    );
  }, [firms, q, tiers, signal, state, ptype, hideLenders, sort]);

  const select = "h-9 cursor-pointer rounded-md border border-border bg-surface px-2 text-sm text-text";
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <label className="sr-only" htmlFor="search">Search firms</label>
        <input
          id="search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search firms"
          className="h-9 w-full rounded-md border border-border bg-surface px-3 text-sm outline-none placeholder:text-faint focus:border-accent-strong sm:w-56"
        />
        <div className="flex gap-1" role="group" aria-label="Tier">
          {(["A", "B", "C"] as Tier[]).map((t) => (
            <button
              key={t}
              type="button"
              aria-pressed={tiers.has(t)}
              title={TIER_NOTE[t]}
              onClick={() => setTiers((old) => { const n = new Set(old); if (n.has(t)) n.delete(t); else n.add(t); return n; })}
              className={`h-9 cursor-pointer rounded-md border px-2.5 text-sm ${tiers.has(t) ? "border-accent-strong bg-accent-soft text-accent" : "border-border bg-surface text-muted"}`}
            >
              Tier {t}
            </button>
          ))}
        </div>
        <select aria-label="Signal type" className={select} value={signal} onChange={(e) => setSignal(e.target.value)}>
          <option value="">Any signal</option>
          {Object.entries(SIGNAL_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <select aria-label="HQ state" className={select} value={state} onChange={(e) => setState(e.target.value)}>
          <option value="">Any state</option>
          {states.map((s) => <option key={s}>{s}</option>)}
        </select>
        <select aria-label="Property type (approximate)" className={select} value={ptype} onChange={(e) => setPtype(e.target.value)}>
          <option value="">Any property type (approx)</option>
          {ptypes.map((p) => <option key={p} value={p}>{PROPERTY_LABEL[p] ?? p}</option>)}
        </select>
        <label className="flex cursor-pointer items-center gap-1.5 text-sm text-muted">
          <input type="checkbox" checked={hideLenders} onChange={(e) => setHideLenders(e.target.checked)} />
          Hide lenders
        </label>
        <select aria-label="Sort" className={`${select} ml-auto`} value={sort} onChange={(e) => setSort(e.target.value as SortKey)}>
          <option value="rank">Sort: score</option>
          <option value="name">Sort: name</option>
          <option value="hq_state">Sort: state</option>
        </select>
      </div>
      <p className="mb-2 text-xs text-faint" aria-live="polite">{shown.length} firms</p>
      <div className="overflow-hidden rounded-lg border border-border bg-surface">
        <table className="w-full text-sm">
          <thead className="bg-surface-2 text-left text-xs uppercase tracking-wide text-faint">
            <tr>
              <th className="w-12 px-3 py-2 font-medium">#</th>
              <th className="px-3 py-2 font-medium">Firm</th>
              <th className="hidden px-3 py-2 font-medium md:table-cell">Why now</th>
              <th className="w-40 px-3 py-2 font-medium">Score</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {shown.slice(0, 150).map((f) => (
              <tr key={f.id} className="transition-colors duration-100 hover:bg-surface-2">
                <td className="num px-3 py-2.5 align-top text-faint">{f.rank}</td>
                <td className="px-3 py-2.5 align-top">
                  <Link href={`/firm/${f.id}`} className="flex items-center gap-2 font-medium hover:text-accent">
                    <TierBadge tier={f.tier} />
                    <span>{f.name}</span>
                  </Link>
                  <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-faint">
                    {f.hq_state ? <span>{f.hq_state}</span> : null}
                    {f.company_type ? <span>{TYPE_LABEL[f.company_type] ?? f.company_type}</span> : null}
                    {f.is_lender ? <span className="rounded bg-surface-2 px-1">lender, half weight</span> : null}
                    {f.is_discovered ? <span className="rounded bg-accent-soft px-1 text-accent">discovered</span> : null}
                    {f.signal_types.map((t) => <SignalPill key={t} type={t as SignalType} />)}
                  </div>
                  <p className="mt-1 line-clamp-2 text-xs text-muted md:hidden">{f.why_now}</p>
                </td>
                <td className="hidden px-3 py-2.5 align-top text-muted md:table-cell">
                  <span className="line-clamp-2">{f.why_now || "No live signal."}</span>
                </td>
                <td className="px-3 py-2.5 align-top">
                  <div className="flex items-center gap-2">
                    <span className="num w-7 text-right">{f.display_score}</span>
                    <ScoreBar fit={f.fit_points} hiring={f.hiring_points} deal={f.event_points} leader={f.leader_points} />
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {shown.length > 150 ? <p className="border-t border-border px-3 py-2 text-xs text-faint">Showing the first 150. Narrow the filters to see the rest.</p> : null}
      </div>
      <Legend />
    </div>
  );
}

function Legend() {
  return (
    <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-faint">
      <span className="flex items-center gap-1.5"><span className="h-2 w-3 rounded-sm bg-faint/50" />fit</span>
      <span className="flex items-center gap-1.5"><span className="h-2 w-3 rounded-sm bg-hiring" />hiring</span>
      <span className="flex items-center gap-1.5"><span className="h-2 w-3 rounded-sm bg-deal" />deals and funds</span>
      <span className="flex items-center gap-1.5"><span className="h-2 w-3 rounded-sm bg-leader" />new leaders</span>
      <span>Property types are approximate (from names, filings and fund names).</span>
    </div>
  );
}

function Discovered({ firms }: { firms: DashFirm[] }) {
  const sorted = [...firms].sort((a, b) => a.rank - b.rank);
  return (
    <div>
      <p className="mb-3 max-w-2xl text-sm text-muted">
        Firms that weren&apos;t on the starting list. Discovery finds them in SEC Form D and 8-K filings and real estate
        newswires, keeps only US commercial real estate investors, and scores them the same way. Only accepted firms appear
        here; anything uncertain goes to a private review queue.
      </p>
      <ul className="divide-y divide-border rounded-lg border border-border bg-surface">
        {sorted.map((f) => (
          <li key={f.id} className="flex flex-col gap-1 px-4 py-3 sm:flex-row sm:items-center sm:gap-4">
            <span className="num w-20 shrink-0 text-xs text-faint">{day(f.discovered_on)}</span>
            <Link href={`/firm/${f.id}`} className="flex min-w-0 items-center gap-2 font-medium hover:text-accent sm:w-64">
              <TierBadge tier={f.tier} /> <span className="truncate">{f.name}</span>
            </Link>
            <span className="line-clamp-2 flex-1 text-sm text-muted">{f.why_now || "No live signal yet."}</span>
            <span className="num shrink-0 text-sm">#{f.rank}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Feed({ recent, changes }: { recent: (Signal & { firm_name: string })[]; changes: Change[] }) {
  const latest = changes[0]?.day;
  const today = changes.filter((c) => c.day === latest);
  return (
    <div className="grid gap-8 lg:grid-cols-[1fr_20rem]">
      <section>
        <SectionTitle hint="newest first">Latest signals</SectionTitle>
        <ul className="rounded-lg border border-border bg-surface px-4">
          {recent.slice(0, 60).map((s) => <SignalRow key={s.id} s={s} showFirm />)}
        </ul>
      </section>
      <section>
        <SectionTitle hint={latest ? `since ${day(latest)}` : undefined}>Changes since yesterday</SectionTitle>
        {today.length ? (
          <ul className="space-y-2">
            {today.map((c) => (
              <li key={c.id} className="rounded-lg border border-border bg-surface p-3 text-sm">
                <div className="text-xs text-faint">{CHANGE_LABEL[c.change_type] ?? c.change_type}</div>
                {c.firm_id ? <Link href={`/firm/${c.firm_id}`} className="font-medium hover:text-accent">{c.firm_name}</Link> : <span className="font-medium">{c.firm_name}</span>}
                {c.detail ? <div className="mt-0.5 text-muted">{c.detail}</div> : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-muted">No changes in the latest run.</p>
        )}
      </section>
    </div>
  );
}

function Taxonomy({ weights }: { weights: Weight[] }) {
  const about: Record<string, string> = {
    hiring: "Open roles on the firm's own job board. Key roles (deals, asset management, investor relations, data and AI) count in full; support roles (accounting, tax, general IT, admin) half; interns a quarter. The 2nd role adds 50%, later ones 25%. US roles only.",
    acquisition_or_fund_close: "Acquisitions (8-K Item 2.01, press releases) and fund raises (Form D). Sales of $100M+ count half (capital to redeploy). Single-property raises count half.",
    new_leader: "A new CIO, CFO, COO, head of data or asset management (8-K Item 5.02 and announcements). A new CEO counts 75%; a reappointment never counts.",
    fit: "Points for matching the profile: firm type and size. Never decays.",
  };
  return (
    <div className="grid gap-3 md:grid-cols-2">
      {weights.map((w) => (
        <div key={w.signal_type} className="rounded-lg border border-border bg-surface p-4">
          <div className="flex items-center justify-between">
            <h3 className="font-medium">{SIGNAL_LABEL[w.signal_type as SignalType] ?? "Fit"}</h3>
            <span className="num text-sm text-muted">weight {w.weight}</span>
          </div>
          <p className="mt-2 text-sm text-muted">{about[w.signal_type] ?? w.note}</p>
          <div className="mt-3 flex gap-4 text-xs text-faint">
            {w.half_life_days ? <span>half-life <span className="num">{w.half_life_days}</span> days</span> : <span>no decay</span>}
            {w.lookback_days ? <span>look-back <span className="num">{w.lookback_days}</span> days</span> : null}
          </div>
        </div>
      ))}
    </div>
  );
}
