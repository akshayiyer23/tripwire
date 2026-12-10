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
