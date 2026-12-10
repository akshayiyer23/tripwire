import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { Suspense } from "react";
import { cacheLife } from "next/cache";

import { AnswerView } from "@/components/answer-view";
import { answerById } from "@/lib/agent/store";

export const metadata: Metadata = { title: "Shared answer", robots: { index: false } };

// A shared answer never changes, so each one is cached for good once read.
async function load(id: string) {
  "use cache";
  cacheLife("max");
  return answerById(id);
}

export default function SharedAnswer({ params }: PageProps<"/ask/[id]">) {
  return (
    <Suspense fallback={<div className="mx-auto h-40 max-w-3xl animate-pulse rounded-lg bg-surface-2" aria-busy />}>
      <Shared params={params} />
    </Suspense>
  );
}

async function Shared({ params }: { params: PageProps<"/ask/[id]">["params"] }) {
  const { id } = await params;
  const stored = await load(id);
  if (!stored) notFound();
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <p className="text-xs uppercase tracking-wide text-faint">Shared answer</p>
      <h1 className="text-xl font-semibold tracking-tight">{stored.question}</h1>
      <AnswerView answer={stored.answer} />
      <Link href="/ask" className="inline-block text-sm text-accent hover:underline">Ask your own question</Link>
    </div>
  );
}
