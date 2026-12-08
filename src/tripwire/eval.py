"""Stage 9 eval: does the ranking put the firms you'd contact at the top, better than a
hiring-only ranking would?

Labels come from the label session (bronze.raw_labels, latest per firm). Positive = your verdict
is accept. Precision@k = of the labeled firms a ranking puts in its top k, the share you accepted.
It is reported on the holdout (10 firms tuning never saw) and, for context, on all 30.

Two rankings, built the same way:
  model        the full score (fit + timing x breadth x patterns), US-first: non-US-only firms
               sit on the watchlist, after the US firms (as in the digest)
  hiring-only  fit gate x (fit + hiring points), same US-first rule; ties broken by name
Honest caveats it prints, because they matter with 30 labels:
  * only labeled firms count, and the sheet was drawn mostly from the model's own top 20, so
    the model's top k is better labeled than the baseline's ("labeled" column)
  * a 10-firm holdout gives wide intervals (Wilson 95%)
"""

from __future__ import annotations

from dataclasses import dataclass

from tripwire import db
from tripwire import prospects as pr
from tripwire.backtest import wilson
from tripwire.config import Config
from tripwire.settings import DB_PATH

KS = (5, 25)


@dataclass
class Row:
    ranking: str
    subset: str
    k: int
    labeled: int
    accepted: int
    great: int

    @property
    def precision(self) -> float:
        return self.accepted / self.labeled if self.labeled else 0.0

    @property
    def ci(self) -> tuple[float, float]:
        return wilson(self.accepted, self.labeled)


def rankings(cfg: Config) -> dict[str, list[str]]:
    """ranking name -> company ids, best first."""
    accounts = pr.load_accounts(cfg, 10_000)
    pr.attach_research(cfg, accounts)
    non_us = {
        a.company_id for a in accounts if pr.geography_flag(a.signals).startswith("non-US only")
    }
    con = db.connect(DB_PATH, read_only=True)
    try:
        rows = con.execute(
            """select company_id, name, rank, case when fit_gate then fit_points + coalesce(hiring_points, 0) else 0 end
               from gold.account_scores where config_name = ?""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()

    def us_first(ids: list[str]) -> list[str]:
        return [i for i in ids if i not in non_us] + [i for i in ids if i in non_us]

    model = us_first([r[0] for r in sorted(rows, key=lambda r: r[2])])
    hiring = us_first([r[0] for r in sorted(rows, key=lambda r: (-r[3], r[1].lower()))])
    return {"model": model, "hiring-only": hiring}


def load_labels(cfg: Config) -> dict[str, dict]:
    con = db.connect(DB_PATH, read_only=True)
    try:
        rows = con.execute(
            """select company_id, company_name, label, verdict, split, rank_at_label
               from bronze.raw_labels where config_name = ?
               qualify row_number() over (partition by company_id order by labeled_at desc) = 1""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    return {r[0]: {"name": r[1], "label": r[2], "verdict": r[3], "split": r[4], "rank_at_label": r[5]}
            for r in rows}  # fmt: skip


def precision_rows(order: dict[str, list[str]], labels: dict[str, dict]) -> list[Row]:
    out = []
    for name, ids in order.items():
        for subset in ("holdout", "all"):
            for k in KS:
                top = [
                    labels[i]
                    for i in ids[:k]
                    if i in labels and (subset == "all" or labels[i]["split"] == "holdout")
                ]
                out.append(Row(name, subset, k, len(top), sum(t["verdict"] == "accept" for t in top),
                               sum(t["label"] == "great" for t in top)))  # fmt: skip
    return out


def as_labeled(labels: dict[str, dict]) -> list[Row]:
    """The model's precision with its ranks when you labeled (before this round's bug fixes)."""
    out = []
    for subset in ("holdout", "all"):
        for k in KS:
            top = [v for v in labels.values() if (v["rank_at_label"] or 10_000) <= k
                   and (subset == "all" or v["split"] == "holdout")]  # fmt: skip
            out.append(Row("model (as labeled)", subset, k, len(top),
                           sum(t["verdict"] == "accept" for t in top), sum(t["label"] == "great" for t in top)))  # fmt: skip
    return out


GRADE = {"great": 2, "okay": 1, "poor": 0}


@dataclass
class Order:
    ranking: str
    subset: str
    pairs: int
    right: int

    @property
    def rate(self) -> float:
        return self.right / self.pairs if self.pairs else 0.0


def pair_order(order: dict[str, list[str]], labels: dict[str, dict]) -> list[Order]:
    """For every two labeled firms you graded differently (great > okay > poor), does the ranking
    put the better one first? 50% = no better than a coin, 100% = your order exactly. Unlike
    precision@k, this uses every label, so it can tell two rankings apart when you accepted
    most firms."""
    out = []
    for name, ids in order.items():
        pos = {c: i for i, c in enumerate(ids)}
        for subset in ("holdout", "all"):
            ls = [(c, GRADE[v["label"]]) for c, v in labels.items()
                  if c in pos and (subset == "all" or v["split"] == "holdout")]  # fmt: skip
            pairs = [(a, b) for a, ga in ls for b, gb in ls if ga > gb]
            out.append(Order(name, subset, len(pairs), sum(pos[a] < pos[b] for a, b in pairs)))
    return out


def base_rates(labels: dict[str, dict]) -> dict[str, tuple[int, int]]:
    out = {}
    for subset in ("holdout", "all"):
        ls = [v for v in labels.values() if subset == "all" or v["split"] == "holdout"]
        out[subset] = (sum(v["verdict"] == "accept" for v in ls), len(ls))
    return out
