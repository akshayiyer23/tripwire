// Only the real room URL reaches the app: any other /room/... is a plain 404 before rendering, so
// the room's address can't be probed. Room pages are never indexed or cached.
import { NextResponse, type NextRequest } from "next/server";

export function proxy(request: NextRequest) {
  const slug = request.nextUrl.pathname.split("/")[2] ?? "";
  const want = process.env.ROOM_SLUG ?? "";
  if (want.length < 8 || slug !== want) return new NextResponse("Not found", { status: 404 });
  const res = NextResponse.next();
  res.headers.set("X-Robots-Tag", "noindex, nofollow");
  res.headers.set("Cache-Control", "private, no-store");
  res.headers.set("Referrer-Policy", "no-referrer");
  return res;
}

export const config = { matcher: "/room/:path*" };
