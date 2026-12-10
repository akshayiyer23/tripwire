# Stage 10 plan: tripwire as a live product

Status: plan, awaiting approval. Replaces the old Stage 10 in ROADMAP.md.

## Decisions to confirm before building

1. **The public site runs on the example config.** The project rule is that the public repo and
   dashboard use the example config only. Today the example config has only 5 scored firms (pilot
   runs), so step 1 starts with one full example run locally (`tripwire run` + `discover`,
   about 30-45 min, under $0.50 of Haiku, no Apollo). The private config is published only to
   the passcode room.
2. **Public numbers are the example config's own numbers.** Coverage and run health come from
   the example config's runs. Its hiring coverage will be lower than the private config's 100%
   (no Clay or PredictLeads imports in CI), and the site shows the real figure. The backtest is
   re-run on the example config for the site. It may not come out at 2x, and the site says what
   it measures. The 40-label pairwise result comes from a private labeling round; the site shows
   it with that caveat and no firm names.
3. **Property types are approximate.** The agent's `property_types` filter is derived from each
   firm's 10-K property words, SIC code and fund names. It is labeled "approximate" in the tool
   description and on firm pages.
4. **The lookup worker needs the scoring database.** `tripwire lookup` scores with dbt against a
   local DuckDB. Each daily run uploads the example config's DuckDB (about 26 MB) to Supabase
   Storage (private bucket); the worker downloads it at start and once a day. Lookup logic is
   not rewritten: the worker shells out to `tripwire lookup --json`.
5. **Hosting caveat.** Vercel's free Hobby plan is for non-commercial use. A portfolio site
   fits; if the private room is used for a paid pilot, Vercel Pro ($20/month) is the compliant
   option.

## Architecture

```
GitHub Actions (weekday cron, example config)
  tripwire run -> discover -> dbt -> backtest -> publish ──► Supabase Postgres (public tables, RLS read-only)
                                                  └──────► Supabase Storage (private): duckdb snapshot
Local (private config only)
  tripwire publish --private ─────────────────────────────► Supabase private schema (not exposed by the API)

Vercel (Next.js App Router, TypeScript, Tailwind)
  /, /dashboard, /firm/[id], /how, /health ── static + ISR, publishable key, read-only
  /ask ── /api/agent (Claude Haiku tool use; tools read Supabase on the server)
  /room/[code] ── passcode -> httpOnly cookie -> server reads the private schema with the service role
  /api/lookup ── Turnstile check -> POST worker -> job id -> poll

Railway (FastAPI + Docker, uv)
  POST /jobs {company, domain} -> runs `tripwire lookup --json` -> progress + result to Supabase lookups
  GET /health
```

## Supabase schema (`supabase/migrations/0001_init.sql`)

Public schema (RLS on; anon: select only; writes only with the service role):

| Table | What it holds |
|---|---|
| `runs` | run id, config, started/finished, status, runtime, Claude $, HTTP calls |
| `firms` | id, display name, domain, HQ state, type, property types, score, display score, tier, rank, why-now, patterns, score breakdown, hiring volume, is_discovered, discovered_on, is_lender, updated_at |
| `signals` | id, firm_id, type, subtype, headline, amount, date, source_url, points, geography, location, role category |
| `daily_changes` | day, firm_id, change type, detail |
| `discovery_funnel` | run id, candidates by source, after dedupe, accepted, review, rejected, deferred |
| `backtest` | horizon, model rate, base rate, lift, 95% interval, n |
| `eval_summary` | metric, model, baseline, interval, caveats |
| `source_health` | run id, source, read, total, rate |
| `weights` | signal types, weights, half-lives (the taxonomy tab) |
| `lookups` | job id, query hash, status, progress steps, result json, created_at (7-day cache) |
| `answers` | id, question, answer json, created_at (shareable answer URLs) |
| `agent_log` | ts, ip hash, question, tools called, latency, cost (no raw IPs) |

Private schema (`private`, not exposed through the API, service role only): `room_accounts` (top 25
with buyer titles, never names, openers, follow-ups, send windows) and `review_queue` (discovered
firms in review, with reasons). A test fails if any public table or JSON has a person-name column.

## Agent

Claude Haiku with tool use in `/api/agent`. The model never writes SQL; each tool is a fixed,
parameterized Supabase query.

| Tool | Returns |
|---|---|
| `search_firms(name)` | matches |
| `get_firm(firm_id)` | signals, score breakdown, why-now, tier, patterns, hiring volume |
| `filter_firms({signal_types, role_categories, states, property_types, min_score, days, discovered_only, limit})` | list |
| `list_changes(days)` | new signals, movers, newly discovered firms |
| `start_lookup(company, domain?)` / `get_lookup(job_id)` | job id / status and result |
| `compare_firms(firm_ids)` | side-by-side |

Rules in the system prompt and in code:
- Answer only from tool results. A server-side check drops any card fact without a source URL
  and date.
- If there's no data, say so. Refuse off-topic requests politely.
- Tool results and user text are wrapped as data (prompt-injection guard).
- Answers are short and plain, rendered as cards.

Limits:
- 15 questions per IP per day and 3 live lookups per IP per day, plus global caps.
- Haiku at most $1/day (a friendly "daily limit reached" message after that).
- Max tokens per answer; identical questions answered from cache.

## Pages

| Page | Content | Rendering |
|---|---|---|
| `/` | headline, live stats, Ask box with 6 example prompts, how it works, GIF slot | ISR (1h) |
| `/ask` | chat, answer cards, lookup step progress, share links `/ask/[answerId]` | client + API |
| `/dashboard` | tabs: Top accounts (sort, search, filters), New firms (accepted only), Today's feed, Signals + weights | ISR (1h) |
| `/firm/[id]` | signal timeline, score breakdown bar, why-now, hiring roles, every source link | ISR |
| `/how` | Mermaid diagram, sources and compliance, scoring math, discovery funnel, backtest table and caveats, pairwise eval and caveats, cost per run | static + ISR |
| `/health` | source success rates, coverage, last run, cost per run | ISR (15 min) |
| `/room/[code]` | passcode gate; then top 25 with titles, openers, follow-ups, send windows, review queue, scoped Ask | server-rendered, no cache |

**Design.** A dense, data-forward look (Linear and Vercel dashboards as the reference), with dark
and light mode and a mobile layout. I load the UI design skill at step 2. No em dashes, plain words.

## File tree (new or changed)

```
tripwire/
├── src/tripwire/publish.py            # tripwire publish [--private]: DuckDB gold -> Supabase (REST, service role)
├── src/tripwire/cli.py                # + publish command
├── tests/test_publish.py              # row shapes, no people fields, private rows never in public payload
├── supabase/migrations/0001_init.sql  # tables, RLS, private schema, storage bucket
├── .github/workflows/daily.yml        # + backtest, publish, duckdb snapshot upload
├── worker/
│   ├── app.py                         # FastAPI: POST /jobs, GET /jobs/{id}, GET /health
│   ├── Dockerfile                     # uv, repo install, duckdb snapshot fetch
│   └── test_app.py
├── web/
│   ├── app/                           # page.tsx, ask/, ask/[answerId]/, dashboard/, firm/[id]/, how/, health/, room/[code]/
│   ├── app/api/                       # agent/route.ts, lookup/route.ts, lookup/[id]/route.ts, room/login/route.ts
│   ├── lib/                           # supabase.ts (server and anon clients), tools.ts, agent.ts, ratelimit.ts, turnstile.ts, room-auth.ts
│   ├── components/                    # FirmCard, SignalRow, ScoreBar, TierBadge, Timeline, Funnel, StatTile, AskBox, Mermaid
│   ├── tests/                         # tools.test.ts (each tool), agent-eval.test.ts (15 questions)
│   └── e2e/smoke.spec.ts              # Playwright: landing, ask, dashboard, firm, room gate
├── docs/architecture.md
└── README.md                          # the repo's landing page
```

## Build steps, and the accounts and keys each needs

Keys go only where listed. They never go in code, chat or logs.

| Step | Builds | You create | Where the keys go |
|---|---|---|---|
| 1 | schema, `tripwire publish`, full example run, first push, CI publish | Supabase project; empty GitHub repo | `.env`: `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (the sb_secret_... key). GitHub secrets: the same two, plus the existing ones |
| 2 | landing, dashboard, firm, how, health on Vercel | Vercel account, project linked to the repo | Vercel: `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` (sb_publishable_..., read-only by RLS) |
| 3 | agent, rate limits, Turnstile, eval set | Upstash Redis; Cloudflare Turnstile site | Vercel: `ANTHROPIC_API_KEY`, `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN`, `TURNSTILE_SECRET_KEY`, `NEXT_PUBLIC_TURNSTILE_SITE_KEY`, `SUPABASE_SERVICE_ROLE_KEY` (server only) |
| 4 | private room | nothing new | Vercel: `ROOM_PASSCODE_HASH` (I give you a local command that prints it), `ROOM_SESSION_SECRET`, `ROOM_LABEL`. Private publish runs locally from `.env` |
| 5 | Railway lookup worker | Railway account | Railway: `ANTHROPIC_API_KEY`, `SEC_USER_AGENT_EMAIL`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `WORKER_TOKEN`. Vercel: `WORKER_URL`, `WORKER_TOKEN` |

Before the first push, I run the privacy check and show you the file list:
- no private config, `.env`, labels, exports, people data or caches;
- the private config name in no tracked file.

If step 5 gets stuck, steps 1-4 ship first and I tell you.

## Quality

- **pytest:** `tripwire publish` (shapes, privacy) and the worker.
- **Vitest:** each agent tool (fixtures).
- **Agent eval:** 15 questions with expected tool calls; it fails if any fact lacks a source.
- **Playwright smoke:** landing, ask, dashboard, firm page, room gate.
- **Existing checks** stay green: 276 tests and dbt.

## Cost estimate (per month)

| Item | Expected | Worst case (caps hit every day) |
|---|---|---|
| Vercel Hobby | $0 | $0 (non-commercial; Pro is $20 if the room serves a paid pilot) |
| Supabase free (500 MB DB, 1 GB storage) | $0 | $0; the daily publish keeps the project from pausing |
| GitHub Actions (public repo) | $0 | $0 |
| Upstash Redis free, Cloudflare Turnstile | $0 | $0 |
| Railway Hobby (lookup worker) | $5 | $5 plus usage above the included $5 (small; a sleeping worker uses little) |
| Daily pipeline, Haiku | about $0.50-2 (most calls are cached; cap $0.50 a run) | $11 (22 runs at the $0.50 cap) |
| Agent, Haiku | about $0.50-1 (about $0.001-0.003 a question) | $30 ($1/day cap) |
| Live lookups, Haiku | under $0.50 ($0.02 cap each) | $18 (30 a day global cap x $0.02) |
| **Total** | **about $6-9** | about $64; lowering the agent cap to $0.25/day brings it to about $40 |

Railway's $5 is the only fixed cost. Hitting $0-5 strictly would mean moving the worker to
Render's free tier (it sleeps; first lookup of the day adds 30-60s) or running live lookups only
from the private room. Your call.
