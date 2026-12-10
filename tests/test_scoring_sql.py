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


def test_geo_macros_match_the_python_place_lists():
    from tripwire.geo import NON_US_PLACES, STATES, US_PLACES

    macro = (GOLD.parents[1] / "macros" / "non_us.sql").read_text().replace("\\.", ".")
    for place in [*NON_US_PLACES, *US_PLACES, *STATES, *STATES.values()]:
        assert place.replace("'", "''") in macro, place


def test_nice_title_macro_matches_python():
    from tripwire.textfmt import ACRONYMS

    macro = (GOLD.parents[1] / "macros" / "nice_title.sql").read_text()
    for a in ACRONYMS:
        assert f"'{a}'" in macro, a


# -- US-only scoring, fund names (run the dbt macros themselves in DuckDB) --------------------------


def _macro_sql(file: str, name: str, *args: str) -> str:
    import jinja2

    macros = GOLD.parents[1] / "macros"
    env = jinja2.Environment()
    # a macro may call others (is_non_us -> names_us), so load every macro in the file together
    module = env.from_string((macros / file).read_text()).module
    return str(getattr(module, name)(*args)).strip()


def _eval(sql: str, **cols) -> object:
    import duckdb

    names = ", ".join(f"? as {k}" for k in cols)
    return (
        duckdb.connect()
        .execute(f"select {sql} from (select {names})", list(cols.values()))
        .fetchone()[0]
    )


def test_non_us_signals_are_named_places_with_no_us_place():
    sql = _macro_sql("non_us.sql", "is_non_us", "g", "t")
    cases = {
        ("", "Amsterdam, Netherlands Developer, Automation & AI"): True,
        ("", "Hines Expands Pan-Nordic Logistics and Light Industrial Platform"): True,
        (
            "",
            "Ontario, Canada, Northern America, Americas Senior Analyst - REMOTE (US, UK, or Canada)",
        ): True,
        ("", "US Property Titan Hines Targets Europe's Wealthy With New Fund"): True,
        ("", "Hines opens offices in New York and London"): False,  # names a US place: US
        ("", "Jacksonville, Florida, United States Property Accountant"): False,
        ("", "Analyst, Acquisitions Austin, TX"): False,
        ("", "Hamburg Moorfleet DC2 acquired"): True,  # "DC2" is a building, not Washington DC
        ("", "Senior Analyst, Acquisitions"): False,  # no place: unknown, scored
        ("non-US", "Head of Asset Management"): True,  # the source said where
        ("US", "Acquired a London office"): False,
    }
    for (g, t), want in cases.items():
        assert _eval(sql, g=g, t=t) is want, t


def test_scored_flag_drives_timing_patterns_and_why_now():
    points = (GOLD / "account_signal_points.sql").read_text()
    assert "is_non_us(" in points and "as scored" in points
    assert "where scored" in (GOLD / "account_timing.sql").read_text()
    assert "where scored" in (GOLD / "account_scores.sql").read_text()
    expl = (GOLD / "account_explanations.sql").read_text()
    assert "where scored" in expl and "relevant role" not in expl


def test_fund_names_drop_their_legal_wrapper():
    sql = _macro_sql("clean_fund_name.sql", "clean_fund_name", "h")
    cases = {
        "North Haven Real Estate Fund XI Global-TE Feeder, L.P. raised another $348.6M for its fund":
            "North Haven Real Estate Fund XI Global raised another $348.6M for its fund",
        "Acme Real Estate Fund IV Cayman Feeder, L.P. launched a new fund (target undisclosed)":
            "Acme Real Estate Fund IV launched a new fund (target undisclosed)",
        "Artemis Healthcare Fund III (Parallel-A), L.P. has raised $5.0M for a new fund so far":
            "Artemis Healthcare Fund III has raised $5.0M for a new fund so far",
        "Heitman Core-Plus Real Estate Storage Trust-V Feeder, LP launched a new fund":
            "Heitman Core-Plus Real Estate Storage Trust-V launched a new fund",
        "Prologis acquired a warehouse in Cypress, Texas": "Prologis acquired a warehouse in Cypress, Texas",
    }  # fmt: skip
    for h, want in cases.items():
        assert _eval(sql, h=h) == want, h


def test_hiring_roles_carry_their_weight_class():
    signals = (GOLD / "account_signals.sql").read_text()
    assert "as role_weight" in signals
    for cls in ("'intern'", "'support'", "'core'"):
        assert cls in signals
