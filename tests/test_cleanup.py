"""Dashboard cleanup: discovered firms named from their funds' filings, today's rules applied to firms
already accepted, SEC names with lost punctuation, non-US universe firms, EDGAR state tags in
headlines, and site tables that drop rows a publish no longer has. Made-up names, no network."""

import json

import pytest

from tripwire import discovery as dv
from tripwire import publish as pb
from tripwire.http import Response
from tripwire.llm.copy import display_name


@pytest.mark.parametrize(
    ("fund", "sponsor"),
    [
        ("Acme & Steers Income Opportunities REIT, Inc.", "Acme & Steers"),
        ("Grey Oaks Multifamily Capital Fund I, LLC", "Grey Oaks Multifamily Capital"),
        ("Specialized Multifamily Partners U.S. Fund II, L.P.", "Specialized Multifamily Partners"),
        ("Town Lane Real Estate Opportunities Fund II-A LP", "Town Lane"),
        ("Doliver Real Estate Fund I, LP", "Doliver Real Estate"),  # never cut down to one word
        (
            "Reverence Capital Partners Real Estate Solutions Fund I (Fund VII), L.P.",
            "Reverence Capital Partners",
        ),
        ("EVERVIEW PARTNERS REAL ESTATE FUND A, L.P.", "Everview Partners"),
        ("Capital Square Apartment REIT, Inc.", "Capital Square"),
        ("Acme Capital Tulsa BTR DST", "Acme Capital"),
        ("Sunrise Income Fund, LLC\\DE", "Sunrise"),
    ],
)
def test_sponsor_name_from_a_funds_legal_name(fund, sponsor):
    assert dv.sponsor_from_fund(fund) == sponsor


def test_the_most_used_name_wins_and_dsts_vote_but_never_name_the_firm():
    funds = ["Acme Lakeside Residential Partners, L.P.", "Acme Capital Development Partners Fund III, L.P.",
             "Acme Capital Tulsa BTR DST", "Acme Capital (Union - Kansas City, MO) DST"]  # fmt: skip
    assert dv.name_from_funds("acme", funds) == "Acme Capital"
    assert dv.name_from_funds("acme", ["Zenith Value Fund II, LP"]) is None  # someone else's fund
    assert (
        dv.name_from_funds("american", ["American Strategic Value Realty Fund, LP"]) is None
    )  # generic


@pytest.mark.parametrize(
    ("key", "name", "funds", "cik", "domain", "want"),
    [
        (
            "acme",
            "Acme",
            ["Acme Multifamily Capital Fund I, LLC"],
            False,
            False,
            ("accepted", "Acme Multifamily Capital"),
        ),
        (
            "bell",
            "Bell",
            ["Bell Value-Add Fund IX, L.P."],
            False,
            False,
            ("review", "Bell"),
        ),  # one generic word
        (
            "fisyn",
            "Fisyn",
            ["FISYN Value Add Fund LLC"],
            False,
            True,
            ("accepted", "Fisyn"),
        ),  # its website confirms it
        (
            "cs1031",
            "Cs1031",
            [
                "CS1031 Texas Active Living New Braunfels, DST",
                "Capital Square Apartment REIT, Inc.",
            ],
            False,
            False,
            ("rejected", "Cs1031"),
        ),
        (
            "elliott",
            "Elliott",
            ["2601 Elliott Ave REIT, LLC", "CP Investment IX REIT 4, LLC"],
            False,
            False,
            ("rejected", "Elliott"),
        ),
        (
            "rpc26",
            "Rpc26",
            ["RPC26 Kensington Boise Lenders LLC"],
            False,
            False,
            ("rejected", "Rpc26"),
        ),
        (
            "reef",
            "Reef",
            ["Reef Lenders LLC", "Reef Capital Partners Fund II LLC", "Reef Value Fund LLC"],
            False,
            True,
            ("review", "Reef"),
        ),
        (
            "tpg japan",
            "TPG Japan Realty Value II LLC",
            ["TPG Japan Realty Value II LLC", "TPG AG Realty Fund LLC"],
            False,
            False,
            ("rejected", "TPG Japan Realty Value II LLC"),
        ),
        (
            "nuveen",
            "Nuveen Farmland REIT",
            ["Nuveen Farmland REIT"],
            True,
            False,
            ("rejected", "Nuveen Farmland REIT"),
        ),
        (
            "frex",
            "ACME CREDIT PROPERTY TRUST",
            ["ACMX Series II DST", "ACMX DB Series I DST"],
            True,
            False,
            ("accepted", "ACME CREDIT PROPERTY TRUST"),
        ),  # files its own 8-Ks
        (
            "eastham capital",
            "Eastham Capital VII, LLC",
            ["Eastham Capital VII, LLC"],
            False,
            False,
            ("accepted", "Eastham Capital"),
        ),
    ],
)
def test_todays_rules_on_an_accepted_firm(key, name, funds, cik, domain, want):
    status, _why, shown = dv.recheck(key, name, funds, cik, domain)
    assert (status, shown) == want


def test_a_street_address_is_one_property():
    from tripwire.vehicles import single_asset_reason

    assert single_asset_reason("2601 Elliott Ave REIT, LLC")
    assert single_asset_reason("100 N. Main Street Partners LLC")
    assert not single_asset_reason("Acme 2021 Investors, LLC")  # a year, not an address


def test_sec_names_that_lost_their_punctuation():
    assert (
        display_name("MID AMERICA APARTMENT COMMUNITIES INC")
        == "Mid-America Apartment Communities (MAA)"
    )
    assert display_name("ALEXANDERS INC") == "Alexander's"
    assert (
        display_name("MID-CON PROPERTIES") == "Mid-Con Properties"
    )  # "MID" is a word, not an acronym


def test_a_universe_firm_with_a_non_us_address_is_left_out(monkeypatch):
    from tripwire.config import Config, Seller
    from tripwire.sources import edgar_universe as eu

    monkeypatch.setattr(eu, "fetch_sic_companies", lambda http, sic: [
        {"cik": "1", "name": "ACME REIT", "state": "TX", "sic": "6798"},
        {"cik": "2", "name": "MAPLE LEAF REAL ESTATE INVESTMENT TRUST", "state": None, "sic": "6798"},
    ])  # fmt: skip
    monkeypatch.setattr(eu, "fetch_tickers", lambda http: {})

    class Http:
        def get(self, url, **kw):
            return Response(
                200,
                json.dumps(
                    {
                        "addresses": {
                            "business": {
                                "stateOrCountry": None,
                                "isForeignLocation": 1,
                                "countryCode": "A6",
                            }
                        }
                    }
                ),
                url,
                False,
            )

    cfg = Config(name="t", seller=Seller(pitch="x"))
    cfg.universe.edgar_require_ticker = False
    res = eu.build_universe(cfg, Http())
    assert [c.name for c in res.companies] == ["ACME REIT"] and res.stats["non_us"] == 1
    assert res.excluded == []  # not an exclusion (those are customers / do-not-contact)


def test_edgar_state_tags_come_off_fund_headlines():
    from pathlib import Path

    import duckdb
    import jinja2

    macro = jinja2.Environment().from_string(
        (Path(__file__).resolve().parents[1] / "dbt" / "macros" / "clean_fund_name.sql").read_text()
    )
    sql = str(macro.module.clean_fund_name("h")).strip()
    h = "Sunrise Income Fund, LLC\\DE has raised $1.8M for a new fund so far (target undisclosed)."
    assert duckdb.connect().execute(f"select {sql} from (select ? as h)", [h]).fetchone()[0] == (
        "Sunrise Income Fund has raised $1.8M for a new fund so far (target undisclosed)."
    )


def test_a_site_table_drops_rows_this_publish_no_longer_has(monkeypatch):
    calls = []

    class Sb:
        def upsert(self, table, rows, schema="public", on_conflict=None):
            calls.append(("upsert", table, len(rows)))

        def delete(self, table, filters, schema="public"):
            calls.append(("delete", table, filters))

    monkeypatch.setattr(pb, "client", lambda: Sb())
    p = pb.Payload("20261211T000000Z")
    p.tables = {
        "source_health": [{"source": "jobs:workday"}, {"source": "tenk:lender"}],
        "weights": [],
    }
    pb.push(p)
    assert ("delete", "source_health", {"source": 'not.in.("jobs:workday","tenk:lender")'}) in calls
    assert not any(c[0] == "delete" and c[1] == "weights" for c in calls)  # empty: never wiped


def test_farmland_and_timber_reits_are_tagged_from_their_10k_and_never_scored():
    from pathlib import Path

    from tripwire import snapshot
    from tripwire.sources.edgar_10k import classify_focus

    assert classify_focus(0, 0, {"farmland": 120, "timber": 3}, 10) == "farmland"
    assert classify_focus(0, 0, {"timber": 200}, 20) == "timber"
    assert (
        classify_focus(0, 0, {"farmland": 30}, 400) is None
    )  # an apartment REIT mentioning irrigation
    fit = (
        Path(__file__).resolve().parents[1] / "dbt" / "models" / "gold" / "account_fit.sql"
    ).read_text()
    assert "not in ('farmland', 'timber')" in fit
    assert "tenk_facts_v4" in snapshot.CACHE_PARTS  # the daily run gets the new counts
