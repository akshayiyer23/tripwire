import type { Metadata } from "next";
import Link from "next/link";
import { cookies } from "next/headers";
import { notFound } from "next/navigation";
import { Suspense } from "react";

import { Ask } from "@/components/ask";
import { CopyButton } from "@/components/copy-button";
import { RoomGate } from "@/components/room-gate";
import { SectionTitle, StatTile, TierBadge } from "@/components/ui";
import { getFirms } from "@/lib/data";
import { money } from "@/lib/format";
import { COOKIE, sessionOk, slugOk } from "@/lib/room/auth";
import { loadRoom } from "@/lib/room/data";
import { orderReview, splitTitle } from "@/lib/room/review";

import { signOut } from "./actions";

export const metadata: Metadata = { title: "Private room", robots: { index: false, follow: false } };

const label = () => process.env.ROOM_LABEL?.trim() || "Private room";

// Everything below depends on the request (the session cookie), so it renders per request inside
// Suspense; the room's data is never prerendered or cached.
export default function RoomPage({ params }: PageProps<"/room/[slug]">) {
  return (
    <Suspense fallback={<div className="mx-auto mt-16 h-48 max-w-sm animate-pulse rounded-xl bg-surface-2" aria-busy />}>
      <Room params={params} />
    </Suspense>
  );
}

async function Room({ params }: { params: PageProps<"/room/[slug]">["params"] }) {
  const { slug } = await params;
  if (!slugOk(slug)) notFound(); // the proxy already 404s other slugs; this is the second lock
  if (!sessionOk((await cookies()).get(COOKIE)?.value)) return <RoomGate slug={slug} label={label()} />;

  const firms = await getFirms();
  const { accounts, review } = await loadRoom(firms);
  const withTitle = accounts.filter((a) => a.buyer_title).length;
  const queue = orderReview(review);
  const tierA = accounts.filter((a) => a.firm.tier === "A").length;

  return (
    <div className="space-y-12">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-xs uppercase tracking-widest text-accent">Private room</p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">{label()}</h1>
          <p className="mt-1 text-sm text-muted">
            The top 25 accounts for this profile, who to talk to (by title), and drafts to start from. Drafts only: nothing here
            sends anything.
          </p>
        </div>
        <form action={signOut}>
          <input type="hidden" name="slug" value={slug} />
          <button type="submit" className="cursor-pointer rounded-md border border-border px-3 py-1.5 text-sm text-muted hover:text-text">Sign out</button>
        </form>
      </header>

      <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatTile value={String(accounts.length)} label="accounts" note="ranked by score" />
        <StatTile value={String(tierA)} label="tier A" note="act now" />
        <StatTile value={String(withTitle)} label="with a buyer title" note="titles only, never names" />
        <StatTile value={String(review.length)} label="in the review queue" note="discovered, not yet accepted" />
      </section>

      <section className="rounded-lg border border-border bg-surface p-5">
        <Ask
          endpoint="/api/room/ask"
          title="Ask about these 25"
          intro="Scoped to this room's accounts, from public signals only. Answers here aren't stored or shareable."
          examples={["Which of these are hiring for acquisitions?", "Which raised capital in the last 60 days?", "Compare the top two"]}
          share={false}
          readQuery={false}
          embedded
        />
      </section>
      <section>
        <SectionTitle hint="titles only; drafts to edit before use">Top 25</SectionTitle>
        <ol className="space-y-3">
          {accounts.map((a) => (
            <li key={a.firm.id} className="rounded-lg border border-border bg-surface p-4">
              <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
                <span className="num w-6 pt-0.5 text-sm text-faint">{a.rank}</span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <TierBadge tier={a.firm.tier} />
                    <Link href={`/firm/${a.firm.id}`} className="font-medium hover:text-accent">{a.firm.name}</Link>
                    <span className="num text-sm text-muted">{a.firm.display_score}</span>
                    {a.firm.hq_state ? <span className="text-xs text-faint">HQ {a.firm.hq_state}</span> : null}
                  </div>
                  <p className="mt-1 text-sm text-muted">{a.firm.why_now || "No live signal."}</p>
                </div>
                <dl className="grid w-full gap-x-6 gap-y-1 text-sm sm:w-auto sm:grid-cols-[auto_auto]">
                  <dt className="text-xs text-faint">Talk to</dt>
                  <dd>
                    {(() => {
                      const t = splitTitle(a.buyer_title);
                      if (!t.title) return <span className="text-faint">no title found</span>;
                      return t.suggested ? (
                        <>
                          {t.title} <span className="text-xs text-faint">suggested title</span>
                        </>
                      ) : (
                        t.title
                      );
                    })()}
                  </dd>
                  <dt className="text-xs text-faint">Send window</dt>
                  <dd className="text-muted">{a.send_window ?? ""}</dd>
                </dl>
              </div>
              {a.opener || a.follow_up ? (
                <div className="mt-3 grid gap-3 md:grid-cols-2">
                  {[["Opener (draft)", a.opener], ["Follow-up (draft)", a.follow_up]].map(([title, text]) =>
                    text ? (
                      <div key={title} className="rounded-md bg-surface-2 p-3">
                        <div className="mb-1 flex items-center justify-between">
                          <span className="text-xs text-faint">{title}</span>
                          <CopyButton text={text} />
                        </div>
                        <p className="whitespace-pre-line text-sm">{text}</p>
                      </div>
                    ) : null,
                  )}
                </div>
              ) : null}
            </li>
          ))}
        </ol>
      </section>

      <section>
        <SectionTitle hint="clearest first: most confident, then largest offering; not scored or shown publicly">Review queue</SectionTitle>
        <div className="overflow-x-auto rounded-lg border border-border bg-surface">
          <table className="w-full text-sm">
            <thead className="bg-surface-2 text-left text-xs uppercase tracking-wide text-faint">
              <tr>
                <th className="px-3 py-2 font-medium">First seen</th>
                <th className="px-3 py-2 font-medium">Candidate</th>
                <th className="px-3 py-2 font-medium">Type</th>
                <th className="px-3 py-2 font-medium">Largest offering</th>
                <th className="px-3 py-2 font-medium">Why it&apos;s in review</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {queue.shown.map((r) => (
                <tr key={r.candidate_key} className="align-top">
                  <td className="num whitespace-nowrap px-3 py-2 text-faint">{r.first_seen ?? ""}</td>
                  <td className="px-3 py-2">
                    {r.evidence_url ? <a href={r.evidence_url} target="_blank" rel="noopener noreferrer" className="hover:text-accent">{r.name}</a> : r.name}
                  </td>
                  <td className="px-3 py-2 text-muted">{r.firm_type ?? ""}</td>
                  <td className="num px-3 py-2 text-muted">{money(r.max_offering)}</td>
                  <td className="px-3 py-2 text-muted">{r.reason ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {queue.rest.length ? (
          <details className="mt-3">
            <summary className="cursor-pointer text-sm text-accent">
              Show all {review.length} (includes one-word names too vague to judge)
            </summary>
            <ul className="mt-2 divide-y divide-border rounded-lg border border-border bg-surface text-sm">
              {queue.rest.map((r) => (
                <li key={r.candidate_key} className="grid gap-1 px-3 py-2 sm:grid-cols-[6rem_14rem_1fr]">
                  <span className="num text-faint">{r.first_seen ?? ""}</span>
                  {r.evidence_url ? <a href={r.evidence_url} target="_blank" rel="noopener noreferrer" className="hover:text-accent">{r.name}</a> : <span>{r.name}</span>}
                  <span className="text-muted">{r.reason ?? ""}</span>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </section>

    </div>
  );
}
