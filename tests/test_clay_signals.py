"""Clay signals import: the rules each job and news item goes through. Fictional firms; no network."""

from datetime import date

from tripwire import clay_signals as C

RUN = date(2026, 12, 7)
TITLES = ["chief financial officer", "chief operating officer", "chief investment officer",
          "head of asset management", "chief executive officer"]  # fmt: skip
ACME = C.Firm("cik:1", "ACME HARBOR REALTY TRUST INC", "AHR", "Acme Harbor Realty Trust")


def ev(
    summary, type_="deal", d="2026-11-01", url="https://news.example/1", country="US", city=None
):
    return {"type": type_, "summary": summary, "date": d, "sourceUrl": url, "country": country,
            "city": city}  # fmt: skip


def judge(e):
    return C.judge_event(e, ACME, RUN, TITLES)


# -- jobs --------------------------------------------------------------------------------


def test_corporate_roles_kept_property_roles_dropped():
    assert C.classify_job("Senior Analyst/Associate, Investor Relations")[0] == "investor_relations"
    assert (
        C.classify_job("Vice President, Commercial Asset Management")[0]
        == "asset_portfolio_management"
    )
    assert C.classify_job("Associate, Fund Controller")[0] == "fund_corporate_finance"
    assert C.classify_job("Senior Network Engineer")[0] == "data_tech"
    assert C.classify_job("IT Field Specialist")[0] == "data_tech"
    for t in ("Maintenance Technician", "Inside Sales Representative, Leasing", "Union Porter",
              "Resident Manager", "Store Operations Associate", "High Reach Forklift",
              "Administrative Assistant", "Facilities Coordinator", "Superintendent I"):  # fmt: skip
        cat, why = C.classify_job(t)
        assert cat is None and why.startswith("property-level role"), t
    assert C.classify_job("Paid Media Specialist") == (None, "not a corporate role on the list")


def test_job_dates():
    assert C.job_date("unknown", RUN, False) == (None, "low", "")  # first seen today
    assert C.job_date("2026-12-01", RUN, False)[0] == date(2026, 12, 1)
    assert "future" in C.job_date("2026-12-20", RUN, False)[2]
    assert "older than 90 days" in C.job_date("2026-08-01", RUN, False)[2]
    assert C.job_date("2026-12-01", RUN, True) == (None, "low", "")  # discarded anchor


def test_bad_date_anchor_when_every_date_is_ancient():
    old = [{"postedDate": "2026-01-23"}, {"postedDate": "2026-02-16"}]
    assert C.bad_date_anchor(old, RUN)
    assert not C.bad_date_anchor(old + [{"postedDate": "2026-12-01"}], RUN)
    assert not C.bad_date_anchor([{"postedDate": "unknown"}], RUN)


# -- news -----------------------------------------------------------------------------------


def test_drops_no_url_old_and_future():
    assert (
        judge({**ev("Acme Harbor acquired a building."), "sourceUrl": None}).reason
        == "no sourceUrl"
    )
    assert "dated" in judge(ev("Acme Harbor acquired a building.", d="2026-09-07")).reason
    assert judge(ev("Acme Harbor acquired a building.", d="2026-09-08")).keep
    assert "future" in judge(ev("Acme Harbor acquired a building.", d="2026-12-20")).reason


def test_small_sales_and_financings_are_dropped():
    assert (
        judge(ev("Acme Harbor sold a retail center for $20 million.")).reason
        == "a sale under $100M"
    )
    assert judge(ev("Acme Harbor completed the sale of its UK portfolio.")).reason == (
        "a sale, no amount given"
    )
    fin = (
        "A joint venture between Acme Harbor and Partner secured a $75.5 million construction loan."
    )
    assert judge(ev(fin)).reason == "a financing under $100M"
    lender = "Acme Harbor provided a $58.7 million refinancing loan for an industrial portfolio."
    assert (
        judge(ev(lender)).keep and judge(ev(lender)).label == "acquisition"
    )  # a lender's own deal
    other = "Brookdale opened a new community in Ohio."
    assert "another company is the actor" in judge(ev(other)).reason


def test_big_sales_and_financings_are_capital_to_redeploy_at_half_weight():
    v = judge(
        ev("Acme Harbor agreed to sell a 49% interest in an office tower for $722.5 million.")
    )
    assert (v.keep, v.label, v.weight) == (True, "capital_redeploy", 0.5)
    assert "added back" in v.reason
    fin = judge(ev("Acme Harbor completed a $135.0 million mortgage refinancing."))
    assert fin.label == "capital_redeploy"
    # The firm as the seller in someone else's sentence
    sold = judge(
        ev(
            "Brookdale completed its acquisition from Acme Harbor of 17 communities for $157 million."
        )
    )
    assert sold.label == "capital_redeploy" and "seller" in sold.reason


def test_firm_as_actor_variants():
    assert C.firm_is_actor("AHR acquired a building", ACME)  # ticker
    assert C.firm_is_actor("A joint venture between Acme Harbor and X formed", ACME)
    assert C.firm_is_actor("An Acme Harbor affiliate acquired the Owl Apartments", ACME)
    assert C.firm_is_actor("LEO Capital, an Acme Harbor subsidiary, acquired a property", ACME)


def test_fund_close_is_rechecked_against_the_summary():
    fund = "Acme Harbor launched Acme Credit, a debt platform anchored with $250 million."
    assert judge(ev(fund, type_="fund_close")).label == "fund_close"
    jv = (
        "Acme Harbor completed its initial investment in Acme Canada, LP, a Canadian joint venture."
    )
    v = judge(ev(jv, type_="fund_close", country="non-US"))
    assert v.keep and v.label == "acquisition" and v.reason == "relabeled from fund_close"


def test_new_leaders():
    real = judge(ev("Acme Harbor named Pat Doe Executive Vice President - Chief Investment Officer.",
                    type_="new_leader"))  # fmt: skip
    assert real.keep and real.leader_title == "Chief Investment Officer"  # not "President"
    again = judge(
        ev("Acme Harbor reappointed Pat Doe as Chief Executive Officer.", type_="new_leader")
    )
    assert again.reason == "reappointment, not a new person"
    sub = judge(ev("Acme Harbor named Pat Doe Chief Executive Officer of Vantage Group Holdings Ltd.",
                   type_="new_leader"))  # fmt: skip
    assert "subsidiary or region" in sub.reason
    region = judge(
        ev("Acme Harbor promoted Pat Doe to President of the Arizona Region.", type_="new_leader")
    )
    assert "subsidiary or region" in region.reason
    later = judge(ev("Acme Harbor appointed President Pat Doe Chief Executive Officer effective "
                     "June 30, 2027.", type_="new_leader", d="2026-12-01"))  # fmt: skip
    assert later.keep and later.weight == 0.5


def test_same_day_deals_from_one_release_collapse():
    evs = [C.ClayEvent("cik:1", "acquisition", f"deal {i}", f"Acme Harbor acquired site {i} for ${i}0 million.",
                       "https://news.example/q3", date(2026, 10, 21), 1.0, "US", city)
           for i, city in enumerate(["Miami", "Dallas", "Denver"], 1)]  # fmt: skip
    evs.append(C.ClayEvent("cik:1", "acquisition", "other", "Acme Harbor acquired a mall.",
                           "https://news.example/other", date(2026, 10, 21), 1.0, "US", "Ohio"))  # fmt: skip
    out = C.collapse(evs, ACME)
    assert len(out) == 2
    merged = next(e for e in out if e.n_merged == 3)
    assert "3 deals in one release (Miami, Dallas, Denver)" in merged.headline
    assert merged.summary.endswith("$30 million.")  # the biggest deal's summary is kept


def test_dedupe_against_existing_signals():
    e = C.ClayEvent(
        "cik:1", "acquisition", "h", "s", "https://sec.gov/x", date(2026, 11, 10), 1.0, "US", None
    )
    assert "same URL" in C.is_duplicate(
        e, [("cik:9", "acquisition_or_fund_close", date(2026, 1, 1), "https://sec.gov/x")]
    )
    near = [("cik:1", "acquisition_or_fund_close", date(2026, 11, 16), "https://other")]
    assert "within 7 days" in C.is_duplicate(e, near)
    far = [("cik:1", "acquisition_or_fund_close", date(2026, 11, 30), "https://other")]
    assert C.is_duplicate(e, far) is None
    leader = [("cik:1", "new_leader", date(2026, 11, 10), "https://other")]
    assert C.is_duplicate(e, leader) is None  # different type


def test_geography_from_the_country_field_then_the_words():
    assert C.event_geography({"country": "non-US", "summary": "x"}) == "non-US"
    assert (
        C.event_geography({"country": "unknown", "city": "Hamburg", "summary": "Acme bought DC2"})
        == "non-US"
    )
    assert C.event_geography({"country": "unknown", "summary": "Acme bought 43 homes"}) == "unknown"
    assert (
        C.event_geography({"country": None, "summary": "Acme bought a site in Plymouth, England"})
        == "non-US"
    )
