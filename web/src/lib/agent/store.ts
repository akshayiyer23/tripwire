// Server-only storage for the agent, with the Supabase secret key: the answer cache (also the
// share links) and the agent log. The browser's publishable key can read neither (migration 0003).
import "server-only";

import { createHash, randomBytes } from "node:crypto";

import { createClient } from "@supabase/supabase-js";

import { projectUrl } from "../supabase-url";
import type { Answer } from "./answer";

function admin() {
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!key) throw new Error("SUPABASE_SERVICE_ROLE_KEY must be set (server only)");
  return createClient(projectUrl(process.env.NEXT_PUBLIC_SUPABASE_URL), key, { auth: { persistSession: false } });
}

/** Same question, same data, same agent -> same cache entry ("What's up at UDR?" == "what's up at
 *  udr"). `version` covers everything an answer depends on: the published data, the agent's prompt
 *  and tools, and the newest live lookup (a new lookup can answer a question that had no data). */
export function questionHash(question: string, version: string): string {
  const q = question.toLowerCase().replace(/[^a-z0-9$%]+/g, " ").trim();
  return createHash("sha256").update(`${version}|${q}`).digest("hex");
}

export type Stored = { id: string; question: string; answer: Answer; created_at: string };

export async function cachedAnswer(hash: string): Promise<Stored | null> {
  const { data, error } = await admin()
    .from("answers")
    .select("id, question, answer, created_at")
    .eq("question_hash", hash)
    .order("created_at", { ascending: false })
    .limit(1);
  if (error) throw new Error(`answers: ${error.message}`);
  return (data?.[0] as Stored) ?? null;
}

export async function saveAnswer(question: string, hash: string, publishId: string, answer: Answer): Promise<string> {
  const id = randomBytes(6).toString("base64url"); // short, unguessable share id
  const { error } = await admin().from("answers").insert({ id, question, question_hash: hash, publish_id: publishId, answer });
  if (error) throw new Error(`answers: ${error.message}`);
  return id;
}

export async function answerById(id: string): Promise<Stored | null> {
  if (!/^[A-Za-z0-9_-]{6,16}$/.test(id)) return null;
  const { data, error } = await admin().from("answers").select("id, question, answer, created_at").eq("id", id).limit(1);
  if (error) throw new Error(`answers: ${error.message}`);
  return (data?.[0] as Stored) ?? null;
}

export type LogRow = {
  ip_hash: string;
  question: string;
  tools: string[];
  latency_ms: number;
  cost_usd: number;
  input_tokens: number;
  output_tokens: number;
  cached: boolean;
  outcome: string;
};

export async function logQuestion(row: LogRow): Promise<void> {
  const { error } = await admin().from("agent_log").insert(row);
  if (error) console.error(`agent_log: ${error.message}`); // a log failure never fails the answer
}
