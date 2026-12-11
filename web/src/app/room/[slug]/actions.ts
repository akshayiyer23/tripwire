"use server";

import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";

import { clientIp, ipHash, upstash } from "@/lib/agent/limits";
import { COOKIE, SESSION_HOURS, locked, makeSession, passcodeOk, recordFailure, slugOk } from "@/lib/room/auth";

export type GateState = { error?: string };

export async function signIn(_prev: GateState, form: FormData): Promise<GateState> {
  const slug = String(form.get("slug") ?? "");
  const passcode = String(form.get("passcode") ?? "");
  if (!slugOk(slug)) return { error: "Not found." };
  const redis = upstash();
  const ip = ipHash(clientIp(await headers()));
  if (await locked(redis, ip)) return { error: "Too many attempts. Try again in an hour." };
  if (!passcodeOk(passcode)) {
    await recordFailure(redis, ip);
    return { error: "That passcode isn't right." };
  }
  (await cookies()).set(COOKIE, makeSession(), {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "strict",
    path: "/",
    maxAge: SESSION_HOURS * 3_600,
  });
  redirect(`/room/${slug}`);
}

export async function signOut(form: FormData): Promise<void> {
  (await cookies()).delete(COOKIE);
  const slug = String(form.get("slug") ?? "");
  redirect(slugOk(slug) ? `/room/${slug}` : "/");
}
