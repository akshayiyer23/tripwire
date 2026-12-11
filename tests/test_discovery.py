"""Discovery on made-up filings: dedupe (feeder / main / sponsor), the fit filter, privacy."""

from tripwire.config import Config, Seller
from tripwire.discovery import (
    Candidate,
    Known,
    Vehicle,
    decide,
    facts_for,
    group,
    rule_reject,
    sponsor_key,
)
from tripwire.llm.classify_firms import FirmLabel, supported

CFG = Config(name="t", seller=Seller(pitch="x"))


def v(
    name,
    cik="1",
    source="form_d",
    state="IL",
    address=None,
    offering=50e6,
    industry="Pooled Investment Fund",
    filed="2026-11-01",
):
    return Vehicle(name, cik, source, f"https://sec.example/{cik}", filed, state, "a",
                   offering=offering, industry=industry, address=address)  # fmt: skip


def test_feeder_main_and_parallel_collapse_to_one_sponsor():
    names = [
        "Acmeton Core-Plus Real Estate Storage Trust-V Feeder, LP",
        "Acmeton Core-Plus Real Estate Storage Trust-V, LP",
        "Acmeton Value-Add Fund III Parallel (Offshore) L.P.",
        "ACMETON REAL ESTATE FUND IX, LLC",
    ]
    assert {sponsor_key(n) for n in names} == {"acmeton"}
    groups = group([v(n, cik=str(i)) for i, n in enumerate(names)])
    assert len(groups) == 1 and len(groups[0].vehicles) == 4


def test_generic_names_and_common_first_words():
    assert sponsor_key("U.S. Real Estate Investment Fund, LLC") is None  # nothing names a sponsor
    assert sponsor_key("Bridge Investment Group Holdings Inc.") == "bridge investment"
    assert sponsor_key("Bridge Industrial Fund II") == "bridge industrial"  # not the same firm
    assert sponsor_key("The Harborview Multifamily Fund II LP") == "harborview"


def test_same_address_joins_an_unnamed_vehicle_to_its_sponsor():
    named = v("Larkspur Value-Add Fund II LP", cik="10", address="100 main st 60601")
    generic = v("U.S. Real Estate Investment Fund, LLC", cik="11", address="100 main st 60601")
    other = v("U.S. Real Estate Investment Fund, LLC", cik="12", address="9 elm st 10001")
    groups = group([named, generic, other])
    assert sorted(len(g.vehicles) for g in groups) == [1, 2]


def test_known_sponsors_are_dropped():
    known = Known(ciks={"99"}, domains={"acmeton.com"}, keys={"acmeton"}, names=set())
    c = group([v("Acmeton Income Fund IV, LP")])[0]
    assert known.matches(c)
    filer = group([v("Somerset REIT Inc", cik="99", source="edgar_8k")])[0]
    assert known.matches(filer)  # same CIK as a universe firm


def test_rules_reject_non_us_small_and_non_real_estate():
    assert rule_reject(group([v("Larkspur Fund I", state="L2")])[0], 10e6).startswith("non-US")
    assert rule_reject(group([v("Larkspur Real Estate Fund I", offering=3e6)])[0], 10e6).startswith(
        "small"
    )
    assert rule_reject(
        group([v("Larkspur Growth Fund I", industry="Other Technology")])[0], 10e6
    ).startswith("not real estate")
    assert rule_reject(group([v("Larkspur Real Estate Fund I")])[0], 10e6) is None


def lab(kind, conf=0.9, us=True, sponsor=None):
    return FirmLabel(
        index=0, firm_type=kind, us_hq=us, confidence=conf, reason="test", sponsor_name=sponsor
    )


def test_fit_decision_brokers_and_non_cre_rejected_low_confidence_reviewed():
    def status(label):
        c = Candidate("xylo", "Xylo Partners")  # a one-word name with no website goes to review
        decide(c, label, CFG)
        return c.status, c.reason

    assert status(lab("re_private_equity"))[0] == "accepted"
    assert status(lab("cre_broker")) == ("rejected", "cre broker: test")
    assert status(lab("non_cre"))[0] == "rejected"
    assert status(lab("title_or_insurance"))[0] == "rejected"
    assert status(lab("cre_lender"))[0] == "rejected"  # lenders-only are not in discovery's ICP
    assert status(lab("re_investment_manager", conf=0.55))[0] == "review"
    assert status(lab("unclear", conf=0.9))[0] == "review"
    assert status(lab("reit", us=False))[0] == "rejected"


def test_classifier_may_only_name_a_sponsor_it_was_shown():
    facts = "Funds: Larkspur Value-Add Fund II LP"
    assert supported("Larkspur", facts) and not supported("Larkspur Capital Management", facts)


def test_facts_for_the_classifier_hold_no_people():
    c = group([v("Larkspur Value-Add Fund II LP")])[0]
    c.vehicles[0].entities.append("Larkspur Fund II GP, LLC")
    text = facts_for(c)
    assert "Larkspur" in text and "GP, LLC" not in text  # related persons are never sent


FORM_D = """<?xml version="1.0"?><edgarSubmission><primaryIssuer><entityName>Larkspur Value-Add Fund II LP</entityName>
<issuerAddress><street1>100 Main St</street1><city>Chicago</city><stateOrCountry>IL</stateOrCountry><zipCode>60601</zipCode></issuerAddress></primaryIssuer>
<relatedPersonsList>
<relatedPersonInfo><relatedPersonName><firstName>Jordan</firstName><lastName>Example</lastName></relatedPersonName></relatedPersonInfo>
<relatedPersonInfo><relatedPersonName><firstName>N/A</firstName><lastName>Larkspur Fund II GP, LLC</lastName></relatedPersonName></relatedPersonInfo>
</relatedPersonsList>
<offeringData><industryGroup><industryGroupType>Pooled Investment Fund</industryGroupType>
<investmentFundInfo><investmentFundType>Other Investment Fund</investmentFundType></investmentFundInfo></industryGroup>
<offeringSalesAmounts><totalOfferingAmount>75000000</totalOfferingAmount><totalAmountSold>20000000</totalAmountSold></offeringSalesAmounts>
</offeringData></edgarSubmission>"""


class _Resp:
    ok, status, text = True, 200, FORM_D


class _Http:
    def get(self, *a, **k):
        return _Resp()


def test_form_d_keeps_company_entities_never_people():
    from tripwire.discovery import read_form_d

    veh = v("Larkspur Value-Add Fund II LP")
    read_form_d(_Http(), veh)
    assert veh.entities == ["Larkspur Fund II GP, LLC"]  # the person is never kept
    assert veh.offering == 75e6 and veh.address == "100 main st 60601"
    c = group([veh])[0]
    assert c.name == "Larkspur"  # a GP named after the fund doesn't name the firm: the brand does


def test_discovery_table_has_no_person_columns():
    from tripwire.db import BRONZE_DDL

    ddl = BRONZE_DDL[BRONZE_DDL.index("bronze.raw_discovered") :].split(");")[0].lower()
    assert not any(
        w in ddl for w in ("person", "first_name", "last_name", "email", "phone", "linkedin")
    )


def test_domain_check_wants_the_brand_as_whole_words_and_real_estate_terms():
    from tripwire.discovery import domain_guessable, names_brand

    assert not names_brand(
        "Target. Expect more. Pay less. Shop office supplies and homes.", "ta realty"
    )
    assert names_brand("TA Realty Advisors invests in real estate", "ta realty")
    assert not names_brand("Crestron home automation", "crest")  # a substring is not the brand
    assert sponsor_key("TA Realty Core Property Fund LP") == "ta realty"  # short brands keep a word
    assert (
        not domain_guessable("ta")
        and not domain_guessable("cik:123")
        and domain_guessable("heitman")
    )


def test_site_check_rejects_a_site_without_real_estate_investing_terms(tmp_path):
    from tripwire import discovery as dv

    class R:
        ok, status = True, 200

        def __init__(self, text):
            self.text = text

    class Http:
        def __init__(self, html):
            self.html = html

        def get(self, url, **kw):
            return R(self.html)

    class Robots:
        def allowed(self, url):
            return True

    shop = "<title>Crest Home</title><p>Crest sells homes decor and office chairs.</p>"
    firm = "<title>Crest Partners</title><p>Crest Partners invests in multifamily real estate funds.</p>"
    assert dv.site_says(Http(shop), Robots(), "crest.com", "crest") is None
    assert dv.site_says(Http(firm), Robots(), "crestpartners.com", "crest")


def test_site_check_needs_a_real_estate_term_and_a_us_domain():
    from tripwire import discovery as dv

    biotech = "Ginkgo builds cell programs. Investors: see our portfolio of partnerships."
    assert dv._RE_SPECIFIC.search(biotech) is None  # investors + portfolio is not real estate
    assert not dv._US_TLD.search("principal.com.hk") and dv._US_TLD.search("principal.com")


def test_excluded_firms_are_dropped_by_name_or_ticker():
    from tripwire import discovery as dv
    from tripwire.config import Config, Exclusion, Seller

    cfg = Config(
        name="t",
        seller=Seller(pitch="x"),
        universe={"exclude": [Exclusion(ticker="ACMR"), Exclusion(name="Larkspur")]},
    )
    dv._TICKERS = {"0000000099": "ACMR"}
    listed = group([v("Acme Realty Corp", cik="0000000099", source="edgar_8k")])[0]
    fund = group([v("Larkspur Value-Add Fund II LP")])[0]
    other = group([v("Somerset Value-Add Fund II LP")])[0]
    assert dv.is_excluded_candidate(listed, cfg, None)  # by ticker
    assert dv.is_excluded_candidate(fund, cfg, None)  # by name
    assert not dv.is_excluded_candidate(other, cfg, None)
    dv._TICKERS = None


def test_known_firms_match_on_any_vehicle_cik_and_on_ticker_headlines():
    known = Known(ciks={"0000000042"}, domains=set(), keys=set(), names=set(), tickers={"ACMR"})
    own_form_d = group([v("Somerset Realty Trust, Inc.", cik="0000000042")])[0]  # its own Form D
    headline = group([Vehicle("ACMR", "wire:x", "wire", "u", "2026-11-01")])[0]
    assert known.matches(own_form_d) and known.matches(headline)


def test_a_name_cut_off_inside_a_bracket_is_cleaned():
    from tripwire.discovery import _display

    assert _display("BDT & MSD PARTNERS (") == "BDT & MSD PARTNERS"
    assert sponsor_key("BDT & MSD PARTNERS (QP II") == sponsor_key("BDT & MSD Partners")
