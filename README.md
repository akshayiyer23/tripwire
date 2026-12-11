# tripwire

**See which commercial real estate firms are about to buy, before they announce it.**

tripwire reads SEC filings, company job boards and press releases every weekday, scores US real
estate investors on hiring, deals, new funds and new leaders, and links every claim to its source.

**Live:** https://tripwire-nine.vercel.app

![Demo GIF coming soon](web/public/screens/firm-light.png)
<!-- The demo GIF replaces this screenshot. -->

## Results

| What | Result | Notes |
|---|---|---|
| Backtest (the headline) | **2.24x** lift, 95% interval 1.36x to 3.21x | Top 25 vs a random 25, as of 90 days ago: 44% vs 20% filed a new deal, fund or leadership change with the SEC in the next 90 days. 2.53x (1.63x to 3.40x) as of 180 days ago. |
| Hand labels, pairwise | **88% vs 78%** for a hiring-only ranking | 40 labeled firms: for every two graded differently, is the better one ranked first? Measured at launch; the daily recompute on the latest data reads 87% vs 79%. |
| Hiring coverage | **96%** of the top 80 firms by fit | Share of firms whose own job list was read. 51% across all 268 firms. |
| Live lookup, unseen firms | **7/20 to 13/20** source checks | 5 firms held out while fixing the lookup, 4 checks each (SEC, website, job board, news), run on the production worker. |
| Ask agent eval | **14/15** | Every fact must cite a source the tools returned. The miss is listed under known gaps. |
| Cost per daily run | **about $0.02** of Claude | Weekday GitHub Actions run, capped at $0.10. Hosting is free tiers. |
| Cost per live lookup | **about $0.001** of Claude | $0.0002 to $0.005 measured; capped at $0.02 a lookup and $0.05 a day. |
| Cost per Ask question | **about $0.0015** of Claude | Capped at $0.25 a day, 15 questions per visitor a day. |

**How to read these.** The backtest tests 25 firms at a time, so its intervals are wide. Its outcome
is an SEC filing only, so it means the same thing at every horizon. Firms found by discovery are left
out, because they are on the list for having filed recently. The hand labels are 40 firms: the first
30 came mostly from the model's own top 20, 10 more at random from ranks 40 to 150, and one held-out
label (a lender) helped shape a rule, which flatters that number.

**A trade-off we chose.** Commercial mortgage lenders (spotted from their 10-K's lending language)
score at half, since they lend against property more than they buy it. That pushed Arbor Realty
Trust, which a labeler rated "okay, would contact", out of the top 25. The other three lenders in the
labels were all graded "poor", so the rule stays.

## What it does

- **Dashboard:** every tracked firm, ranked, with why-now, a score breakdown, and a source link and
  date on every signal. Firms found by discovery (not on the starting list) appear once accepted.
- **Ask:** questions in plain English ("Which firms are hiring AI or data teams?"). Claude Haiku
  answers only from tripwire's data through fixed lookup tools; the server drops any fact that
  doesn't cite what the tools returned, and fills in each source's link and date itself.
- **Live lookup:** any firm not on the list, scored live from public sources the same way, with
  "low confidence" when most sources couldn't be checked.
- **A private room** (passcode) for one pitch: titles of who to talk to (never names), draft
  openers, send windows. Its data never reaches the public site or the browser's database key.

Companies only, never people. Nothing ever sends email.

## Architecture

```mermaid
flowchart LR
  subgraph Sources["Public sources (robots.txt, 1 request / second per site)"]
    SEC["SEC 8-K, 10-K, Form D"]
    ATS["Company job boards (Workday, Greenhouse, iCIMS, 15+)"]
    NEWS["Newsrooms and wires"]
  end
  Sources --> RUN["Weekday GitHub Actions run"]
  RUN --> DB[("DuckDB + dbt: bronze, silver, gold")]
  DB --> PUB["publish (companies only)"]
  PUB --> SUPA[("Supabase Postgres, RLS")]
  SUPA --> WEB["Next.js on Vercel: dashboard, Ask, lookup"]
  WEB -->|"Ask"| HAIKU["Claude Haiku + tools"]
  WEB -->|"live lookup"| WORKER["Lookup worker (FastAPI on Render)"]
  WORKER --> SUPA
  RUN -->|"snapshot"| STORE[("Supabase Storage, private")]
  STORE --> WORKER
```

Scoring: `score = fit_gate x (fit + timing x breadth x patterns)`. Timing is hiring (weight 40),
deals and funds (30) and new leaders (20), each decaying over its half-life. Only US signals score.
The full method, the funnel and the caveats are on the site's [How it works](https://tripwire-nine.vercel.app/how) page.

## Stack

| Part | Built with |
|---|---|
| Pipeline | Python 3.11, uv, httpx, DuckDB, dbt-duckdb, Typer |
| Models | Claude Haiku 5.5: classifying filings, news and firms, reading careers pages that have no feed, private draft openers, the Ask agent. Why-now text and scores are plain SQL, no model. |
| Site | Next.js 16 (App Router, Cache Components), React 19, Tailwind 4, on Vercel |
| Data | Supabase Postgres (row-level security; the browser key is read-only) and Storage |
| Limits | Upstash Redis (per-visitor and daily caps), Cloudflare Turnstile (before live lookups) |
| Lookup worker | FastAPI on Render's free tier, stateless (pulls the snapshot on boot) |
| Daily run | GitHub Actions, weekdays |

## Run it locally

```bash
# pipeline
uv sync
cp .env.example .env            # add SEC_USER_AGENT_EMAIL and ANTHROPIC_API_KEY
uv run tripwire run --config example --pilot --dry-run
uv run pytest

# site (reads the published data; see web/README.md for its env)
cd web && npm install && npm run dev

# lookup worker
uv sync --extra worker
uv run uvicorn tripwire.worker:app --port 8765
```

`config/example.yaml` is the public example profile. Keys only ever come from `.env`, Vercel,
Render or GitHub secrets.

## Known gaps

- **Workday from cloud servers.** Workday rate-limits hard and often refuses the lookup worker's
  cloud IP, so a live lookup can't always read a Workday board (Greystar's 1,300-job board works
  locally and in the daily run, but not reliably from Render). When that happens the card says so,
  and the firm's job board is queued for the next weekday run, which reads it in full; looking the
  firm up again after that shows the full result. That fallback is new and hasn't run end to end yet.
- **Share links for unknown answers return 200, not 404.** `/ask/<id>` for an id that doesn't exist
  shows a "Not found" page with status 200, because the page shell streams before the lookup.
- **The website finder misses unusual domains.** It uses the firm's own 8-Ks, its name as a .com
  (checked against the page title) and a free autocomplete. A firm whose site uses another name
  (FRP Holdings is at frpdev.com) isn't found, and the lookup says "low confidence" instead of
  guessing.
- **"Why did X drop?" needs score history.** The Ask agent can explain a firm's current score but
  not a change caused by a rule change, because only daily changes are stored, not scores over
  time. It's the one miss in the 15-question eval.
- **Smaller ones.** Property types are approximate and sparse (98 of 268 firms tagged). Lookups take
  one to four minutes on the free worker, plus up to a minute to wake it. The weekday run keeps the
  last Clay / PredictLeads hiring import rather than refreshing it. Hand labels are only 40 firms.
- **Not built yet:** Playwright smoke tests and the demo GIF.

## License

MIT
