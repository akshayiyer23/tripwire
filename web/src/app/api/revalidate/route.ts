// Called by the daily CI run right after `tripwire publish`, so the site shows the new data now
// instead of when the hourly cache expires. Protected by a shared secret (REVALIDATE_SECRET).
import { revalidateTag } from "next/cache";
import { timingSafeEqual } from "node:crypto";

function same(a: string, b: string) {
  const x = Buffer.from(a);
  const y = Buffer.from(b);
  return x.length === y.length && timingSafeEqual(x, y);
}

export async function POST(request: Request) {
  const secret = process.env.REVALIDATE_SECRET ?? "";
  const given = request.headers.get("x-revalidate-secret") ?? "";
  if (!secret || !same(given, secret)) {
    return Response.json({ ok: false }, { status: 401 });
  }
  revalidateTag("site", "max");
  return Response.json({ ok: true, revalidated: "site" });
}
