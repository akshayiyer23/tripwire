// POST /api/room/ask: the room's Ask box. Same agent, limits and budget as /api/ask, but it needs
// the room's session cookie, it only sees the room's 25 firms, and its answers are never cached
// or stored for sharing (a question asked in the room may itself be private). The agent still sees
// public data only: buyer titles and drafts never go to the model.
import { cookies } from "next/headers";

import { anthropic, runAgent } from "@/lib/agent/agent";
import { admit, clientIp, ipHash, refund, spend, upstash } from "@/lib/agent/limits";
import { logQuestion } from "@/lib/agent/store";
import { getAgentDataset } from "@/lib/data";
import { COOKIE, sessionOk } from "@/lib/room/auth";
import { roomFirmIds } from "@/lib/room/data";

export const maxDuration = 60;

export async function POST(request: Request) {
  if (!sessionOk((await cookies()).get(COOKIE)?.value)) return Response.json({ type: "error", message: "Not signed in." }, { status: 401 });
  const started = Date.now();
  let question = "";
  try {
    const body = (await request.json()) as { question?: unknown };
    question = typeof body.question === "string" ? body.question.replace(/\s+/g, " ").trim() : "";
  } catch {}
  if (question.length < 3 || question.length > 500) return Response.json({ type: "error", message: "Ask a question between 3 and 500 characters." }, { status: 400 });

  const ip = ipHash(clientIp(request.headers));
  const [all, ids] = await Promise.all([getAgentDataset(), roomFirmIds()]);
  const keep = new Set(ids);
  const data = { ...all, firms: all.firms.filter((f) => keep.has(f.id)), signals: all.signals.filter((s) => keep.has(s.firm_id)), changes: all.changes.filter((c) => c.firm_id && keep.has(c.firm_id)) };
  const encoder = new TextEncoder();

  const stream = new ReadableStream({
    async start(controller) {
      const send = (event: object) => controller.enqueue(encoder.encode(JSON.stringify(event) + "\n"));
      const log = (outcome: string, extra: Partial<Parameters<typeof logQuestion>[0]> = {}) =>
        logQuestion({ ip_hash: ip, question, tools: [], latency_ms: Date.now() - started, cost_usd: 0, input_tokens: 0, output_tokens: 0, cached: false, outcome: `room:${outcome}`, ...extra });
      const redis = upstash();
      let admitted = false;
      try {
        const gate = await admit(redis, ip);
        if (!gate.ok) {
          send({ type: "error", message: gate.reason === "ip" ? "That's today's limit of 15 questions." : "Ask has used today's budget and is resting until tomorrow (UTC)." });
          await log("limited");
          return;
        }
        admitted = true;
        const result = await runAgent(question, data, anthropic(), (s) => send({ type: "step", label: s.label }));
        await spend(redis, result.costUsd);
        send({ type: "answer", answer: result.answer });
        await log(result.answer.kind, { tools: result.tools, cost_usd: result.costUsd, input_tokens: result.inputTokens, output_tokens: result.outputTokens });
      } catch (e) {
        console.error("room ask failed:", e instanceof Error ? e.message : e);
        if (admitted) await refund(redis, ip).catch(() => {});
        send({ type: "error", message: "Something went wrong answering that. Try again in a minute." });
        await log("error").catch(() => {});
      } finally {
        controller.close();
      }
    },
  });
  return new Response(stream, { headers: { "Content-Type": "application/x-ndjson; charset=utf-8", "Cache-Control": "no-store" } });
}
