// The room's data: the private schema (buyer titles, drafts, send windows, review queue), read
// with the secret key on every request and never cached, joined to the public firm rows.
// Only pages that already checked the session cookie call this.
import "server-only";

import { createClient } from "@supabase/supabase-js";

import type { Firm } from "../data-types";
import { projectUrl } from "../supabase-url";

export type RoomAccount = {
  firm: Firm;
  rank: number;
  buyer_title: string | null; // a title, never a name
  opener: string | null;
  follow_up: string | null;
  send_window: string | null;
};

export type ReviewItem = {
  candidate_key: string;
  name: string;
  firm_type: string | null;
  confidence: number | null;
  reason: string | null;
  evidence_url: string | null;
  max_offering: number | null;
  first_seen: string | null;
};

function privateDb() {
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!key) throw new Error("SUPABASE_SERVICE_ROLE_KEY must be set (server only)");
  return createClient(projectUrl(process.env.NEXT_PUBLIC_SUPABASE_URL), key, {
    auth: { persistSession: false },
    db: { schema: "private" },
    global: { fetch: (input, init) => fetch(input, { ...init, cache: "no-store" }) },
  });
}

export async function loadRoom(firms: Firm[]): Promise<{ accounts: RoomAccount[]; review: ReviewItem[] }> {
  const db = privateDb();
  const [a, q] = await Promise.all([
    db.from("room_accounts").select("firm_id, rank, buyer_title, opener, follow_up, send_window").order("rank"),
    db.from("review_queue").select("*").order("first_seen", { ascending: false }),
  ]);
  if (a.error) throw new Error(`room_accounts: ${a.error.message}`);
  if (q.error) throw new Error(`review_queue: ${q.error.message}`);
  const byId = new Map(firms.map((f) => [f.id, f]));
  const accounts = (a.data ?? [])
    .filter((r) => byId.has(r.firm_id))
    .map((r) => ({ ...r, firm: byId.get(r.firm_id)! }) as RoomAccount);
  return { accounts, review: (q.data ?? []) as ReviewItem[] };
}

/** The firm ids in the room's top 25 (what the room's Ask box is scoped to). */
export async function roomFirmIds(): Promise<string[]> {
  const { data, error } = await privateDb().from("room_accounts").select("firm_id");
  if (error) throw new Error(`room_accounts: ${error.message}`);
  return (data ?? []).map((r) => r.firm_id as string);
}
