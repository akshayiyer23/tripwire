"""Stage 5 plumbing: checkpoints resume instead of paying twice; follow-up facts are new."""

from datetime import date

from tripwire import prospects as pr
from tripwire.config import load_config
from tripwire.hooks import Sig

TODAY = date(2026, 12, 7)


def test_checkpoint_survives_a_crash_and_is_reused(tmp_path, monkeypatch):
    monkeypatch.setattr(pr, "EXPORTS_DIR", tmp_path)
    cfg = load_config("example")
    ck = pr.Checkpoint(cfg, "copy", pr.COPY_COLS)
    ck.put("c1|p1", company_id="c1", opener_best="draft one")
    # A new process (after a crash) sees the row and skips it.
    again = pr.Checkpoint(cfg, "copy", pr.COPY_COLS)
    assert again.has("c1|p1") and again.rows["c1|p1"]["opener_best"] == "draft one"
    assert (tmp_path / "checkpoints" / "example" / "copy.csv").exists()


def _account(signals, firm_facts=()):
    a = pr.Account("c1", "Acme Harbor Realty Trust", "acme.example", None, None, "TX", "B", 50.0,
                   1, "fit")  # fmt: skip
    a.signals = signals
    a.firm_facts = [{"fact": f} for f in firm_facts]
    return a


def test_followup_fact_is_one_the_opener_did_not_use():
    deal = Sig("s1", "acquisition_or_fund_close", "Acme bought 12 assets in Ohio", "2026-11-20",
               "https://e.com/1", "newsroom", 25.0, geo="US",
               facts=["Acme Harbor Realty Trust bought 12 industrial assets in Ohio."])  # fmt: skip
    hire = Sig("s2", "hiring", "Lead Data Engineer", "2026-11-25", "https://e.com/2", "workday",
               20.0, location="Dallas, TX", geo="US")  # fmt: skip
    a = _account([deal, hire], ["Acme Harbor Realty Trust owns 140 properties in 9 states."])
    opener = "Acme Harbor bought 12 industrial assets in Ohio. Is underwriting stretched?"
    fact = pr.pick_followup_fact(a, opener, TODAY)
    assert fact == "Acme Harbor Realty Trust is hiring a Lead Data Engineer in Dallas, TX."
    opener2 = opener + " Also saw the Dallas data role."
    assert pr.pick_followup_fact(a, opener2, TODAY).startswith("Acme Harbor Realty Trust owns 140")


def test_leads_skip_versions_whose_fact_does_not_exist():
    hire = Sig("s2", "hiring", "Senior Analyst - Acquisitions", "2026-11-25", "https://e.com/2",
               "workday", 20.0, location="Dallas, TX", geo="US")  # fmt: skip
    leads, hook, _ = pr.build_leads(
        _account([hire]), "analyst_hiring", "Head of Acquisitions", "", TODAY
    )
    assert [ld.version for ld in leads] == ["C"] and hook is hire
    assert leads[0].pain_key == "analyst_hiring"


def test_money_parser():
    from tripwire.money import largest_amount

    assert largest_amount("approximately $1.03 billion") == 1.03e9
    assert largest_amount("$205.3MM and $95M") == 205.3e6
    assert largest_amount("approximately $48,000,000") == 48e6
    assert largest_amount("no amount") == 0


def test_brand_names():
    assert (
        pr.brand_name("EASTGROUP PROPERTIES INC", None, "EastGroup Properties Inc")
        == "EastGroup Properties"
    )
    assert (
        pr.brand_name("American Homes 4 Rent", "AMH", domains=("americanhomes4rent.com", "amh.com"))
        == "AMH"
    )
    assert (
        pr.brand_name("UDR, Inc.", "UDR - Opening Doors to your future") == ""
    )  # mixed case: keep
    assert pr.brand_name("JBG SMITH Properties", "JBG SMITH") == ""  # never "Jbg Smith"
    assert pr.brand_name("ACME HOLDINGS INC", "Unrelated Partners") == ""
    assert (
        pr.brand_name("SUN COMMUNITIES INC", "Sun Communities & Sun Outdoors") == ""
    )  # extra words


def test_leader_name_from_the_announcement():
    assert (
        pr.leader_name("Acme named Pat Doe Executive Vice President - Chief Investment Officer")
        == "Pat Doe"
    )
    assert (
        pr.leader_name("Acme announced that Sam McRoe will become sole Chief Operating Officer")
        == "Sam McRoe"
    )
    assert (
        pr.leader_name("Acme named Executive Vice President Jo Ray") is None
    )  # role words, not a name
    assert pr.leader_name(None) is None


def test_board_discovery_candidates():
    from tripwire.board_discovery import candidates

    got = candidates(
        "https://careers.acme.com/us/en/search-results", "<script>phApp.ddo={}</script>", "acme.com"
    )
    assert ("phenom", "https://careers.acme.com/us/en") in got
    assert ("icims", "https://careers-acme.icims.com") in got
    sf = candidates(
        "https://careers.acme.com/search/?q=",
        '<link href="https://rmkcdn.successfactors.com/x.css">',
        None,
    )
    assert ("sf_rmk", "https://careers.acme.com") in sf
    wd = candidates(
        "https://acme.com/careers",
        '<a href="https://acme.wd5.myworkdayjobs.com/External/job/x">',
        None,
    )
    assert wd[0] == ("workday", "https://acme.wd5.myworkdayjobs.com/External")


def test_backtest_groups_and_lift():
    from tripwire.backtest import Group

    g = Group("model top 25", 12, 8)
    assert round(g.rate, 2) == 0.67
    assert Group("empty", 0, 0).rate == 0.0


def test_first_amount_is_the_one_that_happened():
    from tripwire.money import first_amount

    assert first_amount("raised another $168.1M for its fund ($417.0M raised so far)") == 168.1e6
