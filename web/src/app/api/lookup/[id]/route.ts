// GET /api/lookup/[id] -> status, steps and (when done) the result. Polled every 2 s by the page.
// While a lookup is queued it re-sends it to the worker (a free instance sleeps when idle and takes
// ~30-60 s to wake); one that never starts, or stops mid-way (the instance restarted), is failed.
import { upstash } from "@/lib/agent/limits";
import { chargeLookup, mayKick } from "@/lib/lookup/limits";
import { failLookup, getLookup, sendToWorker } from "@/lib/lookup/store";

const NEVER_STARTED_MS = 4 * 60_000;
const STALLED_MS = 5 * 60_000;

export async function GET(_request: Request, { params }: RouteContext<"/api/lookup/[id]">) {
  const { id } = await params;
  let row = await getLookup(id);
  if (!row) return Response.json({ error: "Not found" }, { status: 404 });
  const now = Date.now();
  const age = now - Date.parse(row.created_at);
  const redis = upstash();

  if (row.status === "queued") {
    if (age > NEVER_STARTED_MS) {
      await failLookup(row.id, "the lookup worker didn't start in time");
      row = { ...row, status: "failed", error: "the lookup worker didn't start in time" };
    } else if (await mayKick(redis, row.id)) {
      await sendToWorker(row, 5_000);
    }
  } else if (row.status === "running" && now - Date.parse(row.updated_at) > STALLED_MS) {
    await failLookup(row.id, "the lookup stopped part way (the worker restarted)");
    row = { ...row, status: "failed", error: "the lookup stopped part way (the worker restarted)" };
  } else if (row.status === "done" && row.cost_usd) {
    await chargeLookup(redis, row.id, row.cost_usd);
  }

  return Response.json(
    {
      id: row.id, query: row.query, status: row.status, mode: row.mode, progress: row.progress ?? [], result: row.result,
      error: row.status === "failed" ? row.error : null, waking: row.status === "queued" && age > 4_000, created_at: row.created_at,
    },
    { headers: { "Cache-Control": "no-store" } },
  );
}
