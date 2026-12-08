"""Turn your verdicts into recommended weight changes. Never applied on its own.

For each signal type (and each pattern bonus) with enough verdicts:
  ratio = acceptance rate of accounts with it / acceptance rate of all accounts
  recommended = current x ratio, limited to +/- 25% per round (MAX_STEP)
Too few verdicts -> no recommendation, and it says how many more are needed.

--apply: back up the two seed files (data/tune_backups/), write the new values, rebuild, and show
the eval before vs after: precision of your verdicts in the top 10 / 25, and the backtest lift.
--revert restores the latest backup.
"""

from __future__ import annotations

import csv
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from tripwire import db
from tripwire.config import Config
from tripwire.feedback import Stat, stats
from tripwire.settings import DATA_DIR, DB_PATH, DBT_DIR

MIN_TOTAL = 10
MIN_WITH = 5
MAX_STEP = 0.25
MIN_CHANGE = 0.05
SEEDS = DBT_DIR / "seeds"
BACKUPS = DATA_DIR / "tune_backups"
PATTERN_PARAMS = {
    "signals picking up": "acceleration_bonus",
    "deploying new capital": "combo_capital_bonus",
    "new leader building a team": "combo_leader_bonus",
}


@dataclass
class Rec:
    seed: str  # signal_weights | scoring_params
    key: str  # signal type or param
    current: float
    recommended: float | None
    n: int
    rate: float
    note: str


def _read(name: str) -> list[dict]:
    with (SEEDS / f"{name}.csv").open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def recommend(st: dict[str, Stat]) -> tuple[list[Rec], str]:
    overall = st.get("all")
    if not overall or overall.n < MIN_TOTAL:
        have = overall.n if overall else 0
        return [], f"need at least {MIN_TOTAL} verdicts to tune (have {have})"
    base = max(overall.rate, 0.01)
    recs = []
    targets = [("signal_weights", r["signal_type"], float(r["weight"]), f"type:{r['signal_type']}")
               for r in _read("signal_weights") if r["signal_type"] != "fit"]  # fmt: skip
    params = {r["param"]: float(r["value"]) for r in _read("scoring_params")}
    targets += [
        ("scoring_params", p, params[p], f"pattern:{name}") for name, p in PATTERN_PARAMS.items()
    ]
    for seed, key, current, feature in targets:
        s = st.get(feature)
        if not s or s.n < MIN_WITH:
            n = s.n if s else 0
            recs.append(Rec(seed, key, current, None, n, s.rate if s else 0.0,
                            f"keep: {n} verdicts, need {MIN_WITH}"))  # fmt: skip
            continue
        ratio = min(1 + MAX_STEP, max(1 - MAX_STEP, s.rate / base))
        if abs(ratio - 1) < MIN_CHANGE:
            recs.append(
                Rec(seed, key, current, None, s.n, s.rate, "keep: in line with the average")
            )
            continue
        new = round(current * ratio, 2 if seed == "scoring_params" else 0)
        direction = "accepted more" if ratio > 1 else "dismissed more"
        recs.append(Rec(seed, key, current, new, s.n, s.rate,
                        f"{direction} ({s.rate:.0%} vs {overall.rate:.0%} overall)"))  # fmt: skip
    return recs, ""


def apply(recs: list[Rec]) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = BACKUPS / stamp
    backup.mkdir(parents=True, exist_ok=True)
    for name in ("signal_weights", "scoring_params"):
        shutil.copy(SEEDS / f"{name}.csv", backup / f"{name}.csv")
    changes = {(r.seed, r.key): r.recommended for r in recs if r.recommended is not None}
    for name, key_col, val_col in (("signal_weights", "signal_type", "weight"),
                                   ("scoring_params", "param", "value")):  # fmt: skip
        rows = _read(name)
        for row in rows:
            new = changes.get((name, row[key_col]))
            if new is not None:
                row[val_col] = f"{new:g}"
        with (SEEDS / f"{name}.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return backup


def revert() -> Path | None:
    if not BACKUPS.exists():
        return None
    latest = sorted(p for p in BACKUPS.iterdir() if p.is_dir())
    if not latest:
        return None
    for f in latest[-1].glob("*.csv"):
        shutil.copy(f, SEEDS / f.name)
    return latest[-1]


def feedback_precision(cfg: Config) -> dict[str, float | int]:
    """How the current ranking agrees with your verdicts."""
    con = db.connect(DB_PATH)
    try:
        rows = con.execute(
            """with latest as (
                   select * from bronze.raw_feedback where config_name = ?
                   qualify row_number() over (partition by company_id order by given_at desc) = 1)
               select s.rank, l.verdict, coalesce(l.split, 'tune') from latest l
               join gold.account_scores s on s.config_name = l.config_name and s.company_id = l.company_id""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    out: dict[str, float | int] = {"labeled": len(rows)}
    # the holdout is the honest number: tuning never saw those verdicts
    for name, part in (("", rows), ("holdout_", [r for r in rows if r[2] == "holdout"])):
        for n in (10, 25):
            top = [v for r, v, _ in part if r <= n]
            out[f"{name}precision@{n}"] = (
                round(sum(v == "accept" for v in top) / len(top), 3) if top else 0.0
            )
            out[f"{name}labeled_in_top{n}"] = len(top)
    acc = [r for r, v, _ in rows if v == "accept"]
    dis = [r for r, v, _ in rows if v == "dismiss"]
    out["mean_rank_accepted"] = round(sum(acc) / len(acc), 1) if acc else 0.0
    out["mean_rank_dismissed"] = round(sum(dis) / len(dis), 1) if dis else 0.0
    return out


def evaluate(cfg: Config, with_backtest: bool = True) -> dict:
    from tripwire.backtest import run as backtest

    out = feedback_precision(cfg)
    if with_backtest:
        for r in backtest(cfg):
            out[f"lift_{r.horizon}d"] = round(r.model.rate / r.base_rate, 2) if r.base_rate else 0.0
    return out


def current_stats(cfg: Config) -> dict[str, Stat]:
    return stats(cfg)
