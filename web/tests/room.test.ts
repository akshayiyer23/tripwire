import { randomBytes, scryptSync } from "node:crypto";

import { NextRequest } from "next/server";
import { beforeEach, describe, expect, it } from "vitest";

import type { Redis } from "@/lib/agent/limits";
import { FAILS_PER_IP_PER_HOUR, locked, makeSession, passcodeOk, recordFailure, sessionOk, slugOk } from "@/lib/room/auth";
import { proxy } from "@/proxy";

function hashOf(pass: string) {
  const salt = randomBytes(16);
  return `scrypt:16384:8:1:${salt.toString("base64url")}:${scryptSync(pass, salt, 32, { N: 16384, r: 8, p: 1 }).toString("base64url")}`;
}

beforeEach(() => {
  process.env.ROOM_SLUG = "abcDEF123xyz";
  process.env.ROOM_SESSION_SECRET = "s".repeat(40);
});

describe("room gate", () => {
  it("checks the passcode against its scrypt hash, never storing it", () => {
    const stored = hashOf("correct horse battery");
    expect(passcodeOk("correct horse battery", stored)).toBe(true);
    expect(passcodeOk("correct horse batter", stored)).toBe(false);
    expect(stored).not.toContain("horse");
    expect(passcodeOk("anything", "")).toBe(false); // no hash set: nobody gets in
  });

  it("signs sessions, and rejects tampered, expired or re-keyed ones", () => {
    const t = makeSession(Date.now());
    expect(sessionOk(t)).toBe(true);
    expect(sessionOk(t.replace(/^\d/, "9"))).toBe(false);
    expect(sessionOk(t, Date.now() + 13 * 3_600_000)).toBe(false); // 12-hour session
    process.env.ROOM_SESSION_SECRET = "t".repeat(40);
    expect(sessionOk(t)).toBe(false); // changing the secret signs everyone out
    expect(sessionOk(undefined)).toBe(false);
  });

  it("only the configured slug is the room", () => {
    expect(slugOk("abcDEF123xyz")).toBe(true);
    expect(slugOk("abcDEF123xy")).toBe(false);
    process.env.ROOM_SLUG = "";
    expect(slugOk("")).toBe(false); // no slug set: no room
  });

  it("locks an IP after 5 wrong passcodes in an hour", async () => {
    const kv = new Map<string, number>();
    const redis: Redis = async (cmds) =>
      cmds.map(([op, k]) => (op === "INCR" ? kv.set(String(k), (kv.get(String(k)) ?? 0) + 1).get(String(k)) : op === "GET" ? (kv.has(String(k)) ? String(kv.get(String(k))) : null) : 1));
    for (let i = 0; i < FAILS_PER_IP_PER_HOUR; i++) {
      expect(await locked(redis, "ip-a")).toBe(false);
      await recordFailure(redis, "ip-a");
    }
    expect(await locked(redis, "ip-a")).toBe(true);
    expect(await locked(redis, "ip-b")).toBe(false);
  });

  it("the proxy 404s any other room URL before rendering", () => {
    const res = (path: string) => proxy(new NextRequest(`https://x${path}`));
    expect(res("/room/guess").status).toBe(404);
    expect(res("/room").status).toBe(404);
    const ok = res("/room/abcDEF123xyz");
    expect(ok.status).toBe(200);
    expect(ok.headers.get("x-robots-tag")).toBe("noindex, nofollow");
  });
});
