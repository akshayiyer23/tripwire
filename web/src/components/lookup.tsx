"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import type { LookupResult, LookupStatus } from "@/lib/lookup/store";

type Status = {
  id: string;
  query: string;
  status: LookupStatus;
  progress: { step: string; at: string }[];
  result: LookupResult | null;
  error: string | null;
  waking: boolean;
};

const STEPS = ["Checking the tracked list", "Checking SEC filings", "Finding the website", "Classifying the firm", "Reading the careers board", "Reading filings and news", "Scoring"];
const SITE_KEY = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY ?? "";

declare global {
  interface Window {
    turnstile?: { render: (el: HTMLElement, opts: Record<string, unknown>) => string; reset: (id?: string) => void };
  }
}

function Turnstile({ onToken }: { onToken: (t: string) => void }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!SITE_KEY || !box.current) return;
    let widget: string | undefined;
    const draw = () => {
      if (box.current && window.turnstile && !widget) {
        widget = window.turnstile.render(box.current, {
          sitekey: SITE_KEY,
          theme: document.documentElement.classList.contains("dark") ? "dark" : "light",
          callback: (t: string) => onToken(t),
          "expired-callback": () => onToken(""),
          "error-callback": () => onToken(""),
        });
      }
    };
    if (window.turnstile) draw();
    else {
      const s = document.createElement("script");
      s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      s.async = true;
      s.onload = draw;
      document.head.appendChild(s);
    }
  }, [onToken]);
  return <div ref={box} className="min-h-[65px]" />;
}

export function Lookup() {
  const [company, setCompany] = useState("");
  const [domain, setDomain] = useState("");
  const [token, setToken] = useState("");
  const [id, setId] = useState<string | null>(null);
  const [st, setSt] = useState<Status | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  // ?id= shows a lookup (share link); ?name= fills the form (from an Ask answer)
  useEffect(() => {
    const q = new URLSearchParams(location.search);
    if (q.get("id")) setId(q.get("id")); // eslint-disable-line react-hooks/set-state-in-effect
    if (q.get("name")) setCompany(q.get("name")!.slice(0, 120));
  }, []);

  useEffect(() => {
    if (!id) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const r = await fetch(`/api/lookup/${id}`, { cache: "no-store" });
        if (r.status === 404) {
          setError("That lookup doesn't exist.");
          return;
        }
        const s = (await r.json()) as Status;
        if (stop) return;
        setSt(s);
        if (s.status === "queued" || s.status === "running") timer = setTimeout(poll, 2000);
      } catch {
        if (!stop) timer = setTimeout(poll, 4000);
      }
    };
    void poll();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [id]);

  async function start(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const r = await fetch("/api/lookup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ company, domain, token }) });
      const out = (await r.json()) as { id?: string; error?: string };
      if (!r.ok || !out.id) {
        setError(out.error ?? "Couldn't start the lookup.");
        window.turnstile?.reset();
        setToken("");
        return;
      }
      setSt(null);
      setId(out.id);
      history.replaceState(null, "", `/lookup?id=${out.id}`);
    } catch {
      setError("Couldn't reach the site. Check your connection.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-3xl">
      <h1 className="text-2xl font-semibold tracking-tight">Live lookup</h1>
      <p className="mt-1 text-sm text-muted">
        A firm tripwire doesn&apos;t track yet, scored live from public sources the same way as the{" "}
        <Link href="/dashboard" className="text-accent hover:underline">tracked list</Link>. Usually one to three minutes. Companies only.
      </p>

      {!id ? (
        <form onSubmit={start} className="mt-6 space-y-3 rounded-lg border border-border bg-surface p-4">
          <div className="grid gap-3 sm:grid-cols-[1fr_14rem]">
            <label className="text-sm">
              <span className="text-muted">Company</span>
              <input value={company} onChange={(e) => setCompany(e.target.value)} required minLength={2} maxLength={120} placeholder="e.g. Bridge Investment Group" className="mt-1 h-10 w-full rounded-md border border-border-strong bg-bg px-3 outline-none focus:border-accent-strong" />
            </label>
            <label className="text-sm">
              <span className="text-muted">Website (optional)</span>
              <input value={domain} onChange={(e) => setDomain(e.target.value)} maxLength={120} placeholder="example.com" className="mt-1 h-10 w-full rounded-md border border-border-strong bg-bg px-3 outline-none focus:border-accent-strong" />
            </label>
          </div>
          <Turnstile onToken={setToken} />
          {error ? <p role="alert" className="text-sm text-bad">{error}</p> : null}
          <div className="flex items-center gap-3">
            <button type="submit" disabled={busy || company.trim().length < 2} className="h-10 cursor-pointer rounded-md bg-accent-strong px-4 text-sm font-medium text-white transition-opacity duration-150 hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50">
              {busy ? "Starting" : "Look it up"}
            </button>
            <span className="text-xs text-faint">3 a day per visitor. Firms anyone looked up this week show instantly.</span>
          </div>
        </form>
      ) : null}

      {id && !st && !error ? <p className="mt-6 text-sm text-muted">Loading the lookup.</p> : null}
      {id && error ? <p className="mt-6 text-sm text-bad">{error}</p> : null}
      {st ? <Progress st={st} /> : null}
      {st?.status === "done" && st.result ? <LookupView r={st.result} /> : null}
      {st && (st.status === "done" || st.status === "failed") ? (
        <button type="button" onClick={() => { setId(null); setSt(null); setError(""); history.replaceState(null, "", "/lookup"); }} className="mt-6 cursor-pointer text-sm text-accent hover:underline">
          Look up another firm
        </button>
      ) : null}
    </div>
  );
}

function Progress({ st }: { st: Status }) {
  if (st.status === "done") return null;
  if (st.status === "daily")
    return (
      <div className="mt-6 rounded-lg border border-border bg-surface p-4 text-sm">
        <p className="font-medium">Added to tomorrow&apos;s run</p>
        <p className="mt-1 text-muted">{st.query} will be looked up in the next weekday run (around 12:00 UTC). Keep this link: it will show the result.</p>
      </div>
    );
  if (st.status === "failed")
    return (
      <div className="mt-6 rounded-lg border border-border bg-surface p-4 text-sm">
        <p className="font-medium text-bad">The lookup didn&apos;t finish</p>
        <p className="mt-1 text-muted">{st.error ?? "Something went wrong."} Try again in a few minutes.</p>
      </div>
    );
  const done = new Set(st.progress.map((p) => p.step));
  const current = st.progress.at(-1)?.step;
  return (
    <div className="mt-6 rounded-lg border border-border bg-surface p-4" aria-live="polite">
      <p className="text-sm font-medium">Looking up {st.query}</p>
      {st.status === "queued" ? (
        <p className="mt-2 flex items-center gap-2 text-sm text-muted">
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent-strong" aria-hidden />
          {st.waking ? "Waking up the lookup worker (it sleeps when idle; up to a minute)." : "Starting."}
        </p>
      ) : (
        <ol className="mt-2 space-y-1 text-sm">
          {STEPS.map((s) => (
            <li key={s} className={`flex items-center gap-2 ${done.has(s) ? "text-text" : "text-faint"}`}>
              <span className={`h-1.5 w-1.5 rounded-full ${s === current ? "animate-pulse bg-accent-strong" : done.has(s) ? "bg-ok" : "bg-border-strong"}`} aria-hidden />
              {s}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

const VERDICT_STYLE: Record<string, string> = {
  "PURSUE NOW": "bg-accent-strong text-white",
  WATCH: "bg-accent-soft text-accent",
  "NOT A FIT": "bg-surface-2 text-muted",
  "LOW CONFIDENCE": "border border-warn text-warn",
};

const CHECK_LABEL: Record<string, string> = { sec: "SEC filings", website: "Website", hiring: "Job board", news: "News" };

function Checks({ checks }: { checks: NonNullable<LookupResult["checks"]> }) {
  const keys = Object.keys(CHECK_LABEL).filter((k) => k in checks);
  if (!keys.length) return null;
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      <span className="text-faint">Sources:</span>
      {keys.map((k) => (
        <span key={k} className={`rounded px-1.5 py-0.5 ${checks[k as keyof typeof checks] ? "bg-surface-2 text-text" : "border border-border text-faint line-through"}`}>
          {CHECK_LABEL[k]} {checks[k as keyof typeof checks] ? "checked" : "not checked"}
        </span>
      ))}
    </div>
  );
}

export function LookupView({ r }: { r: LookupResult }) {
  return (
    <section className="mt-6 space-y-4 rounded-lg border border-border bg-surface p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-xl font-semibold tracking-tight">{r.name}</h2>
          <p className="mt-1 text-sm text-muted">
            {[r.domain, r.hq_state ? `HQ ${r.hq_state}` : null, r.in_universe ? "on the tracked list" : "not on the tracked list"].filter(Boolean).join(" · ")}
          </p>
        </div>
        <div className="text-right">
          <span className={`inline-block rounded px-2 py-1 text-xs font-semibold ${VERDICT_STYLE[r.verdict] ?? ""}`}>{r.verdict}</span>
          {r.display_score != null ? (
            <p className="num mt-1 text-sm text-muted">
              score {r.display_score}{r.tier ? `, tier ${r.tier}` : ""}{r.rank_today ? `, would rank #${r.rank_today} of ${r.out_of}` : ""}
            </p>
          ) : null}
        </div>
      </div>
      {r.checks ? <Checks checks={r.checks} /> : null}
      {r.board_queued ? (
        <p className="rounded-md border border-border bg-surface-2 px-3 py-2 text-sm">
          <span className="font-medium">Job board added to tomorrow&apos;s run.</span>{" "}
          <span className="text-muted">It couldn&apos;t be read from here; the next weekday run reads it in full, and looking this firm up again after that shows the full result.</span>
        </p>
      ) : null}
      {r.reasons.length ? (
        <ul className="list-disc space-y-1 pl-5 text-sm">
          {r.reasons.map((x, i) => <li key={i}>{x}</li>)}
        </ul>
      ) : null}
      {r.signals.length ? (
        <div>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">Signals</h3>
          <ul className="mt-2 space-y-2">
            {r.signals.map((s, i) => (
              <li key={i} className="rounded-md bg-surface-2 px-3 py-2 text-sm">
                <span className="text-xs text-faint">{s.type} · <span className="num">{s.date}</span></span>
                <p>{s.text}{s.amount ? <span className="num text-muted"> ({s.amount})</span> : null}</p>
                <a href={s.url} target="_blank" rel="noopener noreferrer" className="text-xs text-faint underline decoration-border-strong underline-offset-2 hover:text-accent">source</a>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {r.hiring_roles.length ? <p className="text-sm text-muted">Hiring: {r.hiring_roles.join(", ")}</p> : null}
      {r.could_not_check.length ? (
        <details className="text-sm">
          <summary className="cursor-pointer text-faint">What couldn&apos;t be checked ({r.could_not_check.length})</summary>
          <ul className="mt-1 list-disc pl-5 text-muted">
            {r.could_not_check.map((x, i) => <li key={i}>{x}</li>)}
          </ul>
        </details>
      ) : null}
      <p className="num text-[11px] text-faint">As of {r.as_of}. {r.seconds}s, Claude ${r.cost_usd.toFixed(4)}. Public sources only.</p>
    </section>
  );
}
