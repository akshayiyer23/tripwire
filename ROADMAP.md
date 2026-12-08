# tripwire roadmap

tripwire has to be finished and polished end to end before it's used for any outreach. Stages
run one at a time. After each one: what was built, test results, real output, and cost. The
next stage starts only after an OK.

## Rules that apply to every stage

- Free tools only (free tiers: Slack incoming webhook, HubSpot free CRM, Vercel, GitHub Actions).
  Claude spend capped at $0.50 per run. Apollo capped per run, responses cached 90 days.
- Every paid step has a pilot mode (1 row) and writes a checkpoint CSV, so a failed run resumes
  from that step instead of paying again.
- Nothing ever sends email. Openers are drafts only. No firm on the list is ever contacted.
- Private config, seeds, exports, labels, and people data stay gitignored. The public repo,
  dashboard, screenshots, and GIF use the example config only: companies only, no personal
  names, and the pitch company is never named. `tests/test_privacy.py` covers every new output.
- All code written for this repo. Other repos are used for ideas only.
- No em dashes in any copy, README, or docs.

## Done

| Stage | What | Status |
|---|---|---|
| 1 | Scaffold, configs, DuckDB + dbt skeleton, company universe from SEC EDGAR + seed CSV | Done |
| 2 | Hiring signals: job board APIs, enterprise ATS feeds, careers-page reading, Clay and Apollo layers | Done (33% free coverage, Clay in progress) |
| 3 | Events: 8-K acquisitions and officer changes, Form D fund raises, company newsrooms, PR Newswire | Done (72 signals across 39 firms) |
| 4 | Scoring v1 in dbt: weights, time decay, fit gate, multi-signal bonus, attention budget, residential mortgage REITs as poor fit | Done (0 A, 7 B: thresholds recalibrated in Stage 6) |

## Next

### Stage 5: Buyers, research, drafts (done)
- Top 25 by score, any tier. 1 buyer per firm, a 2nd for the top 10. Apollo cap raised to 35
  credits for the full run only; pilot capped at 2.
- Buyer title depends on the signal: deal / fund close -> CIO, Head of Acquisitions, Head of
  Investments; analyst hiring -> Head of Acquisitions, Head of Asset Management; new CFO / COO /
  CIO -> that new leader (checked to still be new in the seat); ops / data / tech hiring -> COO,
  Head of Data, Head of Technology. CFO / COO only if none of those exist. The rule is logged.
  Current employer verified; mismatches dropped and logged.
- US focus: every signal is US / non-US / unknown. Drafts use the best US signal; firms with only
  non-US signals stay in the list, ranked below the rest and flagged.
- Research before writing: 1 to 3 quoted facts per buyer from the firm's own sources (news page,
  8-K, 10-K business section, job post), one hook by priority (US deal / fund with a number, new
  leader in the last 90 days, hiring for the buyer's team), and the pain it creates for that role.
- Openers: up to 3 versions (deal, buyer's role, hiring post), code checks (2 sentences, 25-45
  words, concrete detail, portability, numbers and names in source, banned words and patterns), a
  Haiku judge with quoted reasons, rewrite once, then a plain template. Best and runner-up kept.
- Day-5 follow-up draft that adds one new fact. Suggested send window from the HQ state.
- Export: company, tier, score, geography_flag, signals, hook, hook_source_link, hook_date, pain,
  buyer_name, buyer_title, buyer_rule_used, verified_employer, opener_best, opener_runner_up,
  judge_scores, follow_up_day5, send_window. Plus a Google Sheet-ready copy. Both gitignored.

## Top priorities after Stage 5

Goal: the most detailed, complete signals possible, delivered every morning.

### Stage 5A: Hiring coverage push (first pass done: 71% of the top 80 on allowed sources; the rest go to the weekly Clay CSV)
- Target: 80%+ hiring coverage of the top 80 firms by fit (48% before the Clay import, 58% after).
  Report coverage per ATS type before and after.
- Readers for the public JSON / XML feeds these job pages load in the browser, only where
  robots.txt allows, at 1 request per second per host: UKG / UltiPro (Kennedy Wilson, Vornado,
  UDR, Welltower, Kilroy, Cousins), Paycom (Kite, EastGroup, InvenTrust, IRT, Summit, NNN),
  Dayforce (Regency, Stockbridge), ADP Workforce Now (Ryman, First Industrial, UMH), iCIMS (JBG
  Smith), Jobvite, Taleo, AppOne, Comeet. Tests use fixtures cut from real pages.
  Known blockers to re-check first: UKG's full list (`JobBoardView`) and Paycom are disallowed by
  robots.txt, and Dayforce answered 403 (build log #12 and the Stage 2 source table). Where that
  still holds, the firm goes to Clay instead.
- Any firm still uncovered goes into the weekly Clay CSV (`clay:export`) for Clay to fill.
- Every job carries title, team / department, location, posted date (or first seen), seniority,
  role category and URL.

### Stage 7 (expanded): Daily morning delivery (done)
- GitHub Actions cron every weekday at 7am ET runs the full pipeline (example config in the public
  repo; the pitch config only locally or with the private secret).
- Slack digest: top 10 with score and tier; what is NEW since yesterday (new signals, firms that
  moved up or down, new A-tier); counts by signal type.
- One Slack card per new or rising A / B firm: every signal (what, amount, city, date, source
  link), why it matters in one plain sentence, the score breakdown, the buyer (title only in
  Slack; the name only in the private export) and the draft opener.
- Optional: the same digest as a plain-text email to the owner's own address only (free SMTP /
  Gmail app password in `.env`). Never email anyone else.
- A "changes since yesterday" table stored daily, so the dashboard can show trends.

### Stage 6: Scoring v2 and plain-English explanations (done)
- Pattern multipliers in dbt seeds: breadth (distinct signal types), acceleration (signals in the
  last 30 days vs the firm's 180-day average), combo bonuses (fund close + hiring = "deploying
  new capital"; new leader + hiring = "new leader building a team").
- Every account gets a plain-English explanation and a score breakdown (points per signal).
- Point-in-time backtest: score as of 90 and 180 days ago with only the signals known then,
  then compare follow-on events for the top 25 against a random 25 and a hiring-only baseline.

### Stage 7: Activation
- Slack: one daily digest (top 5 + counts by tier) and one card per new A-tier account.
- HubSpot free CRM: create or update the company, add a note with the signals, add a follow-up
  task. Dry run by default, logging exactly what would be sent; live only with a flag.
- One alert payload feeds both, so another CRM is one new file.

### Stage 8: Feedback loop and tuning (done; first verdicts come from the label session)
- `tripwire feedback <company> accept|dismiss [reason]`, plus CSV import for bulk.
- Acceptance rate per signal type and per combo.
- `tripwire tune` recommends weight changes; `--apply` updates the seeds and reruns the eval to
  show before vs after. Never applies on its own.

### Stage 9: Eval, tests, CI (built, awaiting review)
- 30 hand-labeled accounts from the one label session sheet (`labels:session` / `labels:import`,
  great / okay / poor), split 20 tune / 10 holdout. Precision@5,
  precision@25, and holdout agreement vs the hiring-only baseline.
- dbt tests on every model, pytest for every source, scorer and guard. Target: 150+ tests.
- GitHub Actions: CI on every push, daily cron with the example config, and a run-health check
  that fails loudly when a source's success rate drops.

### Stage 10: Dashboard, docs, polish
- Next.js dashboard on Vercel (example config): KPI cards, tier chart, accounts table, account
  detail with signal timeline and score breakdown, signal taxonomy, run health.
- `docs/architecture.md`: problem, sources, pipeline diagram, ERD, scoring math, design
  decisions, cost table, compliance (robots, rate limits, privacy). dbt docs lineage screenshot.
- README as a landing page with real numbers only. Final pass: dead code, naming, and every
  README command works from a fresh clone.
