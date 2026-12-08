# Resume here

Last session: 2026-12-08. Stages 1-9 are done and reviewed. The current work is the step between
Stage 9 and Stage 10, **Discovery mode + Lookup**. It is built and tested, but its results haven't
been shown or approved yet. Stage 10 (dashboard, docs, README) waits for that OK.

Commands below use your private config through `.env` (`TRIPWIRE_PRIVATE_CONFIG=<name>`), so this
file never names it. Load it first in every new terminal:

```bash
cd ~/projects/tripwire
set -a; source .env; set +a
echo "$TRIPWIRE_PRIVATE_CONFIG"      # should print your private config's name
```

## Done in this round
- **Discovery** (`tripwire discover`): Form D + 8-K (real estate SIC) + PR Newswire candidates;
  feeder / main / parallel funds collapse to one sponsor; dedupe against the universe; rules, then
  Haiku firm type with a confidence (accepted / review / rejected, with reasons); free domains
  checked on the firm's own site; accepted firms join the universe and get the normal signals and
  score; NEW FIRMS DISCOVERED digest section; no Apollo for discovered firms; 1 request/sec per host.
- **Lookup** (`tripwire lookup`): verdict PURSUE NOW / WATCH / NOT A FIT, signals, hiring roles,
  "What I couldn't check", `--json`, 7-day cache, $0.02 cap, no Apollo. Results so far:
  UDR = PURSUE NOW (score 100, 0.3s); Bridge Investment Group = WATCH (score 10, 15s, see the fix
  below); Notion (`--domain notion.so`) = NOT A FIT (2.7s).
- **labels:export** command and the README eval section (the first 30 labels came from the model's
  own top 20; the backtest stays the headline).
- **Fix**: a hard 15s total limit per page fetch. The first backfill hung on a host that dribbled
  data (build log 84).
- **Tests**: 253 pass. dbt passed 104/104 at its last build (before the latest Python-only changes).

## Left to do (in order)
1. **Rerun the discovery backfill** (mostly from cache now; expect ~10-30 min at 1 request/sec,
   longer if many new firms need the signal stack):
   ```bash
   uv run tripwire discover --config "$TRIPWIRE_PRIVATE_CONFIG" --days 90 | tee data/logs/discover90.txt
   ```
   It prints the funnel (candidates -> after dedupe -> fit -> accepted / review / rejected) and any
   hosts that timed out.
2. **Show the results** (all from `silver.stg_discovered` and `gold.account_scores`, `is_discovered`):
   funnel, the top 15 discovered firms with why-now + source links, and 10 rejected candidates with
   their reasons (to spot false rejects).
3. **Fix the Bridge-style sponsor-fund lookup gap.** Lookup searches Form D by the firm's legal name
   ("Bridge Investment Group Holdings"), so funds named after the brand ("Bridge ... Fund V") are
   missed, and "Bridge" alone is too common a word for the brand search. Use discovery's
   `sponsor_key` ("bridge investment") plus the filing's issuer address or related GP entity to tie
   funds to the sponsor, then rerun:
   ```bash
   uv run tripwire lookup "Bridge Investment Group" --config "$TRIPWIRE_PRIVATE_CONFIG" --fresh
   ```
4. **Make the lower-rank label sheet** (10 random unlabeled firms from ranks 40-150):
   ```bash
   uv run tripwire labels:export --sample random --ranks 40-150 --n 10 --config "$TRIPWIRE_PRIVATE_CONFIG"
   ```
   After you fill it in:
   ```bash
   uv run tripwire labels:import --file data/labels/label_session_"$TRIPWIRE_PRIVATE_CONFIG"_ranks40-150.csv --config "$TRIPWIRE_PRIVATE_CONFIG"
   uv run tripwire eval --config "$TRIPWIRE_PRIVATE_CONFIG"
   ```
5. **Checks and counts**:
   ```bash
   uv run pytest -q && uv run ruff check .
   uv run python -c "from tripwire.dbt_runner import run_dbt; from collections import Counter; print(Counter(s for _, s in run_dbt('build', '$TRIPWIRE_PRIVATE_CONFIG')))"
   uv run tripwire health --config "$TRIPWIRE_PRIVATE_CONFIG"
   ```
6. **Report cost** (discovery and lookup print Claude $ per run; Apollo stays at 0), then wait
   for OK before Stage 10.

## Rules that still apply
- `tune --apply` is NOT to be run. Nothing sends email; openers are drafts only.
- Private config, seeds, labels, exports, people data stay gitignored. No em dashes in copy.
- Don't push. Commit only when asked.
