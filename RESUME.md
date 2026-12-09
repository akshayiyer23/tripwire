# Resume here

Last session: 2026-12-09. Stages 1-9 are done and reviewed, and so is the step after them,
**Discovery mode + Lookup**. Next is **Stage 10** (dashboard, docs, README). Nothing is pushed.

Commands below use your private config through `.env` (`TRIPWIRE_PRIVATE_CONFIG=<name>`), so this
file never names it. Load it first in every new terminal:

```bash
cd ~/projects/tripwire
set -a; source .env; set +a
```

## Where things stand
- **Discovery** (`tripwire discover --days N`): 90-day backfill done. 1,123 candidates -> 603 new
  firms -> 50 accepted (the per-run cap; 21 deferred), 214 to review, 318 rejected. Rules: whole-word
  brand and site checks, exclude list (name and ticker), single-asset vehicles (DSTs, one-property
  LPs), real estate as the main strategy (one sleeve -> review, access platforms rejected,
  lender-only rejected), sponsor HQ from the GP / managers' addresses (offshore-only -> review),
  big managers shown as their real estate arm.
- **Lookup** (`tripwire lookup "<company>"`): UDR = PURSUE NOW; Bridge Investment Group = WATCH
  (its DST raise counts half); Notion = NOT A FIT.
- **Eval**: 40 labels. Pairwise on all 40: model 88% vs hiring-only 78%. README has the eval
  section and the Arbor trade-off (lenders score at half).
- **Tests**: 276 pass. **dbt**: 104/104.

## Known gaps (not blocking)
- False rejects of real estate funds whose names don't say so (Indure, Hsrep).
- The review queue (214) has no UI yet: decide in Stage 10 whether the dashboard shows it.

## Useful commands
```bash
uv run tripwire discover:reset --config "$TRIPWIRE_PRIVATE_CONFIG"   # forget discovered firms + rebuild dbt
uv run tripwire discover --config "$TRIPWIRE_PRIVATE_CONFIG" --days 90
uv run tripwire lookup "Bridge Investment Group" --config "$TRIPWIRE_PRIVATE_CONFIG"
uv run tripwire eval --config "$TRIPWIRE_PRIVATE_CONFIG"
uv run tripwire labels:import --file <sheet.csv> --config "$TRIPWIRE_PRIVATE_CONFIG"
uv run pytest -q && uv run ruff check .
```

## Rules that still apply
- `tune --apply` is NOT to be run. Nothing sends email; openers are drafts only.
- Private config, seeds, labels, exports, people data stay gitignored. No em dashes in copy.
- Don't push. Commit only when asked.
