"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import type { Answer } from "@/lib/agent/answer";
import { AnswerView } from "@/components/answer-view";

type Turn = { question: string; steps: string[]; answer?: Answer; id?: string; error?: string; done: boolean };

export const EXAMPLES = [
  "What's happening at Prologis?",
  "Which firms are hiring AI or data teams?",
  "New funds raised in the last 30 days",
  "Texas multifamily firms with a new CIO",
  "New firms discovered this week",
  "Compare UDR and Welltower",
];

type AskProps = {
  endpoint?: string;
  title?: string;
  intro?: string;
  examples?: string[];
  share?: boolean; // share links: public Ask only (room answers are never stored)
  readQuery?: boolean; // /ask?q=... asks right away
  embedded?: boolean; // inside another page: an h2, not the page's h1
};

export function Ask({
  endpoint = "/api/ask",
  title = "Ask tripwire",
  intro = "Answers come only from tripwire's data, and every fact links to its source. Companies only, never people.",
  examples = EXAMPLES,
  share = true,
  readQuery = true,
  embedded = false,
}: AskProps = {}) {
  const Heading = embedded ? "h2" : "h1";
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState("");
  const busy = turns.some((t) => !t.done);
  const asked = useRef(false);

  async function ask(question: string) {
    const q = question.trim();
    if (!q || busy) return;
    setText("");
    setTurns((old) => [...old, { question: q, steps: [], done: false }]);
    const update = (fn: (t: Turn) => Turn) => setTurns((old) => old.map((t, i) => (i === old.length - 1 ? fn(t) : t)));
    try {
      const res = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: q }) });
      if (!res.body) throw new Error("no response");
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop() ?? "";
        for (const line of lines.filter(Boolean)) {
          const ev = JSON.parse(line);
          if (ev.type === "step") update((t) => ({ ...t, steps: [...t.steps, ev.label] }));
          if (ev.type === "answer") update((t) => ({ ...t, answer: ev.answer, id: ev.id }));
          if (ev.type === "error") update((t) => ({ ...t, error: ev.message }));
        }
      }
    } catch {
      update((t) => ({ ...t, error: "Couldn't reach Ask. Check your connection and try again." }));
    } finally {
      update((t) => ({ ...t, done: true }));
    }
  }

  // /ask?q=... (the landing page's box and examples) asks right away; read after load so the
  // page itself stays static
  useEffect(() => {
    const q = new URLSearchParams(location.search).get("q");
    if (readQuery && q && !asked.current) {
      asked.current = true;
      void ask(q);
    }
  });

  return (
    <div className={embedded ? "" : "mx-auto max-w-3xl"}>
      <Heading className={`${embedded ? "text-lg" : "text-2xl"} font-semibold tracking-tight`}>{title}</Heading>
      <p className="mt-1 text-sm text-muted">{intro}</p>

      <div className="mt-6 space-y-8" aria-live="polite">
        {turns.map((t, i) => (
          <section key={i} className="space-y-3">
            <p className="ml-auto w-fit max-w-[85%] rounded-lg bg-surface-2 px-3 py-2 text-sm">{t.question}</p>
            {!t.answer && !t.error ? (
              <ol className="space-y-1 text-sm text-muted">
                {(t.steps.length ? t.steps : ["Thinking"]).map((s, k, all) => (
                  <li key={k} className="flex items-center gap-2">
                    <span className={`h-1.5 w-1.5 rounded-full ${k === all.length - 1 ? "animate-pulse bg-accent-strong" : "bg-faint"}`} aria-hidden />
                    {s}
                  </li>
                ))}
              </ol>
            ) : null}
            {t.error ? <p className="text-sm text-bad">{t.error}</p> : null}
            {t.answer ? (
              <>
                <AnswerView answer={t.answer} />
                {share && t.id ? (
                  <button
                    type="button"
                    onClick={() => navigator.clipboard?.writeText(`${location.origin}/ask/${t.id}`)}
                    className="cursor-pointer text-xs text-accent hover:underline"
                  >
                    Copy share link
                  </button>
                ) : null}
              </>
            ) : null}
          </section>
        ))}
      </div>

      <form
        className={embedded ? "mt-4" : "sticky bottom-4 mt-8"}
        onSubmit={(e) => {
          e.preventDefault();
          void ask(text);
        }}
      >
        <label htmlFor="ask" className="sr-only">Ask tripwire</label>
        <div className="flex gap-2 rounded-xl border border-border-strong bg-surface p-1.5 shadow-sm focus-within:border-accent-strong">
          <input
            id="ask"
            value={text}
            onChange={(e) => setText(e.target.value)}
            maxLength={500}
            placeholder="Ask about a firm, a signal, or a market"
            className="min-w-0 flex-1 bg-transparent px-3 py-2 text-base outline-none placeholder:text-faint"
            autoComplete="off"
          />
          <button type="submit" disabled={busy} className="cursor-pointer rounded-lg bg-accent-strong px-4 py-2 text-sm font-medium text-white transition-opacity duration-150 hover:opacity-90 disabled:cursor-wait disabled:opacity-50">
            Ask
          </button>
        </div>
        {!turns.length ? (
          <div className="mt-3 flex flex-wrap gap-2">
            {examples.map((q) => (
              <button key={q} type="button" onClick={() => void ask(q)} className="cursor-pointer rounded-full border border-border bg-surface px-3 py-1.5 text-xs text-muted transition-colors duration-150 hover:border-accent hover:text-text">
                {q}
              </button>
            ))}
          </div>
        ) : null}
        <p className="mt-2 text-[11px] text-faint">15 questions a day. <Link href="/how" className="underline">How the data is made</Link>.</p>
      </form>
    </div>
  );
}
