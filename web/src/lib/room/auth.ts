// The private room's gate: an unlisted URL slug, a passcode checked against a scrypt hash, a
// signed httpOnly session cookie, and rate-limited attempts. All secrets come from the
// environment (ROOM_SLUG, ROOM_PASSCODE_HASH, ROOM_SESSION_SECRET); nothing here names the room.
import "server-only";

import { createHmac, scryptSync, timingSafeEqual } from "node:crypto";

import type { Redis } from "../agent/limits";

export const COOKIE = "tw_room";
export const SESSION_HOURS = 12;
export const FAILS_PER_IP_PER_HOUR = 5;
export const FAILS_PER_DAY = 100; // across everyone: stops a slow spread-out guesser

export function slugOk(slug: string): boolean {
  const want = process.env.ROOM_SLUG ?? "";
  return want.length >= 8 && same(slug, want);
}

function same(a: string, b: string): boolean {
  const x = Buffer.from(a);
  const y = Buffer.from(b);
  return x.length === y.length && timingSafeEqual(x, y);
}

/** ROOM_PASSCODE_HASH = scrypt:N:r:p:salt:hash (from web/scripts/room-secrets.mjs). */
export function passcodeOk(passcode: string, stored = process.env.ROOM_PASSCODE_HASH ?? ""): boolean {
  const [kind, n, r, p, salt, hash] = stored.split(":");
  if (kind !== "scrypt" || !salt || !hash || passcode.length > 200) return false;
  const want = Buffer.from(hash, "base64url");
  const got = scryptSync(passcode.normalize("NFKC"), Buffer.from(salt, "base64url"), want.length, {
    N: Number(n), r: Number(r), p: Number(p),
  });
  return got.length === want.length && timingSafeEqual(got, want);
}

function secret(): string {
  const s = process.env.ROOM_SESSION_SECRET ?? "";
  if (s.length < 32) throw new Error("ROOM_SESSION_SECRET must be set (32+ characters)");
  return s;
}

/** A session token: its expiry, signed. Changing ROOM_SESSION_SECRET signs everyone out. */
export function makeSession(now = Date.now()): string {
  const exp = String(now + SESSION_HOURS * 3_600_000);
  return `${exp}.${createHmac("sha256", secret()).update(`room|${exp}`).digest("base64url")}`;
}

export function sessionOk(token: string | undefined, now = Date.now()): boolean {
  if (!token) return false;
  const [exp, sig] = token.split(".");
  if (!exp || !sig || Number(exp) < now) return false;
  return same(sig, createHmac("sha256", secret()).update(`room|${exp}`).digest("base64url"));
}

const hour = (now: Date) => now.toISOString().slice(0, 13);
const day = (now: Date) => now.toISOString().slice(0, 10);

/** Before checking a passcode: is this visitor (or everyone) out of attempts? */
export async function locked(redis: Redis, ip: string, now = new Date()): Promise<boolean> {
  const [mine, all] = (await redis([["GET", `room:fail:${ip}:${hour(now)}`], ["GET", `room:fail:${day(now)}`]])) as (string | null)[];
  return Number(mine ?? 0) >= FAILS_PER_IP_PER_HOUR || Number(all ?? 0) >= FAILS_PER_DAY;
}

export async function recordFailure(redis: Redis, ip: string, now = new Date()): Promise<void> {
  const a = `room:fail:${ip}:${hour(now)}`;
  const b = `room:fail:${day(now)}`;
  await redis([["INCR", a], ["EXPIRE", a, 3_600], ["INCR", b], ["EXPIRE", b, 86_400]]);
}
