import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = { title: "Ask" };

// Step 3 builds the agent here. Until then this page says so plainly.
export default function AskPage() {
  return (
    <div className="max-w-2xl">
      <h1 className="text-2xl font-semibold tracking-tight">Ask tripwire</h1>
      <p className="mt-3 text-muted">
        The agent that answers questions from tripwire&apos;s data, with a source link on every fact, is being built next. For
        now, browse the <Link href="/dashboard" className="text-accent hover:underline">dashboard</Link>.
      </p>
    </div>
  );
}
