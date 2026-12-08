"""Buyer rules, hooks, pains, geography and US-first ranking. Fictional firms, no network."""

from dataclasses import dataclass
from datetime import date

from tripwire.config import BuyerRules
from tripwire.geo import NON_US, UNKNOWN, US, find_place, geography, send_window
from tripwire.hooks import (
    Sig,
    buyer_rules,
    geography_flag,
    has_number,
    hiring_kind,
    leader_role,
    pick_hook,
    pick_pain,
    rule_for_title,
    title_matches,
    us_first,
)

TODAY = date(2026, 12, 7)


def sig(type_, text, geo=US, days_ago=10, points=10.0, place=""):
    d = date.fromordinal(TODAY.toordinal() - days_ago).isoformat()
    return Sig(
        text[:8],
        type_,
        text,
        d,
        f"https://example.com/{text[:5]}",
        "x",
        points,
        geo=geo,
        place=place,
    )


DEAL = sig("acquisition_or_fund_close", "Acme bought a 12-property portfolio for $240 million")
DEAL_NO_NUM = sig("acquisition_or_fund_close", "Acme expands its debt platform")
LEADER = sig("new_leader", "New Executive Vice President and Chief Financial Officer", days_ago=30)
OLD_LEADER = sig("new_leader", "New Chief Operating Officer", days_ago=150)
ANALYST = sig("hiring", "Senior Analyst - Acquisitions")
DATA = sig("hiring", "Lead Data Engineer")


def test_hiring_kind():
    assert hiring_kind("Senior Analyst/Associate - Real Estate Acquisitions") == "analyst_hiring"
    assert hiring_kind("Revenue Data & Analytics Engineer") == "ops_data_hiring"
    assert hiring_kind("AI Automation Engineer") == "ops_data_hiring"
    assert hiring_kind("Data Analyst, Acquisitions") == "analyst_hiring"  # deal team wins


def test_has_number_ignores_years():
    assert has_number("closes second fund on $1.1bn")
    assert has_number("13-property industrial portfolio")
    assert not has_number("2027 Summer Internship")


def test_leader_role():
    assert (
        leader_role("New Executive Vice President and Chief Financial Officer")
        == "Chief Financial Officer"
    )
    assert leader_role("New COO") == "Chief Operating Officer"
    assert leader_role("New Trustee") is None


def test_buyer_rule_mapping_follows_the_signals():
    cfg = BuyerRules()
    names = lambda sigs: [r.name for r in buyer_rules(sigs, cfg, TODAY)]  # noqa: E731
    assert names([DEAL]) == ["deal_fund", "fallback"]
    assert names([ANALYST]) == ["analyst_hiring", "fallback"]
    assert names([DATA]) == ["ops_data_hiring", "fallback"]
    assert names([LEADER]) == ["new_leader:Chief Financial Officer", "fallback"]
    # deal with a number > new leader < 90 days > hiring; fallback always last
    assert names([DATA, LEADER, DEAL]) == [
        "deal_fund",
        "new_leader:Chief Financial Officer",
        "ops_data_hiring",
        "fallback",
    ]
    rules = buyer_rules([DEAL], cfg, TODAY)
    assert rules[0].titles == [
        "Chief Investment Officer",
        "Head of Acquisitions",
        "Head of Investments",
    ]
    assert rules[-1].titles == ["Chief Financial Officer", "Chief Operating Officer"]


def test_title_matching():
    assert title_matches("Managing Director, Head of Acquisitions", "Head of Acquisitions")
    assert title_matches("Senior Vice President, Acquisitions", "Head of Acquisitions")
    assert title_matches("EVP & CFO", "Chief Financial Officer")
    assert not title_matches("Acquisitions Analyst", "Head of Acquisitions")
    assert not title_matches("Assistant Vice President, Acquisitions", "Head of Acquisitions")
    rules = buyer_rules([DEAL, DATA], BuyerRules(), TODAY)
    i, rule, _ = rule_for_title("Chief Operating Officer", rules)
    assert rule.name == "ops_data_hiring"  # COO fits the data rule before the fallback


def test_hook_priority():
    # (a) a US deal with a number beats everything
    assert pick_hook([ANALYST, LEADER, DEAL], "analyst_hiring", TODAY) is DEAL
    # (b) then a new leader from the last 90 days
    assert pick_hook([ANALYST, LEADER, DEAL_NO_NUM], "analyst_hiring", TODAY) is LEADER
    # (c) then a hiring post for the buyer's own team
    assert pick_hook([ANALYST, DATA, OLD_LEADER], "ops_data_hiring", TODAY) is DATA
    # the new leader themself leads with their own appointment
    assert (
        pick_hook([DEAL, LEADER], "new_leader:Chief Financial Officer", TODAY, is_new_leader=True)
        is LEADER
    )


def test_hook_uses_us_signals_first():
    foreign = sig(
        "acquisition_or_fund_close", "Acme buys 9 assets in Amsterdam for $50M", geo=NON_US
    )
    assert pick_hook([foreign, ANALYST], "deal_fund", TODAY) is ANALYST
    unknown = sig("acquisition_or_fund_close", "Acme buys 9 assets for $50M", geo=UNKNOWN)
    assert pick_hook([unknown, ANALYST], "deal_fund", TODAY) is ANALYST  # US beats unknown
    assert pick_hook([foreign], "deal_fund", TODAY) is foreign  # non-US only as a last resort


def test_pain_fits_hook_and_role():
    assert pick_pain(DEAL, "deal_fund")[0] == "deal_fund"
    assert pick_pain(DEAL, "fallback")[0] == "fallback_deal"
    assert pick_pain(DEAL, "ops_data_hiring")[0] == "ops_data_hiring"
    assert pick_pain(LEADER, "fallback")[0] == "leader_change"  # a CFO reading about a new CEO
    from tripwire.hooks import leader_role

    assert (
        pick_pain(LEADER, f"new_leader:{leader_role(LEADER.text)}")[0] == "new_leader"
    )  # the new leader
    assert pick_pain(ANALYST, "analyst_hiring")[0] == "analyst_hiring"
    assert pick_pain(DATA, "ops_data_hiring")[0] == "ops_data_hiring"


@dataclass
class _Acct:
    name: str
    rank: int
    signals: list


def test_us_first_ranking_keeps_non_us_firms_but_lower():
    foreign = sig("acquisition_or_fund_close", "Amsterdam deal", geo=NON_US)
    a = _Acct("Abroad Co", 1, [foreign])
    b = _Acct("Home Co", 2, [DEAL])
    c = _Acct("Unknown Co", 3, [sig("hiring", "Analyst", geo=UNKNOWN)])
    d = _Acct("Mixed Co", 4, [foreign, DATA])
    ordered = us_first([a, b, c, d], lambda x: x.signals)
    assert [x.name for x in ordered] == ["Home Co", "Unknown Co", "Mixed Co", "Abroad Co"]
    assert geography_flag(a.signals) == "non-US only (ranked lower)"
    assert geography_flag(d.signals) == "US (has non-US signals too)"


def test_geography_words():
    assert find_place("Hines Continues to Expand ... with Amsterdam Acquisition")[0] == NON_US
    assert find_place("Conshohocken-PA")[0] == US
    assert find_place("Remote---USA")[0] == US
    assert find_place("ES-Madrid | ES-Barcelona, Spain")[0] == NON_US
    assert find_place("New York Life Real Estate Investors")[0] == UNKNOWN
    assert find_place("offices in London and New York")[0] == US  # names a US place at all
    assert geography(None, "Data Engineer", default=US) == (US, "")


def test_send_window_from_hq_state():
    assert send_window("TX") == "Tue-Thu 8-10am CT (HQ TX)"
    assert send_window("ny") == "Tue-Thu 8-10am ET (HQ NY)"
    assert "not on file" in send_window(None)
    assert "not on file" in send_window("ON")  # a Canadian province isn't guessed


def test_new_ceo_is_named_but_not_a_buyer_rule():
    ceo = sig("new_leader", "New President and Chief Executive Officer", days_ago=20)
    assert leader_role(ceo.text) == "Chief Executive Officer"
    assert [r.name for r in buyer_rules([ceo], BuyerRules(), TODAY)] == ["fallback"]


def test_a_big_sale_is_capital_to_redeploy_not_an_acquisition():
    sale = sig(
        "acquisition_or_fund_close", "Acme sold 17 communities to Brookdale for $157 million"
    )
    buy = sig("acquisition_or_fund_close", "Acme acquired two centers for $295 million")
    assert sale.is_sale and not buy.is_sale
    assert pick_pain(sale, "analyst_hiring")[0] == "capital_redeploy"
    assert pick_hook([sale, buy], "deal_fund", TODAY) is buy  # a purchase leads, the sale doesn't


def test_interns_never_lead_and_seniority_wins():
    from tripwire.hooks import best_hire, is_intern, seniority

    intern = sig("hiring", "Acquisitions and Dispositions Intern", points=26.0)
    analyst = sig("hiring", "Acquisitions and Dispositions Analyst", points=19.0)
    senior = sig("hiring", "Senior Data Engineer", points=34.0)
    assert is_intern(intern.text) and is_intern("2027 Summer Internship - Acquisitions")
    assert (
        seniority("Senior Data Engineer") == "senior"
        and seniority("VP, Asset Management") == "executive"
    )
    assert best_hire([intern, analyst, senior], "ops_data_hiring") is senior
    assert best_hire([intern, analyst], "analyst_hiring") is analyst
    assert best_hire([intern], "analyst_hiring") is None  # an intern never leads an opener
    assert pick_hook([intern], "analyst_hiring", TODAY) is None


def test_big_deal_or_jv_asks_for_a_firm_wide_buyer():
    from tripwire.config import BuyerRules
    from tripwire.hooks import buyer_rules, is_big_deal
    from tripwire.sources.apollo_people import title_scope

    jv = sig(
        "acquisition_or_fund_close", "Acme and Rudin closed a joint venture for 350 Park Avenue"
    )
    big = sig("acquisition_or_fund_close", "Acme bought a 40-property portfolio for $1.2 billion")
    small = sig("acquisition_or_fund_close", "Acme bought a warehouse for $40 million")
    assert not is_big_deal(
        sig("acquisition_or_fund_close", "Acme Fund raised another $4.0M ($1.22B raised so far)")
    )
    assert is_big_deal(jv) and is_big_deal(big) and not is_big_deal(small)
    rules = buyer_rules([ANALYST, big], BuyerRules(), TODAY)
    assert rules[0].name == "big_deal" and rules[0].titles[0] == "Chief Investment Officer"
    assert buyer_rules([ANALYST, small], BuyerRules(), TODAY)[0].name != "big_deal"
    assert (
        title_scope("Vice President - Retail Asset Management") == "unit"
    )  # dropped for big deals


def test_reappointments_never_count():
    from tripwire.leaders import core_role, is_reappointment

    assert is_reappointment(
        "The Board reappointed Richard Byrne as the Company's Chief Executive Officer. "
        "Mr. Byrne previously served as Chief Executive Officer from 2016 to 2026.",
        "Chief Executive Officer",
    )
    assert is_reappointment(
        "Trencher has served as CIO since 2020 and previously served as Chief Financial Officer from 2022 to 2024.",
        "Interim Chief Financial Officer and Treasurer",
    )
    assert core_role("Interim Chief Financial Officer and Treasurer") == "Chief Financial Officer"
    # a new person: previously President, or the same title at another company
    assert not is_reappointment(
        "The Board appointed Jane Roe as Chief Executive Officer. She previously served as the Company's President.",
        "Chief Executive Officer",
    )
    assert not is_reappointment(
        "Jane Roe was appointed Chief Financial Officer. She previously served as Chief Financial Officer of Acme Corp.",
        "Chief Financial Officer",
    )
    assert not is_reappointment(
        "Shareholders re-elected all directors. The Board appointed Jane Roe Chief Financial Officer.",
        "Chief Financial Officer",
    )
    assert is_reappointment("Acme Realty reappointed its former CEO")  # Clay summaries, no title
