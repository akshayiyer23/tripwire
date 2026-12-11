"""Lookup verdicts, the 7-day cache and privacy, on made-up companies."""

import json
from datetime import date, timedelta

from tripwire import lookup as lk
from tripwire.config import Config, Seller

CFG = Config(name="t", seller=Seller(pitch="x"))


def v(**kw):
    base = dict(fit_gate=True, fit_reason="", firm_type="reit", us=True, tier="B", has_us_signal=True,
                score=45.0, b_cutoff=37)  # fmt: skip
    return lk.verdict(**(base | kw))


def test_verdicts():
    assert v()[0] == "PURSUE NOW"
    assert v(tier="C", score=20)[0] == "WATCH" and "20 vs 37" in v(tier="C", score=20)[1][0]
    assert v(has_us_signal=False, tier="C")[0] == "WATCH"
    assert v(firm_type="non_cre", fit_gate=False)[0] == "NOT A FIT"
    assert v(firm_type="cre_broker")[0] == "NOT A FIT"  # a broker never fits, whatever it scores
    assert v(us=False)[0] == "NOT A FIT"
    assert (
        v(fit_gate=False, fit_reason="excluded focus: towers")[1][-1]
        == "Fit check: excluded focus: towers."
    )


def result(**kw):
    base = dict(query="Acme Harbor", name="Acme Harbor REIT", domain="acmeharbor.com", cik=None, hq_state="IL",
                firm_type="reit", in_universe=False, verdict="WATCH", reasons=["Fits the ICP."],
                as_of=date.today().isoformat())  # fmt: skip
    return lk.LookupResult(**(base | kw))


def test_cache_is_reused_for_seven_days_then_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(lk, "CACHE", tmp_path)
    r = result(
        signals=[
            lk.SignalOut("Deal / fund", "Acme bought a warehouse", "$40.0M", "2026-11-01", "u", 9.0)
        ]
    )
    lk.to_cache(CFG, r, None)
    hit = lk.from_cache(CFG, "acme harbor", None, date.today())  # the same name, any case
    assert hit and hit.cached and hit.signals[0].amount == "$40.0M"
    assert (
        lk.from_cache(CFG, "Acme Harbor", "other.com", date.today()) is None
    )  # a different --domain
    assert lk.from_cache(CFG, "Acme Harbor", None, date.today() + timedelta(days=8)) is None


def test_json_shape_for_the_worker_and_no_people():
    data = json.loads(result(hiring_roles=["Asset Manager"]).to_json())
    for key in ("verdict", "reasons", "score", "tier", "signals", "hiring_roles", "could_not_check",
                "rank_today", "seconds", "cost_usd", "cached"):  # fmt: skip
        assert key in data
    assert not any(k in data for k in ("buyer", "buyer_name", "people", "person", "email"))


def test_render_lists_what_could_not_be_checked():
    text = lk.render(result(could_not_check=["hiring: careers page blocked by robots.txt"]))
    assert "What I couldn't check" in text and "robots.txt" in text and "Apollo 0" in text


def test_sec_entity_match_is_strict():
    from tripwire.config import normalize_name as n

    assert lk.same_entity(n("Bridge Investment Group"), n("Bridge Investment Group Holdings Inc."))
    assert lk.same_entity(n("UDR"), n("UDR, Inc."))
    assert not lk.same_entity(n("Notion"), n("Notion Capital III LP"))  # a different firm
    assert not lk.same_entity(n("Bridge"), n("Bridge Investment Group Holdings Inc."))


def test_sponsor_funds_are_found_by_the_sponsors_office_address():
    from datetime import date

    from tripwire.sources import form_d as fd

    assert fd.street_parts("111 EAST SEGO LILY DRIVE") == fd.street_parts(
        "111 E. Sego Lily Dr., Suite 400"
    )
    assert fd.street_parts("112 East Sego Lily Drive") != fd.street_parts(
        "111 East Sego Lily Drive"
    )

    def xml(street, zipc):
        return (f"<edgarSubmission><issuerAddress><street1>{street}</street1><zipCode>{zipc}</zipCode>"
                "</issuerAddress></edgarSubmission>")  # fmt: skip

    docs = {"1": xml("111 E. Sego Lily Dr.", "84070-1234"), "2": xml("112 East Sego Lily Drive", "84070"),
            "3": xml("111 East Sego Lily Drive", "10001")}  # fmt: skip
    assert fd._suite("SUITE 400") == fd._suite("Ste. 400") == "400" and fd._suite("") == ""

    class R:
        def __init__(self, text=None, data=None):
            self.ok, self.status, self.text, self._d = True, 200, text, data

        def json(self):
            return self._d

    class Http:
        def get(self, url, **kw):
            if "efts" in url:
                hits = [{"_id": f"000{i}-26-000001:primary_doc.xml",
                         "_source": {"ciks": [i], "form": "D", "file_date": "2026-11-04"}} for i in docs]  # fmt: skip
                return R(data={"hits": {"hits": hits}})
            cik = url.split("/data/")[1].split("/")[0]
            return R(text=docs[str(int(cik))])

    found = fd.filings_at_address(
        Http(), ("111 EAST SEGO LILY DRIVE", "84070"), date(2026, 12, 8), 90
    )
    assert [f[0] for f in found] == ["1"]  # same building and ZIP; not 112, not another ZIP


def _stub_live(monkeypatch, tmp_path):
    """A live lookup that stops right after the exclude check (so no network)."""
    import tripwire.pipeline as pl
    import tripwire.robots as rb

    class Ctx:
        def __init__(self, cfg, **kw):
            self.http, self.llm, self.spend = None, None, None

    class Passed(Exception):
        pass

    monkeypatch.setattr(pl, "RunContext", Ctx)
    monkeypatch.setattr(rb, "Robots", lambda http: None)
    monkeypatch.setattr(lk, "sec_entity", lambda http, q: {"name": "Acme Partners Realty", "cik": "1",
                        "tickers": ["ACME"], "state": "IL"})  # fmt: skip
    monkeypatch.setattr(lk, "homepage", lambda *a: (_ for _ in ()).throw(Passed()))
    monkeypatch.setattr(lk, "CACHE", tmp_path)
    return Passed


def test_private_lookup_applies_the_exclude_list(monkeypatch, tmp_path):
    from tripwire.config import Exclusion

    _stub_live(monkeypatch, tmp_path)
    cfg = CFG.model_copy(deep=True)
    cfg.universe.exclude = [Exclusion(name="Acme Partners")]
    r = lk.live(cfg, "Acme Partners Realty", None, date.today())
    assert r.verdict == "NOT A FIT" and "exclude list" in r.reasons[0]


def test_public_lookup_scores_an_excluded_firm_like_any_other(monkeypatch, tmp_path):
    import pytest

    from tripwire.config import Exclusion

    passed = _stub_live(monkeypatch, tmp_path)
    cfg = CFG.model_copy(deep=True)
    cfg.universe.exclude = [Exclusion(name="Acme Partners")]
    with pytest.raises(passed):  # went on past the exclude check to read the website
        lk.live(cfg, "Acme Partners Realty", "acme.com", date.today(), public=True)


def test_public_and_private_lookups_never_share_a_cache_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(lk, "CACHE", tmp_path)
    lk.to_cache(CFG, result(verdict="NOT A FIT", reasons=["On this config's exclude list."]), None)
    assert lk.from_cache(CFG, "Acme Harbor", None, date.today(), public=True) is None
    assert lk.from_cache(CFG, "Acme Harbor", None, date.today()) is not None


def test_progress_lines_are_json_on_stderr(capsys, monkeypatch):
    monkeypatch.setattr(lk, "PROGRESS", True)
    lk.step("Scoring")
    assert json.loads(capsys.readouterr().err) == {"step": "Scoring"}


def test_a_fitting_type_that_fails_on_size_is_not_blamed_on_its_type():
    out = v(fit_gate=False, fit_reason="25 employees (outside 100-5000)")
    assert out[0] == "NOT A FIT" and "looks like" not in " ".join(out[1])
    assert "25 employees" in " ".join(out[1])
    assert "looks like a real estate broker" in v(firm_type="cre_broker", fit_gate=False)[1][0]
