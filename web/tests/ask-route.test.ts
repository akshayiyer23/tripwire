// The /api/ask route with its edges faked: no model, no Supabase, no Redis.
import { beforeEach, describe, expect, it, vi } from "vitest";

import { QUESTIONS_PER_IP_PER_DAY, admit, ipHash, spend, type Redis } from "@/lib/agent/limits";

import { data } from "./fixture";

const store = vi.hoisted(() => ({ cache: new Map<string, { id: string; question: string; answer: unknown; created_at: string }>(), logs: [] as Record<string, unknown>[] }));
const redisState = vi.hoisted(() => ({ kv: new Map<string, number>() }));

vi.mock("@/lib/data", () => ({ getAgentDataset: async () => data }));
vi.mock("@/lib/agent/store", () => ({
  questionHash: (q: string, p: string) => `${p}|${q.toLowerCase()}`,
  cachedAnswer: async (h: string) => store.cache.get(h) ?? null,
  saveAnswer: async (q: string, h: string, _p: string, answer: unknown) => {
    store.cache.set(h, { id: "abc123", question: q, answer, created_at: "now" });
    return "abc123";
  },
  logQuestion: async (row: Record<string, unknown>) => void store.logs.push(row),
}));
vi.mock("@/lib/agent/limits", async (orig) => {
  const real = await orig<typeof import("@/lib/agent/limits")>();
  return { ...real, upstash: () => fakeRedis() };
});
vi.mock("@/lib/agent/agent", async (orig) => {
  const real = await orig<typeof import("@/lib/agent/agent")>();
  return {
    ...real,
    anthropic: () => ({
      messages: {
        create: async () => ({
          content: [{ type: "tool_use", id: "t1", name: "answer", input: { kind: "refused", summary: "I only answer questions about tracked firms.", facts: [], firm_ids: [] } }],
          stop_reason: "tool_use",
          usage: { input_tokens: 1000, output_tokens: 100 },
        }),
      },
    }),
  };
});

function fakeRedis(): Redis {
  const kv = redisState.kv;
  return async (cmds) =>
    cmds.map(([op, key, arg]) => {
      const k = String(key);
      if (op === "INCR") return kv.set(k, (kv.get(k) ?? 0) + 1).get(k);
      if (op === "DECR") return kv.set(k, (kv.get(k) ?? 0) - 1).get(k);
      if (op === "INCRBY") return kv.set(k, (kv.get(k) ?? 0) + Number(arg)).get(k);
      if (op === "GET") return kv.has(k) ? String(kv.get(k)) : null;
      return 1;
    });
}

async function ask(question: string, ip = "1.2.3.4") {
  const { POST } = await import("@/app/api/ask/route");
  const res = await POST(new Request("http://x/api/ask", { method: "POST", headers: { "x-forwarded-for": ip }, body: JSON.stringify({ question }) }));
  const text = await res.text();
  return { status: res.status, events: text.trim().split("\n").filter(Boolean).map((l) => JSON.parse(l)) };
}

beforeEach(() => {
  process.env.IP_HASH_SALT = "test-salt";
  store.cache.clear();
  store.logs.length = 0;
  redisState.kv.clear();
});

describe("POST /api/ask", () => {
  it("rejects empty or huge questions", async () => {
    expect((await ask("hi")).status).toBe(400);
    expect((await ask("x".repeat(501))).status).toBe(400);
  });

  it("answers, stores the answer, and logs only a hash of the IP", async () => {
    const r = await ask("Write me a poem");
    expect(r.events.at(-1)).toMatchObject({ type: "answer", id: "abc123", answer: { kind: "refused" } });
    expect(store.logs[0]).toMatchObject({ outcome: "refused", cached: false });
    expect(JSON.stringify(store.logs)).not.toContain("1.2.3.4");
    expect(store.logs[0].ip_hash).toBe(ipHash("1.2.3.4", "test-salt"));
  });

  it("answers a repeated question from the cache without counting it", async () => {
    await ask("Write me a poem");
    const before = [...redisState.kv.values()].reduce((a, b) => a + b, 0);
    const r = await ask("write me a poem");
    expect(r.events[0]).toMatchObject({ type: "answer", cached: true });
    expect([...redisState.kv.values()].reduce((a, b) => a + b, 0)).toBe(before);
  });

  it("a cached answer is keyed to the agent version, so a changed agent answers afresh", async () => {
    const { AGENT_VERSION } = await import("@/lib/agent/agent");
    await ask("Write me a poem");
    expect([...store.cache.keys()][0]).toContain(AGENT_VERSION);
  });

  it("stops at 15 questions per IP per day", async () => {
    for (let i = 0; i < QUESTIONS_PER_IP_PER_DAY; i++) expect((await ask(`question number ${i}`)).events.at(-1).type).toBe("answer");
    expect((await ask("one more question")).events[0]).toMatchObject({ type: "error", message: expect.stringMatching(/15 questions/) });
    expect((await ask("another visitor", "5.6.7.8")).events.at(-1).type).toBe("answer");
  });

  it("closes for everyone when the day's budget is spent, without using up questions", async () => {
    const redis = fakeRedis();
    await spend(redis, 0.25);
    const r = await ask("Any question at all");
    expect(r.events[0]).toMatchObject({ type: "error", message: expect.stringMatching(/budget/) });
    expect(await admit(redis, ipHash("1.2.3.4", "test-salt"))).toEqual({ ok: false, reason: "budget" });
    expect([...redisState.kv.entries()].filter(([k]) => k.startsWith("ask:ip:")).every(([, v]) => v === 0)).toBe(true);
  });
});
