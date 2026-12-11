"use client";

import { useActionState } from "react";

import { signIn, type GateState } from "@/app/room/[slug]/actions";

export function RoomGate({ slug, label }: { slug: string; label: string }) {
  const [state, action, pending] = useActionState<GateState, FormData>(signIn, {});
  return (
    <div className="mx-auto mt-16 max-w-sm">
      <div className="rounded-xl border border-border bg-surface p-6 shadow-sm">
        <p className="text-xs uppercase tracking-widest text-faint">Private room</p>
        <h1 className="mt-1 text-xl font-semibold tracking-tight">{label}</h1>
        <p className="mt-2 text-sm text-muted">Enter the passcode you were given.</p>
        <form action={action} className="mt-5 space-y-3">
          <input type="hidden" name="slug" value={slug} />
          <label htmlFor="passcode" className="sr-only">Passcode</label>
          <input
            id="passcode"
            name="passcode"
            type="password"
            autoComplete="current-password"
            required
            maxLength={200}
            autoFocus
            className="h-10 w-full rounded-md border border-border-strong bg-bg px-3 text-sm outline-none focus:border-accent-strong"
          />
          {state.error ? <p role="alert" className="text-sm text-bad">{state.error}</p> : null}
          <button
            type="submit"
            disabled={pending}
            className="h-10 w-full cursor-pointer rounded-md bg-accent-strong text-sm font-medium text-white transition-opacity duration-150 hover:opacity-90 disabled:cursor-wait disabled:opacity-60"
          >
            {pending ? "Checking" : "Enter"}
          </button>
        </form>
      </div>
      <p className="mt-4 text-center text-xs text-faint">5 attempts an hour. The session lasts 12 hours.</p>
    </div>
  );
}
