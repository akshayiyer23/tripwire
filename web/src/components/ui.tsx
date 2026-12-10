// Small presentational pieces shared by every page. Server components: no client JS.
import Link from "next/link";

import type { Signal, SignalType, Tier } from "@/lib/data";
import { SIGNAL_LABEL, day, money, sourceHost } from "@/lib/format";

export function TierBadge({ tier, className = "" }: { tier: Tier; className?: string }) {
  const style =
    tier === "A"
      ? "bg-accent-strong text-white border-accent-strong"
      : tier === "B"
        ? "bg-accent-soft text-accent border-accent/40"
        : "bg-surface-2 text-muted border-border";
  return (
    <span
      className={`num inline-flex h-5 min-w-5 items-center justify-center rounded border px-1 text-[11px] font-semibold ${style} ${className}`}
      title={`Tier ${tier}`}
    >
      {tier}
    </span>
  );
}

const SIGNAL_STYLE: Record<SignalType, string> = {
  hiring: "bg-hiring-soft text-hiring",
  acquisition_or_fund_close: "bg-deal-soft text-deal",
  new_leader: "bg-leader-soft text-leader",
};

export function SignalPill({ type }: { type: SignalType }) {
  return (
    <span className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium ${SIGNAL_STYLE[type]}`}>
      {SIGNAL_LABEL[type]}
    </span>
  );
}

/** Where a firm's points come from: fit, hiring, deals / funds, leaders (widths sum to the score). */
export function ScoreBar({
  fit,
  hiring,
  deal,
  leader,
  max = 100,
  height = "h-1.5",
}: {
  fit: number;
  hiring: number;
  deal: number;
  leader: number;
  max?: number;
  height?: string;
}) {
  const total = Math.max(fit + hiring + deal + leader, 1);
  const scale = Math.min(1, total / max);
  const part = (v: number) => `${((v / total) * scale * 100).toFixed(2)}%`;
  return (
    <div className={`flex w-full overflow-hidden rounded-full bg-surface-2 ${height}`} aria-hidden>
      <span className="bg-faint/50" style={{ width: part(fit) }} />
      <span className="bg-hiring" style={{ width: part(hiring) }} />
      <span className="bg-deal" style={{ width: part(deal) }} />
      <span className="bg-leader" style={{ width: part(leader) }} />
    </div>
  );
}

export function StatTile({ value, label, note }: { value: string; label: string; note?: string }) {
  return (
    <div className="rounded-lg border border-border bg-surface p-4">
      <div className="num text-2xl font-semibold tracking-tight text-text">{value}</div>
      <div className="mt-1 text-sm text-muted">{label}</div>
      {note ? <div className="mt-1 text-xs text-faint">{note}</div> : null}
    </div>
  );
}

export function SourceLink({ url, children }: { url: string; children?: React.ReactNode }) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="text-xs text-faint underline decoration-border-strong underline-offset-2 hover:text-accent"
    >
      {children ?? sourceHost(url)}
    </a>
  );
}

/** A non-US signal is shown but never scored; a support role or intern counts for less. */
export function isScored(s: Signal) {
  return !(s.geography === "non-US" && s.points == null);
}

export function SignalTags({ s }: { s: Signal }) {
  return (
    <>
      {s.signal_type === "hiring" && s.subtype === "support" ? (
        <span className="rounded bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted" title="Accounting, tax, general IT or admin: counts half">
          support role
        </span>
      ) : null}
      {s.signal_type === "hiring" && s.subtype === "intern" ? (
        <span className="rounded bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted" title="Internship: counts a quarter">
          intern
        </span>
      ) : null}
      {!isScored(s) ? (
        <span className="rounded border border-border px-1.5 py-0.5 text-[11px] text-faint" title="tripwire ranks US buyers: this signal is shown but adds no points">
          non-US, not scored
        </span>
      ) : null}
    </>
  );
}

export function SignalRow({ s, showFirm }: { s: Signal & { firm_name?: string }; showFirm?: boolean }) {
  return (
    <li className="flex flex-col gap-1 border-b border-border py-2.5 last:border-0 sm:flex-row sm:items-start sm:gap-3">
      <div className="flex shrink-0 flex-wrap items-center gap-2 sm:w-44">
        <span className="num text-xs text-faint">{day(s.signal_date)}</span>
        <SignalPill type={s.signal_type} />
        <SignalTags s={s} />
      </div>
      <div className="min-w-0 flex-1">
        {showFirm && s.firm_name ? (
          <Link href={`/firm/${s.firm_id}`} className="mr-1.5 text-sm font-medium hover:text-accent">
            {s.firm_name}
          </Link>
        ) : null}
        <span className="text-sm text-text">{s.headline}</span>
        {s.amount_usd ? <span className="num ml-1.5 text-xs text-muted">{money(s.amount_usd)}</span> : null}
        <div className="mt-0.5 flex flex-wrap gap-x-3">
          {s.location ? <span className="text-xs text-faint">{s.location}</span> : null}
          <SourceLink url={s.source_url} />
        </div>
      </div>
      {s.points != null ? <span className="num shrink-0 text-xs text-muted sm:pt-0.5">+{s.points.toFixed(1)}</span> : null}
    </li>
  );
}

export function SectionTitle({ children, hint }: { children: React.ReactNode; hint?: string }) {
  return (
    <div className="mb-3 flex items-baseline justify-between gap-3">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">{children}</h2>
      {hint ? <span className="text-xs text-faint">{hint}</span> : null}
    </div>
  );
}
