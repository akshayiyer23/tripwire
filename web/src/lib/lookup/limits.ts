// Live lookup limits (Upstash): 3 per visitor a day, 10 a day across everyone, and $0.05 a day of
// Claude for lookups. A cached result never counts.
import type { Redis } from "../agent/limits";

export const LOOKUPS_PER_IP_PER_DAY = 3;
export const LOOKUPS_PER_DAY = 10;
export const LOOKUP_USD_PER_DAY = 0.05;
const MICRO = 1e6;
const TTL = 2 * 86_400;
const day = (now: Date) => now.toISOString().slice(0, 10);

export type LookupGate = { ok: true } | { ok: false; reason: "ip" | "day" | "budget" };

export async function admitLookup(redis: Redis, ip: string, now = new Date()): Promise<LookupGate> {
  const ipKey = `lookup:ip:${ip}:${day(now)}`;
  const allKey = `lookup:all:${day(now)}`;
  const [mine, , all, , spent] = (await redis([
    ["INCR", ipKey], ["EXPIRE", ipKey, TTL], ["INCR", allKey], ["EXPIRE", allKey, TTL], ["GET", `lookup:usd:${day(now)}`],
  ])) as [number, number, number, number, string | null];
  const refund = () => redis([["DECR", ipKey], ["DECR", allKey]]);
  if (Number(spent ?? 0) >= LOOKUP_USD_PER_DAY * MICRO) return (await refund(), { ok: false, reason: "budget" });
  if (mine > LOOKUPS_PER_IP_PER_DAY) return (await refund(), { ok: false, reason: "ip" });
  if (all > LOOKUPS_PER_DAY) return (await refund(), { ok: false, reason: "day" });
  return { ok: true };
}

/** Count a finished lookup's Claude cost once (the result is polled many times). */
export async function chargeLookup(redis: Redis, id: string, usd: number, now = new Date()): Promise<void> {
  const [first] = (await redis([["SET", `lookup:charged:${id}`, "1", "NX", "EX", TTL]])) as [string | null];
  if (first !== "OK") return;
  const key = `lookup:usd:${day(now)}`;
  await redis([["INCRBY", key, Math.ceil(usd * MICRO)], ["EXPIRE", key, TTL]]);
}

/** Wake / re-send to the worker at most every 10 seconds per lookup. */
export async function mayKick(redis: Redis, id: string): Promise<boolean> {
  const [r] = (await redis([["SET", `lookup:kick:${id}`, "1", "NX", "EX", 10]])) as [string | null];
  return r === "OK";
}
