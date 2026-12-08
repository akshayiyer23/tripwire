"""PredictLeads (via Clay) job import: the rules each job goes through. No network."""

from datetime import date

from tripwire.clay_signals import classify_job
from tripwire.geo import NON_US, US, find_place
from tripwire.predictleads import dedupe, first_seen, norm_title


def test_hospitality_store_and_building_roles_are_dropped():
    for title in (
        "Prep Cook (Full Time) - Ole Red Las Vegas",  # Ryman
        "Server - Ole Red Orlando",
        "Restaurant Operations Manager",
        "Assistant Store Manager - No Nights",  # SmartStop
        "District Manager - Sacramento, CA",
        "Valet Trash Technician",  # BSR
        "Make Ready Technician",
        "Starbucks Barista - Part Time",  # Kite
        "Starbucks Shift Supervisor",
        "Building Engineer - Commercial Office",  # Cousins
        "Assistant Chief Engineer, Floater",
        "Venue IT Engineer - ACL Live",
    ):
        assert classify_job(title)[0] is None, title


def test_corporate_roles_are_kept_with_a_category():
    assert classify_job("Analyst/Sr. Analyst, Asset Management")[0] == "asset_portfolio_management"
    assert classify_job("Asset Manager")[0] == "asset_portfolio_management"
    assert classify_job("Manager - AI Engineering")[0] == "data_tech"
    assert classify_job("Senior Tax Accountant Req# 661")[0] == "fund_corporate_finance"
    assert classify_job("Capital Markets- Associate")[0] == "fund_corporate_finance"


def test_dates_and_duplicates():
    assert first_seen("2026-11-13T17:32:37Z") == date(2026, 11, 13)
    assert first_seen("") is None
    assert norm_title("Manager, Tenant Coordination Req# 666") == "manager tenant coordination"
    jobs = [
        {"title": "VP - Engineering", "_date": date(2026, 11, 13), "_norm": "vp engineering"},
        {
            "title": "VP - Engineering",
            "_date": date(2026, 11, 13),
            "_norm": "vp engineering",
        },  # LinkedIn copy
        {
            "title": "VP - Engineering",
            "_date": date(2026, 12, 1),
            "_norm": "vp engineering",
        },  # re-posted later
    ]
    kept, dups = dedupe(jobs)
    assert len(kept) == 2 and len(dups) == 1


def test_predictleads_locations():
    assert find_place("New York, New York, United States, Northern America, Americas")[0] == US
    assert find_place("Toronto, Canada, Northern America, Americas")[0] == NON_US
    assert find_place("Project Manager/Senior Project Manager (British Columbia)")[0] == NON_US
