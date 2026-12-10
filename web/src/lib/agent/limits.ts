// Daily limits in Upstash Redis (REST API, no client library): questions per IP and dollars spent
// across everyone. Keys carry the UTC day and expire after two days, so nothing piles up.
import { createHmac } from "node:crypto";

export const QUESTIONS_PER_IP_PER_DAY = 15;
export const USD_PER_DAY = 0.25;
const MICRO = 1e6; // spend is counted in micro-dollars (Redis integers)
const TTL = 2 * 86_400;

export type Redis = (commands: (string | number)[][]) => Promise<unknown[]>;

export function upstash(url = process.env.UPSTASH_REDIS_REST_URL, token = process.env.UPSTASH_REDIS_REST_TOKEN): Redis {
  if (!url || !token) throw new Error("UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN must be set");
  return async (commands) => {
    const r = await fetch(`${url.replace(/\/+$/, "")}/pipeline`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify(commands),
      cache: "no-store",
    });
    if (!r.ok) throw new Error(`Upstash ${r.status}`);
    const out = (await r.json()) as { result?: unknown; error?: string }[];
    const err = out.find((x) => x.error);
    if (err) throw new Error(`Upstash: ${err.error}`);
    return out.map((x) => x.result);
  };
}

/** The only trace of a visitor we keep: an HMAC of their IP (salted, so it can't be reversed). */
export function ipHash(ip: string, salt = process.env.IP_HASH_SALT): string {
  if (!salt) throw new Error("IP_HASH_SALT must be set");
  return createHmac("sha256", salt).update(ip).digest("hex").slice(0, 32);
}

export function clientIp(headers: Headers): string {
  return headers.get("x-forwarded-for")?.split(",")[0]?.trim() || headers.get("x-real-ip") || "unknown";
}

const day = (now = new Date()) => now.toISOString().slice(0, 10);

export type Gate = { ok: true } | { ok: false; reason: "ip" | "budget" };

/** Count this question against the visitor's day and check the global budget. */
export async function admit(redis: Redis, ip: string, now = new Date()): Promise<Gate> {
  const ipKey = `ask:ip:${ip}:${day(now)}`;
  const spendKey = `ask:usd:${day(now)}`;
  const [count, , spent] = (await redis([["INCR", ipKey], ["EXPIRE", ipKey, TTL], ["GET", spendKey]])) as [number, number, string | null];
  if (Number(spent ?? 0) >= USD_PER_DAY * MICRO) {
    await redis([["DECR", ipKey]]); // a closed day doesn't use up the visitor's questions
    return { ok: false, reason: "budget" };
  }
  if (count > QUESTIONS_PER_IP_PER_DAY) return { ok: false, reason: "ip" };
  return { ok: true };
}

export async function refund(redis: Redis, ip: string, now = new Date()): Promise<void> {
  await redis([["DECR", `ask:ip:${ip}:${day(now)}`]]);
}

export async function spend(redis: Redis, usd: number, now = new Date()): Promise<void> {
  const key = `ask:usd:${day(now)}`;
  await redis([["INCRBY", key, Math.ceil(usd * MICRO)], ["EXPIRE", key, TTL]]);
}
