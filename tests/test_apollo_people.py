"""Apollo buyers: rule-ranked search, credit counting, employer and new-leader checks.
Fictional people and firms, answered by a mock transport: no network, no credits."""

import json
from datetime import date

import httpx
import pytest

from tripwire.config import BuyerRules, Caps
from tripwire.hooks import Sig, buyer_rules
from tripwire.http import HttpClient
from tripwire.models import Company
from tripwire.sources import apollo_people as ap
from tripwire.spend import SpendCapExceeded, SpendGuard

FIRM = Company("Acme Harbor Realty Trust", "edgar", domain="acmeharbor.example")
TODAY = date(2026, 12, 7)
KEY = __import__("pydantic").SecretStr("test-key")

SEARCH = {
    "people": [
        {"id": "p_cfo", "first_name": "Pat", "title": "Chief Financial Officer",
         "organization": {"name": "Acme Harbor Realty Trust"}},
        {"id": "p_acq", "first_name": "Sam", "title": "Managing Director, Acquisitions",
         "organization": {"name": "Acme Harbor Realty Trust"}},
        {"id": "p_cio", "first_name": "Lee", "title": "Chief Investment Officer",
         "organization": {"name": "Acme Harbor"}},
        {"id": "p_other", "first_name": "Kim", "title": "Head of Acquisitions",
         "organization": {"name": "Some Other Capital"}},
    ]
}  # fmt: skip


def person(
    pid, org="Acme Harbor Realty Trust", start="2024-01-01", title="Chief Investment Officer"
):
    return {
        "person": {
            "id": pid,
            "name": f"Person {pid}",
            "title": title,
            "linkedin_url": f"https://linkedin.example/{pid}",
            "employment_history": [
                {"organization_name": org, "title": title, "start_date": start, "current": True},
                {"organization_name": "Old Co", "title": "VP", "current": False},
            ],
        }
    }


def client(tmp_path, matches: dict, seen: list):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content or b"{}")
        seen.append((req.url.path, body))
        if req.url.path.endswith("/mixed_people/api_search"):
            return httpx.Response(200, json=SEARCH)
        if req.url.path.endswith("/people/match"):
            assert body["reveal_personal_emails"] is False and body["reveal_phone_number"] is False
            return httpx.Response(200, json=matches[body["id"]])
        return httpx.Response(404)

    return HttpClient(tmp_path, "t", transport=httpx.MockTransport(handler))


def deal_sig():
    return Sig("s1", "acquisition_or_fund_close", "Acme bought 12 assets for $240M", "2026-11-20",
               "https://example.com/d", "newsroom", 25.0, geo="US")  # fmt: skip


def test_search_ranks_by_rule_and_drops_other_companies(tmp_path):
    http = client(tmp_path, {}, [])
    rules = buyer_rules([deal_sig()], BuyerRules(), TODAY)
    cands = ap.search(http, KEY, FIRM, rules)
    assert [c.apollo_id for c in cands] == ["p_cio", "p_acq", "p_cfo"]  # CIO, Head of Acq, fallback
    assert [c.rule.name for c in cands] == ["deal_fund", "deal_fund", "fallback"]


def test_find_buyers_skips_fallback_when_a_rule_title_exists_and_counts_credits(tmp_path):
    seen = []
    http = client(tmp_path, {"p_cio": person("p_cio"), "p_acq": person("p_acq", title="MD")}, seen)
    spend = SpendGuard(Caps())
    rules = buyer_rules([deal_sig()], BuyerRules(), TODAY)
    kept, dropped = ap.find_buyers(http, KEY, spend, FIRM, rules, max_buyers=2)
    assert [b.apollo_id for b in kept] == ["p_cio", "p_acq"] and not dropped
    assert all(b.rule == "deal_fund" for b in kept)
    assert spend.apollo_people_calls == 2  # one credit per match, search is free
    assert not any(b["id"] == "p_cfo" for _, b in seen if "id" in b)  # CFO never matched
    # Second run: cached, 0 new credits.
    spend2 = SpendGuard(Caps())
    ap.find_buyers(http, KEY, spend2, FIRM, rules, max_buyers=2)
    assert spend2.apollo_people_calls == 0


def test_employer_mismatch_is_dropped_and_logged(tmp_path):
    http = client(tmp_path, {"p_cio": person("p_cio", org="Different Partners LLC"),
                             "p_acq": person("p_acq")}, [])  # fmt: skip
    rules = buyer_rules([deal_sig()], BuyerRules(), TODAY)
    kept, dropped = ap.find_buyers(http, KEY, SpendGuard(Caps()), FIRM, rules, max_buyers=1)
    assert [b.apollo_id for b in kept] == ["p_acq"]
    assert dropped[0].apollo_id == "p_cio" and "does not match" in dropped[0].note


def test_apollo_cap_stops_matching(tmp_path):
    http = client(tmp_path, {"p_cio": person("p_cio"), "p_acq": person("p_acq")}, [])
    spend = SpendGuard(Caps(apollo_people_calls=1))
    rules = buyer_rules([deal_sig()], BuyerRules(), TODAY)
    with pytest.raises(SpendCapExceeded):
        ap.find_buyers(http, KEY, spend, FIRM, rules, max_buyers=2)
    assert spend.apollo_people_calls == 1


def test_new_leader_must_have_started_around_the_announcement():
    assert ap.is_new_in_role("2026-09-01", "2026-09-14")[0]
    assert ap.is_new_in_role("2026-10-01", "2026-09-14")[0]  # started after the announcement
    ok, note = ap.is_new_in_role("2019-03-01", "2026-09-14")
    assert not ok and "likely not the new leader" in note
    assert ap.is_new_in_role("", "2026-09-14")[0]  # unknown start date: kept, noted


def test_role_start_reads_the_current_role_at_this_firm():
    assert ap.role_start(FIRM, person("x", start="2026-09-02")["person"]) == "2026-09-02"
    assert ap.role_start(FIRM, person("x", org="Elsewhere")["person"]) == ""
