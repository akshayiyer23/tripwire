from pathlib import Path

import httpx

from tripwire.config import Exclusion, load_config, normalize_name
from tripwire.http import HttpClient
from tripwire.models import Company
from tripwire.sources.edgar_universe import (
    build_universe,
    is_excluded,
    parse_sic_atom,
    parse_tickers,
    read_seed_csv,
)

# All company names below that aren't public EDGAR filers are fictional.


def test_parse_sic_atom(fixture_text):
    rows = parse_sic_atom(fixture_text("edgar_sic_6798_page.xml"))
    assert len(rows) == 10
    first = rows[0]
    assert first["cik"] == "0001700461"
    assert first["name"] == "1st stREIT Office Inc."
    assert first["sic"] == "6798"
    assert all(len(r["cik"]) == 10 for r in rows)


def test_parse_tickers_keeps_first_ticker_per_cik(fixture_json):
    by_cik = parse_tickers(fixture_json("edgar_tickers_exchange.json"))
    assert by_cik["0001577670"]["ticker"] == "LADR"  # not the preferred share LADR-PA
    assert by_cik["0001497770"]["ticker"] == "WD"


def test_normalize_name():
    assert normalize_name("ACME REALTY CORP") == "acme realty"
    assert normalize_name("Zeta, Inc.") == "zeta"
    assert normalize_name("Orchard Group") == "orchard"


def test_exclusion_by_ticker_and_name_prefix():
    ex = [
        Exclusion(name="Acme Partners"),
        Exclusion(name="Zeta", ticker="ZETA"),
        Exclusion(name="Orchard Realty", ticker="ORC"),
    ]
    assert is_excluded(Company("Acme Partners Realty", "seed"), ex)
    assert is_excluded(Company("ZETA, Inc.", "edgar", ticker="ZETA"), ex)
    assert is_excluded(Company("Something Renamed Corp", "edgar", ticker="ORC"), ex)
    assert is_excluded(Company("ORCHARD REALTY CORP", "edgar"), ex)
    # Prefix must be a whole word: "Acme Partnership Fund" is a different firm.
    assert not is_excluded(Company("Acme Partnership Fund", "seed"), ex)
    assert not is_excluded(Company("Ladder Capital", "seed", ticker="LADR"), ex)


def test_read_seed_csv(tmp_path: Path):
    p = tmp_path / "seed.csv"
    p.write_text(
        "name,domain,company_type,employees,hq_state,ticker,careers_url,notes\n"
        "Acme Realty,ACME.com,re_private_equity,250,NY,,,\n"
        ",missing-name.com,reit,,,,,\n"
        "Beta REIT,beta.com,reit,unknown,,bta,,\n"
    )
    rows = read_seed_csv(p)
    assert [r.name for r in rows] == ["Acme Realty", "Beta REIT"]
    assert rows[0].domain == "acme.com" and rows[0].employees == 250
    assert rows[1].employees is None  # never guess a number
    assert rows[1].ticker == "BTA"


def _mock_edgar(fixture_text, fixture_json):
    atom = fixture_text("edgar_sic_6798_page.xml")
    tickers = fixture_json("edgar_tickers_exchange.json")

    def handler(request: httpx.Request) -> httpx.Response:
        if "company_tickers_exchange" in str(request.url):
            return httpx.Response(200, json=tickers)
        return httpx.Response(200, text=atom)

    return httpx.MockTransport(handler)


def test_build_universe_merges_excludes_and_pilots(tmp_path, fixture_text, fixture_json):
    cfg = load_config("example")
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "name,domain,company_type,employees,hq_state,ticker,careers_url,notes\n"
        "Ladder Capital,laddercapital.com,cre_lender,,NY,LADR,,\n"
        "Orchard Group,orchard.example,re_private_equity,,GA,,,\n"
        "Acme Realty,acme.example,re_private_equity,,,,,\n"
    )
    cfg.universe.seed_csvs = [str(seed)]
    cfg.universe.exclude = [Exclusion(name="Orchard Group")]
    transport = _mock_edgar(fixture_text, fixture_json)
    http = HttpClient(tmp_path / "cache", "test-agent", transport=transport)

    full = build_universe(cfg, http)
    names = {c.name for c in full.companies}
    assert "Orchard Group" not in names
    assert [c.name for c in full.excluded] == ["Orchard Group"]
    ladder = next(c for c in full.companies if c.name == "Ladder Capital")
    assert ladder.cik == "0001577670" and ladder.company_type == "cre_lender"
    # Only one EDGAR row in the fixture page has a current ticker (AB Commercial ... -> ABCRE).
    assert full.stats["edgar_listed_reits"] == 1

    cfg.output.pilot_size = 2
    pilot = build_universe(cfg, http, pilot=True)
    assert [c.name for c in pilot.companies] == ["Ladder Capital", "Acme Realty"]
    assert all(c.is_pilot for c in pilot.companies)
