// POST /api/lookup {company, domain?, token} -> {id, status}
// A firm looked up in the last 7 days (or one in progress) comes back at once, free and without a
// check. A new lookup needs Turnstile, then the limits (3 per visitor and 10 overall a day, $0.05 of
// Claude a day), then goes to the Render worker, or, when LOOKUP_MODE=daily, to the next daily run.
import { clientIp, ipHash, upstash } from "@/lib/agent/limits";
import { admitLookup } from "@/lib/lookup/limits";
import { createLookup, findLookup, lookupHash, sendToWorker } from "@/lib/lookup/store";
import { verifyTurnstile } from "@/lib/lookup/turnstile";

const NAME = /^[\p{L}\p{N} .,&'()\/-]{2,120}$/u;
const DOMAIN = /^[a-z0-9.-]{3,120}$/;
const MESSAGES = {
  input: "Enter a company name (and, if you know it, its website like example.com).",
  human: "The check that you're a person didn't pass. Try again.",
  ip: "That's 3 live lookups today, the daily limit. Firms looked up by anyone in the last week still show instantly.",
  day: "Live lookups are at today's limit for everyone. Try again tomorrow (UTC).",
  budget: "Live lookups are at today's budget. Try again tomorrow (UTC).",
};

export async function POST(request: Request) {
  let body: { company?: unknown; domain?: unknown; token?: unknown } = {};
  try {
    body = await request.json();
  } catch {}
  const company = typeof body.company === "string" ? body.company.replace(/\s+/g, " ").trim() : "";
  const domain = typeof body.domain === "string" && body.domain.trim() ? body.domain.trim().toLowerCase().replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/\/.*$/, "") : null;
  if (!NAME.test(company) || (domain && !DOMAIN.test(domain))) return Response.json({ error: MESSAGES.input }, { status: 400 });

  const hash = lookupHash(company, domain);
  const existing = await findLookup(hash);
  if (existing) return Response.json({ id: existing.id, status: existing.status, cached: existing.status === "done" });

  const rawIp = clientIp(request.headers);
  if (!(await verifyTurnstile(typeof body.token === "string" ? body.token : "", rawIp))) return Response.json({ error: MESSAGES.human }, { status: 403 });
  const gate = await admitLookup(upstash(), ipHash(rawIp));
  if (!gate.ok) return Response.json({ error: MESSAGES[gate.reason] }, { status: 429 });

  const mode = process.env.LOOKUP_MODE === "daily" ? "daily" : "live";
  const row = await createLookup(company, domain, hash, mode);
  if (mode === "live") await sendToWorker(row); // wakes a sleeping worker; the status poll re-sends
  return Response.json({ id: row.id, status: row.status, cached: false });
}
