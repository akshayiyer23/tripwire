"""Stage 8: feedback and tuning, on made-up verdicts. No real database, no network."""

import csv
import re
from pathlib import Path

import duckdb
import pytest

from tripwire import tune
from tripwire.feedback import Stat

GOLD = Path(__file__).resolve().parents[1] / "dbt" / "models" / "gold"


def stats(**rates):
    """all=(n, accepted) plus feature=(n, accepted)."""
    return {
        k.replace("__", ":").replace("_", " ") if k != "all" else k: Stat(k, n, a)
        for k, (n, a) in rates.items()
    }


def make_stats():
    return {
        "all": Stat("all", 20, 10),  # 50% overall
        "type:hiring": Stat("type:hiring", 12, 9),  # 75%: accepted more
        "type:acquisition_or_fund_close": Stat(
            "type:acquisition_or_fund_close", 10, 5
        ),  # 50%: keep
        "type:new_leader": Stat("type:new_leader", 3, 0),  # too few
        "pattern:deploying new capital": Stat("pattern:deploying new capital", 6, 1),  # 17%
    }


def test_no_recommendations_without_enough_verdicts():
    recs, why = tune.recommend({"all": Stat("all", 4, 2)})
    assert recs == [] and "at least 10" in why


def test_recommendations_follow_acceptance_and_are_capped():
    recs, why = tune.recommend(make_stats())
    by = {r.key: r for r in recs}
    assert why == ""
    assert by["hiring"].recommended == 50  # 40 x 1.25 (75%/50% = 1.5, capped at +25%)
    assert by["acquisition_or_fund_close"].recommended is None  # in line with the average
    assert by["new_leader"].recommended is None and "need 5" in by["new_leader"].note
    assert by["combo_capital_bonus"].recommended == round(0.15 * 0.75, 2)  # capped at -25%


def test_apply_and_revert_use_a_backup(tmp_path, monkeypatch):
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    for name in ("signal_weights", "scoring_params"):
        (seeds / f"{name}.csv").write_text((tune.SEEDS / f"{name}.csv").read_text())
    monkeypatch.setattr(tune, "SEEDS", seeds)
    monkeypatch.setattr(tune, "BACKUPS", tmp_path / "backups")
    recs, _ = tune.recommend(make_stats())
    tune.apply(recs)
    weights = {
        r["signal_type"]: r["weight"] for r in csv.DictReader((seeds / "signal_weights.csv").open())
    }
    assert weights["hiring"] == "50" and weights["new_leader"] == "20"
    tune.revert()
    weights = {
        r["signal_type"]: r["weight"] for r in csv.DictReader((seeds / "signal_weights.csv").open())
    }
    assert weights["hiring"] == "40"


def test_feedback_stats_sql_uses_the_latest_verdict_per_firm():
    con = duckdb.connect()
    con.execute(
        """create table fb (config_name varchar, company_id varchar, verdict varchar,
           signal_types varchar[], patterns varchar, given_at timestamp, split varchar)"""
    )
    con.execute(
        """insert into fb values
           ('c', 'a', 'dismiss', ['hiring'], '', '2026-12-01', null),
           ('c', 'a', 'accept', ['hiring'], 'deploying new capital', '2026-12-02', 'tune'),
           ('c', 'b', 'dismiss', ['hiring', 'new_leader'], '', '2026-12-02', null),
           ('c', 'h', 'accept', ['hiring'], '', '2026-12-02', 'holdout')"""
    )
    sql = (GOLD / "feedback_stats.sql").read_text()
    sql = re.sub(r"\{\{\s*source\('bronze', 'raw_feedback'\)\s*\}\}", "fb", sql)
    rows = {f: (n, a) for _, f, n, a, _, _ in con.execute(sql).fetchall()}
    assert rows["all"] == (2, 1)  # the holdout verdict never feeds tuning
    assert rows["type:hiring"] == (2, 1)
    assert rows["type:new_leader"] == (1, 0)
    assert rows["pattern:deploying new capital"] == (1, 1)


def test_bad_verdicts_and_ambiguous_firms_are_refused(monkeypatch):
    from tripwire import feedback

    with pytest.raises(feedback.FeedbackError):
        feedback.record(type("C", (), {"name": "x"})(), "Acme", "maybe")

    class Con:
        def execute(self, *a):
            return self

        def fetchall(self):
            return [("1", "Acme Harbor"), ("2", "Acme Holdings")]

    with pytest.raises(feedback.FeedbackError, match="several firms"):
        feedback.find_firm(Con(), type("C", (), {"name": "x"})(), "acme")


def test_label_session_split_is_stratified_stable_and_one_third_holdout():
    from tripwire.labels import assign_splits

    rows = [
        {"company_id": f"f{i}", "label": lab}
        for i, lab in enumerate(["great"] * 9 + ["okay"] * 12 + ["poor"] * 9)
    ]
    splits = assign_splits(rows, {})
    assert sum(v == "holdout" for v in splits.values()) == 10
    for lab, n in (("great", 3), ("okay", 4), ("poor", 3)):
        assert sum(splits[r["company_id"]] == "holdout" for r in rows if r["label"] == lab) == n
    again = assign_splits(rows, {"f0": "holdout"})
    assert again["f0"] == "holdout"  # a firm keeps its split on a re-import


def test_label_session_sample_spans_score_bands():
    from tripwire.labels import pick_sample

    pool = [type("A", (), {"score": float(s)})() for s in range(70, 0, -1)]
    picks = pick_sample(pool, 7)
    scores = sorted((a.score for a in picks), reverse=True)
    assert len(picks) == 7 and scores[0] > 60 and scores[-1] <= 10


def test_label_session_rejects_bad_values(tmp_path, monkeypatch):
    from tripwire import labels

    monkeypatch.setattr(labels, "LABELS_DIR", tmp_path)
    cfg = type("C", (), {"name": "x"})()
    labels.key_for(tmp_path / "s.csv").write_text(
        "row_id,company_id,name,rank,score,group\n1,id1,Acme Harbor,3,70,top20\n2,id2,Acme Holdings,40,20,sample_26_150\n"
    )
    sheet = tmp_path / "s.csv"
    sheet.write_text(
        "firm,label,verdict,opener_ok,reason,row_id\nAcme Harbor,great,accept,y,fits,1\nAcme Holdings,meh,maybe,x,,2\n,,,,,3\n"
    )
    rows, errors = labels.read_session(cfg, sheet)
    assert [r["company_id"] for r in rows] == ["id1"] and rows[0]["group"] == "top20"
    assert len(errors) == 1 and "label 'meh'" in errors[0] and "verdict 'maybe'" in errors[0]
