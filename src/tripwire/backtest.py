"""Point-in-time backtest: would the score have picked the firms that went on to act?

For each horizon (90 and 180 days ago):
  1. Rebuild the gold layer "as of" that day into its own schema (gold_bt90 ...), with the same
     dbt models and only signals we could have known then (`known_on <= as_of`).
  2. Take the top 25 by score among firms with at least one signal then.
  3. Outcome: a new deal / fund / capital-to-redeploy / new-leader event filed with the SEC (8-K or
     Form D) in the next 90 days. SEC sources only: they are complete for the whole year after
     `tripwire backfill`, so the outcome means the same thing at every horizon.
  4. Compare with a random 25 of all firms that pass the fit gate (base rate, plus the 5th-95th
     percentile of 10,000 random draws) and with the top 25 by hiring points alone.
Lift = the group's hit rate / the base rate. Results are measured, not tuned: nothing is fitted
to them here.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, timedelta

from tripwire import db
from tripwire.config import Config
from tripwire.dbt_runner import run_dbt
from tripwire.settings import DB_PATH

OUTCOME_DAYS = 90
TOP_N = 25


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% confidence interval for a hit rate (Wilson score interval)."""
    if not n:
        return 0.0, 0.0
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass
class Group:
    name: str
    n: int
    hits: int

    @property
    def rate(self) -> float:
        return self.hits / self.n if self.n else 0.0

    @property
    def ci(self) -> tuple[float, float]:
        return wilson(self.hits, self.n)


@dataclass
class Result:
    horizon: int
    as_of: date
    eligible: int
    with_signals: int
    events_known: int
    hiring_known: int
    base_rate: float
    random_p5: float
    random_p95: float
    model: Group
    hiring_only: Group


def run(cfg: Config, horizons=(90, 180), today: date | None = None, seed: int = 7) -> list[Result]:
    today = today or date.today()
    out = []
    for h in horizons:
        as_of = today - timedelta(days=h)
        schema = f"gold_bt{h}"
        run_dbt("run", cfg.name, select="path:models/gold",
                extra_vars={"as_of": as_of.isoformat(), "gold_suffix": f"_bt{h}"})  # fmt: skip
        con = db.connect(DB_PATH)
        try:
            end = min(as_of + timedelta(days=OUTCOME_DAYS), today)
            acted = {
                c
                for (c,) in con.execute(
                    """select distinct company_id from silver.stg_event_signals
                       where config_name = ? and signal_date > ? and signal_date <= ?
                         and source in ('edgar_8k', 'form_d')""",
                    [cfg.name, as_of, end],
                ).fetchall()
            }
            rows = con.execute(
                # discovered firms are left out: they're in the universe *because* they filed
                # recently, the very outcome measured, which would inflate the random base rate
                f"""select s.company_id, s.score, coalesce(s.hiring_points, 0), s.n_signal_types
                    from {schema}.account_scores s
                    join silver.stg_companies c using (config_name, company_id)
                    where s.config_name = ? and s.fit_gate and not c.is_discovered""",
                [cfg.name],
            ).fetchall()
            events_known = con.execute(
                f"""select count(*) from {schema}.account_signal_points
                    where config_name = ? and signal_type <> 'hiring'""",
                [cfg.name],
            ).fetchone()[0]
            hiring_known = con.execute(
                f"""select count(*) from {schema}.account_signal_points
                    where config_name = ? and signal_type = 'hiring'""",
                [cfg.name],
            ).fetchone()[0]
        finally:
            con.close()
        eligible = [r[0] for r in rows]
        base = sum(c in acted for c in eligible) / len(eligible) if eligible else 0.0
        ranked = sorted((r for r in rows if r[3] > 0), key=lambda r: -r[1])[:TOP_N]
        hiring = sorted((r for r in rows if r[2] > 0), key=lambda r: -r[2])[:TOP_N]
        rng = random.Random(seed)
        draws = sorted(
            sum(c in acted for c in rng.sample(eligible, min(TOP_N, len(eligible)))) / TOP_N
            for _ in range(10_000)
        )
        out.append(
            Result(
                h, as_of, len(eligible), sum(r[3] > 0 for r in rows), events_known, hiring_known,
                base, draws[250], draws[9750],
                Group("model top 25", len(ranked), sum(r[0] in acted for r in ranked)),
                Group("hiring-only top 25", len(hiring), sum(r[0] in acted for r in hiring)),
            )
        )  # fmt: skip
    return out


def save(cfg: Config, results: list[Result]) -> None:
    """Store the latest results (one row per horizon) for `tripwire publish`."""
    rows = [(cfg.name, r.horizon, r.as_of, r.eligible, r.model.n, r.model.hits, r.model.n, r.hiring_only.hits,
             r.hiring_only.n, r.base_rate, r.random_p5, r.random_p95) for r in results]  # fmt: skip
    con = db.connect(DB_PATH)
    try:
        con.execute("delete from bronze.raw_backtest_results where config_name = ?", [cfg.name])
        db.insert(con, "bronze.raw_backtest_results",
                  ("config_name", "horizon_days", "as_of", "eligible", "top_n", "model_hits", "model_n",
                   "hiring_hits", "hiring_n", "base_rate", "random_p5", "random_p95"), rows)  # fmt: skip
    finally:
        con.close()
