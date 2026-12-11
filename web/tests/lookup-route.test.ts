// /api/lookup and /api/lookup/[id] with storage, Turnstile, Redis and the worker faked.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Redis } from "@/lib/agent/limits";
import { LOOKUPS_PER_DAY, LOOKUPS_PER_IP_PER_DAY } from "@/lib/lookup/limits";

type Row = Record<string, unknown> & { id: string; status: string; created_at: string; updated_at: string };
const db = vi.hoisted(() => ({ rows: new Map<string, Row>(), sent: [] as string[], worker: "accepted" as string, human: true }));
const kv = vi.hoisted(() => new Map<string, number | string>());

vi.mock("@/lib/lookup/store", () => ({
  lookupHash: (c: string, d?: string | null) => `${c.toLowerCase()}|${d ?? ""}`,
  findLookup: async (h: string) => [...db.rows.values()].find((r) => r.query_hash === h && r.status !== "failed") ?? null,
  createLookup: async (company: string, domain: string | null, hash: string, mode: string) => {
    const now = new Date().toISOString();
    const row: Row = { id: `id${db.rows.size + 1}xx`, query: company, domain, query_hash: hash, mode, status: mode === "daily" ? "daily" : "queued", progress: [], result: null, error: null, cost_usd: null, created_at: now, updated_at: now };
    db.rows.set(row.id, row);
    return row;
  },
  getLookup: async (id: string) => db.rows.get(id) ?? null,
  failLookup: async (id: string, why: string) => void Object.assign(db.rows.get(id)!, { status: "failed", error: why }),
  sendToWorker: async (row: { id: string }) => (db.sent.push(row.id), db.worker),
}));
vi.mock("@/lib/lookup/turnstile", async (orig) => ({
  ...(await orig<typeof import("@/lib/lookup/turnstile")>()),
  verifyTurnstile: async () => db.human,
}));
vi.mock("@/lib/agent/limits", async (orig) => ({ ...(await orig<typeof import("@/lib/agent/limits")>()), upstash: () => fakeRedis() }));

function fakeRedis(): Redis {
  return async (cmds) =>
    cmds.map(([op, key, arg, nx]) => {
      const k = String(key);
      const n = Number(kv.get(k) ?? 0);
      if (op === "INCR") return kv.set(k, n + 1).get(k);
      if (op === "DECR") return kv.set(k, n - 1).get(k);
      if (op === "INCRBY") return kv.set(k, n + Number(arg)).get(k);
      if (op === "GET") return kv.has(k) ? String(kv.get(k)) : null;
      if (op === "SET" && nx === "NX") return kv.has(k) ? null : (kv.set(k, String(arg)), "OK");
      return 1;
    });
}

async function start(company: string, ip = "1.1.1.1", extra: object = {}) {
  const { POST } = await import("@/app/api/lookup/route");
  const r = await POST(new Request("http://x/api/lookup", { method: "POST", headers: { "x-forwarded-for": ip }, body: JSON.stringify({ company, token: "t", ...extra }) }));
  return { status: r.status, body: await r.json() };
}

async function poll(id: string) {
  const { GET } = await import("@/app/api/lookup/[id]/route");
  const r = await GET(new Request(`http://x/api/lookup/${id}`), { params: Promise.resolve({ id }) });
  return { status: r.status, body: await r.json() };
}

beforeEach(() => {
  process.env.IP_HASH_SALT = "salt";
  delete process.env.LOOKUP_MODE;
  db.rows.clear();
  db.sent.length = 0;
  db.worker = "accepted";
  db.human = true;
  kv.clear();
});
afterEach(() => vi.useRealTimers());

describe("POST /api/lookup", () => {
  it("refuses bad input", async () => {
    expect((await start("x")).status).toBe(400);
    expect((await start("Acme Realty", "1.1.1.1", { domain: "not a domain!" })).status).toBe(400);
    expect((await start("Acme Realty", "1.1.1.1", { domain: "https://www.acme.com/about" })).status).toBe(200); // normalized to acme.com
  });

  it("needs the Turnstile check for a new lookup", async () => {
    db.human = false;
    expect((await start("Acme Realty")).status).toBe(403);
    expect(db.rows.size).toBe(0);
  });

  it("creates the lookup and hands it to the worker", async () => {
    const r = await start("Acme Realty");
    expect(r.body).toMatchObject({ status: "queued", cached: false });
    expect(db.sent).toEqual([r.body.id]);
  });

  it("a firm already looked up comes back at once: no check, no count, no worker", async () => {
    const first = await start("Acme Realty");
    Object.assign(db.rows.get(first.body.id)!, { status: "done" });
    db.human = false;
    db.sent.length = 0;
    const again = await start("acme realty", "9.9.9.9");
    expect(again.body).toEqual({ id: first.body.id, status: "done", cached: true });
    expect(db.sent).toEqual([]);
  });

  it("3 new lookups per visitor a day, 10 overall", async () => {
    for (let i = 0; i < LOOKUPS_PER_IP_PER_DAY; i++) expect((await start(`Firm Number ${i}`)).status).toBe(200);
    expect((await start("One More Firm")).body.error).toMatch(/3 live lookups/);
    for (let i = LOOKUPS_PER_IP_PER_DAY; i < LOOKUPS_PER_DAY; i++) expect((await start(`Firm Number ${i}`, `10.0.0.${i}`)).status).toBe(200);
    expect((await start("Eleventh Firm", "10.9.9.9")).body.error).toMatch(/today's limit for everyone/);
  });

  it("in daily mode it queues for the next run and never calls the worker", async () => {
    process.env.LOOKUP_MODE = "daily";
    const r = await start("Acme Realty");
    expect(r.body.status).toBe("daily");
    expect(db.sent).toEqual([]);
  });
});

describe("GET /api/lookup/[id]", () => {
  it("re-sends a queued lookup to a sleeping worker, at most every 10 seconds, and says it's waking", async () => {
    db.worker = "asleep";
    const { body } = await start("Acme Realty");
    db.rows.get(body.id)!.created_at = new Date(Date.now() - 6_000).toISOString();
    const p1 = await poll(body.id);
    const p2 = await poll(body.id);
    expect(p1.body).toMatchObject({ status: "queued", waking: true });
    expect(p2.body.status).toBe("queued");
    expect(db.sent.length).toBe(2); // the start, then one kick (the second poll was within 10 s)
  });

  it("fails a lookup the worker never started, or one that stalled", async () => {
    const { body } = await start("Acme Realty");
    db.rows.get(body.id)!.created_at = new Date(Date.now() - 5 * 60_000).toISOString();
    expect((await poll(body.id)).body).toMatchObject({ status: "failed", error: expect.stringMatching(/didn't start/) });
    const b = await start("Other Realty", "2.2.2.2");
    Object.assign(db.rows.get(b.body.id)!, { status: "running", updated_at: new Date(Date.now() - 6 * 60_000).toISOString() });
    expect((await poll(b.body.id)).body).toMatchObject({ status: "failed", error: expect.stringMatching(/stopped part way/) });
  });

  it("charges a finished lookup's Claude cost once, however often it's polled", async () => {
    const { body } = await start("Acme Realty");
    Object.assign(db.rows.get(body.id)!, { status: "done", cost_usd: 0.004, result: { verdict: "WATCH" } });
    await poll(body.id);
    await poll(body.id);
    const spent = [...kv.entries()].find(([k]) => k.startsWith("lookup:usd:"))?.[1];
    expect(Number(spent)).toBe(4000);
  });

  it("404s an unknown id", async () => expect((await poll("nope-nope")).status).toBe(404));
});

describe("Turnstile", () => {
  it("passes only on a successful check, and fails closed", async () => {
    const { verifyTurnstile } = await vi.importActual<typeof import("@/lib/lookup/turnstile")>("@/lib/lookup/turnstile");
    const real = globalThis.fetch;
    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify({ success: true }))) as typeof fetch;
    expect(await verifyTurnstile("tok", "1.1.1.1", "secret")).toBe(true);
    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify({ success: false }))) as typeof fetch;
    expect(await verifyTurnstile("tok", "1.1.1.1", "secret")).toBe(false);
    globalThis.fetch = vi.fn(async () => { throw new Error("down"); }) as typeof fetch;
    expect(await verifyTurnstile("tok", "1.1.1.1", "secret")).toBe(false);
    expect(await verifyTurnstile("tok", "1.1.1.1", "")).toBe(false); // no secret set: nobody passes
    globalThis.fetch = real;
  });
});
