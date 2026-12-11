// One answer: a short summary, facts each with their source link and date, and firm cards. No
// hooks, so the chat (client) and the share page (server) render it the same way.
import Link from "next/link";

import type { Answer } from "@/lib/agent/answer";
import { TierBadge } from "@/components/ui";

export function AnswerView({ answer }: { answer: Answer }) {
  return (
    <div className="space-y-3">
      <p className={`text-[15px] leading-relaxed ${answer.kind === "answer" ? "text-text" : "text-muted"}`}>{answer.summary}</p>
      {answer.facts.length ? (
        <ul className="space-y-2">
          {answer.facts.map((f, i) => (
            <li key={i} className="rounded-md border border-border bg-surface px-3 py-2">
              <p className="text-sm">{f.text}</p>
              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5">
                {f.sources.map((s) => (
                  <a
                    key={s.id}
                    href={s.url}
                    {...(s.url.startsWith("/") ? {} : { target: "_blank", rel: "noopener noreferrer" })}
                    className="text-xs text-faint underline decoration-border-strong underline-offset-2 hover:text-accent"
                  >
                    {s.label}
                    {s.date ? <span className="num"> · {s.date.slice(0, 10)}</span> : null}
                  </a>
                ))}
              </div>
            </li>
          ))}
        </ul>
      ) : null}
      {answer.cards.length ? (
        <div className="grid gap-2 sm:grid-cols-3">
          {answer.cards.map((c) => (
            <Link key={c.id} href={`/firm/${c.id}`} className="rounded-lg border border-border bg-surface p-3 transition-colors duration-150 hover:border-accent">
              <div className="flex items-center gap-2">
                <TierBadge tier={c.tier as "A" | "B" | "C"} />
                <span className="truncate text-sm font-medium">{c.name}</span>
                <span className="num ml-auto text-sm">{c.score}</span>
              </div>
              <p className="mt-1.5 line-clamp-3 text-xs text-muted">{c.why_now || "No live signal."}</p>
              <p className="num mt-1.5 text-[11px] text-faint">rank #{c.rank}</p>
            </Link>
          ))}
        </div>
      ) : null}
      {answer.lookup ? (
        <Link
          href={`/lookup?name=${encodeURIComponent(answer.lookup)}`}
          className="inline-flex h-9 items-center rounded-md bg-accent-strong px-3 text-sm font-medium text-white transition-opacity duration-150 hover:opacity-90"
        >
          Look up {answer.lookup} live
        </Link>
      ) : null}
      <p className="text-[11px] text-faint">
        Answered from tripwire data published <span className="num">{answer.published_at.slice(0, 16).replace("T", " ")} UTC</span>. Every fact links to its source.
      </p>
    </div>
  );
}
