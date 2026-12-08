"""Stage 8: your verdicts on accounts, and what they say about the weights.

  tripwire feedback "<firm>" accept|dismiss [reason]   one verdict (the latest per firm counts)
  tripwire feedback:template                           the current top 25 as a CSV to fill in
  tripwire feedback:import <file.csv>                  many verdicts at once (company, verdict, reason)
  tripwire tune [--apply] [--revert]                   recommend weight changes; apply only on request

Each verdict stores a snapshot of the account as it was scored (signal types, patterns, score,
tier, rank). Verdicts name companies only and live in the local database and data/labels/
(gitignored).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

from tripwire import db
from tripwire.config import Config
from tripwire.settings import DATA_DIR, DB_PATH

VERDICTS = {"accept", "dismiss"}
LABELS_DIR = DATA_DIR / "labels"


class FeedbackError(ValueError):
    pass


def find_firm(con, cfg: Config, query: str) -> tuple[str, str]:
    """(company_id, name) for a name or ticker; refuses an ambiguous match."""
    q = query.strip().lower()
    rows = con.execute(
        """select s.company_id, s.name from gold.account_scores s
           join silver.stg_companies c using (company_id)
           where s.config_name = ? and (lower(s.name) like ? or lower(coalesce(c.ticker, '')) = ?)
           order by s.rank""",
        [cfg.name, f"%{q}%", q],
    ).fetchall()
    exact = [r for r in rows if r[1].lower() == q]
    if exact:
        return exact[0]
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise FeedbackError(f"no scored firm matches '{query}'")
    names = ", ".join(r[1] for r in rows[:6])
    raise FeedbackError(f"'{query}' matches several firms: {names}. Be more specific.")


def _snapshot(con, cfg: Config, company_id: str) -> tuple:
    return con.execute(
        """select s.score, s.tier, s.rank, s.patterns,
                  (select list(distinct signal_type order by signal_type)
                   from gold.account_signal_points p
                   where p.config_name = s.config_name and p.company_id = s.company_id)
           from gold.account_scores s where s.config_name = ? and s.company_id = ?""",
        [cfg.name, company_id],
    ).fetchone()


def record(
    cfg: Config,
    query: str,
    verdict: str,
    reason: str = "",
    source: str = "cli",
    split: str | None = None,
    company_id: str | None = None,
) -> str:
    """`split`: 'holdout' verdicts are kept for measuring only and never feed tuning."""
    verdict = verdict.strip().lower()
    if verdict not in VERDICTS:
        raise FeedbackError(f"verdict must be accept or dismiss, not '{verdict}'")
    con = db.connect(DB_PATH)
    try:
        cid, name = (company_id, query) if company_id else find_firm(con, cfg, query)
        score, tier, rank, patterns, types = _snapshot(con, cfg, cid)
        con.execute(
            """insert into bronze.raw_feedback (config_name, company_id, company_name, verdict,
               reason, source, score, tier, rank, signal_types, patterns, split)
               values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [cfg.name, cid, name, verdict, reason or None, source, score, tier, rank, types or [],
             patterns or "", split],
        )  # fmt: skip
    finally:
        con.close()
    return name


def template(cfg: Config, accounts) -> Path:
    """The current top 25 as a CSV with empty verdict / reason columns."""
    LABELS_DIR.mkdir(parents=True, exist_ok=True)
    path = LABELS_DIR / f"feedback_{cfg.name}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["company", "verdict", "reason", "score", "tier", "why_now"])
        con = db.connect(DB_PATH)
        try:
            why = dict(con.execute(
                "select company_id, why_now from gold.account_explanations where config_name = ?",
                [cfg.name]).fetchall())  # fmt: skip
        finally:
            con.close()
        for a in accounts:
            w.writerow([a.name, "", "", f"{a.score:.1f}", a.tier, why.get(a.company_id, "")])
    return path


def import_csv(cfg: Config, path: Path) -> tuple[int, list[str]]:
    ok, errors = 0, []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for i, row in enumerate(csv.DictReader(f), start=2):
            verdict = (row.get("verdict") or "").strip()
            if not verdict:
                continue  # an unlabeled row
            try:
                record(cfg, row.get("company", ""), verdict, row.get("reason", ""), source="csv")
                ok += 1
            except FeedbackError as exc:
                errors.append(f"line {i}: {exc}")
    return ok, errors


@dataclass
class Stat:
    feature: str
    n: int
    accepted: int

    @property
    def rate(self) -> float:
        return self.accepted / self.n if self.n else 0.0


def stats(cfg: Config) -> dict[str, Stat]:
    con = db.connect(DB_PATH)
    try:
        rows = con.execute(
            "select feature, n, accepted from gold.feedback_stats where config_name = ?", [cfg.name]
        ).fetchall()
    finally:
        con.close()
    return {f: Stat(f, n, a) for f, n, a in rows}
