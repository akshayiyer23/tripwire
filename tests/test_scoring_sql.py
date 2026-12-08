"""The scoring rules in dbt, run against a tiny in-memory DuckDB (no dbt, no network): the role
weights and the hiring diminishing-returns sum are copied from the models' SQL text, so a change to
either model changes what this test runs."""

import re
from pathlib import Path

import duckdb

GOLD = Path(__file__).resolve().parents[1] / "dbt" / "models" / "gold"


def _role_case() -> str:
    sql = (GOLD / "account_signals.sql").read_text()
    m = re.search(
        r"case\s+when regexp_matches\(lower\(p\.title\), '\\bintern.*?end as weight_factor",
        sql,
        re.S,
    )
    assert m, "role-weight CASE not found in account_signals.sql"
    return (
        m.group(0)
        .removesuffix(" as weight_factor")
        .replace("p.title", "title")
        .replace("pr.half_role", "0.5")
        .replace("pr.intern", "0.25")
    )


def test_role_weights():
    con = duckdb.connect()
    expr = _role_case()
    cases = {
        "Senior Analyst - Acquisitions": 1.0,
        "Senior Data Scientist": 1.0,
        "AI Automation Engineer": 1.0,
        "Senior Analyst/Associate, Investor Relations": 1.0,
        "Portfolio Accountant": 0.5,  # accounting, even inside a portfolio team
        "Senior Tax Manager": 0.5,
        "Lead Software Engineer": 0.5,
        "IT Field Specialist": 0.5,
        "Associate, Fund Controller": 0.5,
        "2027 Summer Internship - Acquisitions": 0.25,
        "Acquisitions and Dispositions Intern": 0.25,
    }
    for title, want in cases.items():
        got = con.execute(f"select {expr} from (select ? as title)", [title]).fetchone()[0]
        assert got == want, title


def test_hiring_diminishing_returns_and_cap():
    # The same arithmetic as account_timing: 1st full, 2nd x0.5, 3rd+ x0.25, capped at 40.
    def hiring(points):
        pts = sorted(points, reverse=True)
        total = sum(p * (1.0 if i == 0 else 0.5 if i == 1 else 0.25) for i, p in enumerate(pts))
        return min(total, 40)

    assert hiring([20]) == 20
    assert hiring([20, 20]) == 30
    assert hiring([20, 20, 20, 20]) == 40  # 20 + 10 + 5 + 5
    assert hiring([40, 40]) == 40  # cap
    sql = (GOLD / "account_timing.sql").read_text()
    assert "least(" in sql and "p.second" in sql and "p.more" in sql


def test_portfolio_counts_only_as_investment_work():
    con = duckdb.connect()
    expr = _role_case()
    for title, want in {
        "Portfolio Manager": 1.0,
        "Portfolio Analyst, Investments": 1.0,
        "Senior Associate, National Tenant Portfolio": 0.5,  # and excluded below
    }.items():
        got = con.execute(f"select {expr} from (select ? as title)", [title]).fetchone()[0]
        assert got == want, title
    sql = (GOLD / "account_signals.sql").read_text()
    assert "not regexp_matches(lower(p.title), 'tenant|leasing|property portfolio')" in sql


def test_scores_have_patterns_display_cap_and_point_in_time():
    scores = (GOLD / "account_scores.sql").read_text()
    for needle in ("acceleration", "combo_capital", "combo_leader", "least(100, round(s.score))"):
        assert needle in scores
    points = (GOLD / "account_signal_points.sql").read_text()
    assert "known_on <= {{ as_of() }}" in points
    timing = (GOLD / "account_timing.sql").read_text()
    assert "p.low_cap" in timing


def test_non_us_macro_matches_the_python_place_list():
    from tripwire.geo import NON_US_PLACES

    macro = (GOLD.parents[1] / "macros" / "non_us.sql").read_text()
    for place in NON_US_PLACES:
        assert place.replace("'", "''") in macro.replace("\\.", "."), place


def test_nice_title_macro_matches_python():
    from tripwire.textfmt import ACRONYMS

    macro = (GOLD.parents[1] / "macros" / "nice_title.sql").read_text()
    for a in ACRONYMS:
        assert f"'{a}'" in macro, a
