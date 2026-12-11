# tripwire web

The public site: landing page, dashboard, firm pages, how it works, and health. Next.js (App
Router, Cache Components) with Tailwind, reading Supabase with the read-only publishable key.

## Run it locally

```bash
cd web
npm install
cp ../.env.example .env.local   # then fill in the three values below
npm run dev                     # http://localhost:3000
```

`.env.local` (gitignored):

| Variable | What it is |
|---|---|
| `NEXT_PUBLIC_SUPABASE_URL` | the Supabase project URL (`https://<ref>.supabase.co`) |
| `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | the publishable key (`sb_publishable_...`); RLS keeps it read-only |
| `REVALIDATE_SECRET` | a long random string; the daily run sends it to `POST /api/revalidate` after publishing |

## How the data stays fresh

Pages are prerendered and cached for an hour (tag `site`). After the daily `tripwire publish`, CI
calls `/api/revalidate` with the secret, so the site updates within a minute instead of an hour.
The browser never queries Supabase for these pages; all reads happen on the server.

## The private room

`/room/<ROOM_SLUG>` shows the private config's top 25 with buyer titles (never names), draft
openers and follow-ups, send windows, the review queue, and an Ask box scoped to those firms. Any
other `/room/...` URL is a 404 before the app renders (`src/proxy.ts`). The data is read per request
with the secret key and is never cached or prerendered.

Make the values with `node web/scripts/room-secrets.mjs` (it asks for the passcode without showing
it and prints only a scrypt hash, a random slug and a random cookie secret). Server-only:

| Variable | What it is |
|---|---|
| `ROOM_SLUG` | the unlisted URL segment; unset means no room at all |
| `ROOM_PASSCODE_HASH` | `scrypt:N:r:p:salt:hash` of the passcode |
| `ROOM_SESSION_SECRET` | signs the 12-hour httpOnly session cookie; changing it signs everyone out |
| `ROOM_LABEL` | the room's title |

Wrong passcodes are limited to 5 per IP per hour and 100 a day overall (Upstash).

