"""Fixes from the second label sheet: single-asset vehicles, name casing, lenders, IC memos."""

from types import SimpleNamespace

from tripwire.discovery import Vehicle, group, rule_reject, sponsor_key
from tripwire.llm import copy as C
from tripwire.llm.copy import CopyContext, display_name
from tripwire.sources.edgar_10k import is_commercial_lender
from tripwire.vehicles import single_asset_reason


def test_single_asset_vehicles_are_not_firms():
    assert single_asset_reason("Larkspur Lake Howell, DST")
    assert single_asset_reason("Glenville Apartments, L.P.")
    assert single_asset_reason("Front Street Plaza Manager, LLC")
    assert single_asset_reason("KB Grandview ST, LLC")
    for fund in ("Heitman Core-Plus Real Estate Storage Trust-V, LP", "Bridge33 Real Estate Partners IV (QP) LP",
                 "Larkspur Value-Add Fund II LP", "Mastermind Multifamily Investments, LLC"):  # fmt: skip
        assert single_asset_reason(fund) is None, fund


def fd(name, cik="1"):
    return Vehicle(
        name, cik, "form_d", "u", "2026-11-01", "TX", "a", offering=60e6, industry="Residential"
    )


def test_discovery_rejects_a_sponsor_made_only_of_single_asset_vehicles():
    c = group([fd("Glenville Apartments, L.P.")])[0]
    assert rule_reject(c, 10e6).startswith("single-asset vehicle")
    mixed = group([fd("Larkspur Lake Howell, DST", "1"), fd("Larkspur Value-Add Fund II LP", "2")])[
        0
    ]
    assert rule_reject(mixed, 10e6) is None  # a real sponsor that also runs DSTs stays


def test_a_known_sponsors_dst_program_maps_to_the_sponsor():
    c = group([fd("JLLX Lake Howell, DST")])[0]
    assert c.key == sponsor_key("LaSalle Investment Management")  # then dropped as already known


def test_single_property_raise_counts_half_and_is_never_a_new_fund():
    from tripwire.pipeline import event_weight

    e = SimpleNamespace(
        item_kind="form_d_single_asset", label="fund_raise", event_date="2026-11-01", summary=""
    )
    assert event_weight(e, None) == ("fund_raise", 0.5)


def test_acronyms_keep_their_casing():
    assert display_name("JLLX") == "JLLX"
    assert display_name("UDR, INC.") == "UDR"
    assert display_name("EPR PROPERTIES") == "EPR Properties"
    assert display_name("SIMON PROPERTY GROUP INC.") == "Simon Property Group"
    assert display_name("SUN COMMUNITIES INC") == "Sun Communities"
    assert display_name("DPEG Market Heights") == "DPEG Market Heights"  # mixed case is kept as is


def test_lenders_need_lending_language_not_just_commercial_words():
    lender = lambda: (483, 37)  # noqa: E731  lending vs owning mentions (a mortgage REIT)
    owner = lambda: (72, 462)  # noqa: E731  an office owner that says "commercial real estate" a lot
    assert is_commercial_lender(256, 210, lender)
    assert not is_commercial_lender(97, 78, owner)
    assert not is_commercial_lender(20, 300, lender)  # below the screen: no 10-K re-read at all


def test_small_sponsors_never_get_ic_memos_and_ic_is_rationed():
    from tripwire.hooks import pick_pain

    deal = SimpleNamespace(kind="deal_fund", is_sale=False, text="x")
    assert pick_pain(deal, "deal_fund", has_ic=False)[0] == "deal_fund_sponsor"
    assert pick_pain(deal, "deal_fund", has_ic=True)[0] == "deal_fund"
    assert not any(C._IC.search(q) for q in C.PAIN_QUESTIONS["deal_fund_sponsor"])
    text = ("Larkspur Partners raised $60 million for its Value-Add Fund II in Dallas. "
            "Is the team handling the extra IC memos from new deals, or is it still under control?")  # fmt: skip
    ctx = CopyContext(
        "Larkspur Partners",
        "Larkspur Partners raised $60 million Value-Add Fund II Dallas",
        has_ic=False,
    )
    assert any("no investment committee" in p for p in C.check_opener(text, ctx))
    ledger = C.Ledger(["Is the IC memo load heavy, or fine?", "Are IC memos piling up, or fine?"])
    assert any("IC memos" in p for p in ledger.problems("How are IC memos going this quarter?"))
