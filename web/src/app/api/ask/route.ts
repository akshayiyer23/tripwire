// POST /api/ask  {question}  ->  a stream of JSON lines:
//   {"type":"step","label":"Reading Prologis"}        while the agent works
//   {"type":"answer","id":"…","answer":{…}}           the checked answer (id = share link)
//   {"type":"error","message":"…"}                    limits, bad input, or a failure
// Order of checks: input, answer cache (free, doesn't count), per-IP daily limit, global daily
// budget, then the agent. Only an HMAC of the IP is stored.
import { AGENT_VERSION, anthropic, runAgent } from "@/lib/agent/agent";
import { admit, clientIp, ipHash, refund, spend, upstash } from "@/lib/agent/limits";
import { cachedAnswer, logQuestion, questionHash, saveAnswer } from "@/lib/agent/store";
import { getAgentDataset } from "@/lib/data";
import { recentLookups } from "@/lib/lookup/store";

export const maxDuration = 60;

const MESSAGES = {
  ip: "That's the daily limit of 15 questions. Come back tomorrow, or browse the dashboard meanwhile.",
  budget: "Ask has used today's budget and is resting until tomorrow (UTC). The dashboard has everything it would look at.",
  input: "Ask a question between 3 and 500 characters.",
  failed: "Something went wrong answering that. Try again in a minute.",
};

export async function POST(request: Request) {
  const started = Date.now();
  let question = "";
  try {
    const body = (await request.json()) as { question?: unknown };
    question = typeof body.question === "string" ? body.question.replace(/\s+/g, " ").trim() : "";
  } catch {}
  if (question.length < 3 || question.length > 500) return Response.json({ type: "error", message: MESSAGES.input }, { status: 400 });

  const ip = ipHash(clientIp(request.headers));
  // recent live lookups too, so the agent can answer about a firm someone looked up this week
  const [published, lookups] = await Promise.all([getAgentDataset(), recentLookups().catch(() => [])]);
  const data = { ...published, lookups: lookups.flatMap((l) => (l.result ? [{ id: l.id, query: l.query, created_at: l.created_at, result: l.result }] : [])) };
  const newestLookup = data.lookups.reduce((m, l) => (l.created_at > m ? `${l.created_at}|${l.id}` : m), "");
  const hash = questionHash(question, `${data.publishId}|${AGENT_VERSION}|${newestLookup}`);
  const encoder = new TextEncoder();

  const stream = new ReadableStream({
    async start(controller) {
      const send = (event: object) => controller.enqueue(encoder.encode(JSON.stringify(event) + "\n"));
      const log = (outcome: string, extra: Partial<Parameters<typeof logQuestion>[0]> = {}) =>
        logQuestion({ ip_hash: ip, question, tools: [], latency_ms: Date.now() - started, cost_usd: 0, input_tokens: 0, output_tokens: 0, cached: false, outcome, ...extra });
      const redis = upstash();
      let admitted = false;
      try {
        const hit = await cachedAnswer(hash);
        if (hit) {
          send({ type: "answer", id: hit.id, answer: hit.answer, cached: true });
          await log(hit.answer.kind, { cached: true });
          return;
        }
        const gate = await admit(redis, ip);
        if (!gate.ok) {
          send({ type: "error", message: MESSAGES[gate.reason] });
          await log("limited");
          return;
        }
        admitted = true;
        const result = await runAgent(question, data, anthropic(), (s) => send({ type: "step", label: s.label }));
        await spend(redis, result.costUsd);
        const id = await saveAnswer(question, hash, data.publishId, result.answer);
        send({ type: "answer", id, answer: result.answer });
        await log(result.answer.kind, {
          tools: result.tools, cost_usd: result.costUsd, input_tokens: result.inputTokens, output_tokens: result.outputTokens,
        });
      } catch (e) {
        console.error("ask failed:", e instanceof Error ? e.message : e);
        if (admitted) await refund(redis, ip).catch(() => {});
        send({ type: "error", message: MESSAGES.failed });
        await log("error").catch(() => {});
      } finally {
        controller.close();
      }
    },
  });
  return new Response(stream, { headers: { "Content-Type": "application/x-ndjson; charset=utf-8", "Cache-Control": "no-store" } });
}
