"""Stage 2 logic: pure functions, no network. 10-K snippets are short quotes from public filings."""

import threading
from datetime import date
from pathlib import Path

import pytest

from tripwire.config import Caps, load_config
from tripwire.fit import fit_score, rank_by_fit
from tripwire.hiring import match_keywords
from tripwire.html_text import html_to_text
from tripwire.llm.extract_jobs import CareersPageRead, ExtractedJob, validate
from tripwire.models import Company
from tripwire.sources.careers import career_links, detect_ats
from tripwire.sources.domains import choose_domain, name_matches, ticker_matches
from tripwire.sources.edgar_10k import clean_manager_name, parse_10k_text
from tripwire.sources.edgar_universe import OPERATING_PARTNERSHIP
from tripwire.sources.job_boards import _iso, workday_posted_on
from tripwire.sources.jsonld import jobpostings_from_html
from tripwire.spend import SpendCapExceeded, SpendGuard

# -- 10-K facts -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "Human Capital At December 31, 2025, we and our affiliates employed approximately 3,600 persons at",
            3600,
        ),
        ("As of December 31, 2025, our workforce consisted of 54 full-time employees.", 54),
        ("the Company employed 85 talented and dedicated associates whose hard work", 85),
        ("We employed an aggregate of 3,614 full and part time employees as of December 31", 3614),
        ("As of December 31, 2025, a total of 710 persons were employed by the Company", 710),
        ("Human Capital As of December 31, 2025, we employed 256 individuals, supported by", 256),
    ],
)
def test_employee_count_phrasings(text, expected):
    assert parse_10k_text(text).employees == expected


def test_tax_boilerplate_is_not_an_employee_count():
    f = parse_10k_text("the beneficial ownership of which is held by 100 or more persons")
    assert f.employees is None


def test_externally_managed_no_employees():
    f = parse_10k_text(
        "We are externally managed by Acme Advisors, LLC (our “Manager”) pursuant to a management "
        "agreement. Human Capital We do not have any employees. All of our officers are employees of Acme."
    )
    assert f.externally_managed and f.no_employees and f.skip_hiring
    assert f.manager_name == "Acme Advisors, LLC"


def test_collective_bargaining_is_not_no_employees():
    f = parse_10k_text(
        "we employed 1,819 people. We do not have any employees in our direct employment "
        "represented by collective bargaining agreements."
    )
    assert not f.no_employees and not f.externally_managed and f.employees == 1819


def test_joint_ventures_externally_managed_is_not_the_reit():
    f = parse_10k_text(
        "we had 411 full-time employees. Certain of our joint ventures are externally managed by partners."
    )
    assert not f.externally_managed


def test_external_manager_headcount_is_not_the_reits():
    f = parse_10k_text(
        "We are externally managed by our Manager. Acme Group had approximately 4,250 employees worldwide."
    )
    assert f.externally_managed and f.employees is None and f.skip_hiring


def test_externally_managed_with_own_staff_is_still_checked():
    f = parse_10k_text(
        "The Company is externally managed by Acme Partners L.L.C. As of year end, we had 223 employees."
    )
    assert f.externally_managed and f.employees == 223 and not f.skip_hiring


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Bimini Advisors, LLC", "Bimini Advisors, LLC"),
        ("RCM GA Manager LLC, a Delaware limited liability company", "RCM GA Manager LLC"),
        ("KKR", "KKR"),
        ("Manager are not fair", None),
        ("Other Blackstone Accounts", None),
        ("Manager", None),
    ],
)
def test_clean_manager_name(raw, expected):
    assert clean_manager_name(raw) == expected


def test_operating_partnerships_are_filtered():
    assert OPERATING_PARTNERSHIP.search("ERP OPERATING LTD PARTNERSHIP")
    assert OPERATING_PARTNERSHIP.search("Empire State Realty OP, L.P.")
    assert not OPERATING_PARTNERSHIP.search("Opal Realty Trust")


# -- domains ----------------------------------------------------------------------------


def test_domain_must_match_name_or_ticker():
    assert name_matches("Pebblebrook Hotel Trust", "pebblebrookhotels.com")
    assert not name_matches("Pebblebrook Hotel Trust", "pacificedgedx.com")
    assert ticker_matches("ESRT", "esrtreit.com")
    assert not name_matches("Acme Realty Trust", "dfinsolutions.com")


def test_choose_domain_prefers_own_filing_and_rejects_strangers():
    m = choose_domain(
        "Chimera Investment Corp",
        "CIM",
        from_8k=[("dfinsolutions.com", "8k-url"), ("chimerareit.com", "8k-url")],
        from_wikidata=[("cimic.com.au", "wd")],
    )
    assert m.domain == "chimerareit.com" and m.via == "edgar_8k"
    assert choose_domain("Zeta Realty", "ZZZ", [("filingagent.com", "u")], []) is None


# -- careers pages and ATS detection ----------------------------------------------------


def test_detect_ats_platforms():
    html = """
      <a href="https://boards.greenhouse.io/acmerealty">Jobs</a>
      <iframe src="https://acme.wd5.myworkdayjobs.com/en-US/AcmeCareers"></iframe>
      <a href="https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=7b5a8611-658d-4838-a0b2-5666add6f55d&ccId=1">x</a>
    """
    found = dict(detect_ats(html))
    assert found["greenhouse"] == "acmerealty"
    assert (
        found["workday"] == "https://acme.wd5.myworkdayjobs.com/AcmeCareers"
    )  # canonical: no locale
    assert found["adp"] == "7b5a8611-658d-4838-a0b2-5666add6f55d"


def test_detect_ats_ignores_false_slugs():
    assert detect_ats("https://www.icims.com/ and https://intranet-acme.icims.com") == []
    assert detect_ats("https://boards.greenhouse.io/embed/") == []


def test_career_links_never_follow_linkedin_or_indeed():
    html = (
        '<a href="/careers">Careers</a><a href="https://www.linkedin.com/company/acme/jobs">Jobs</a>'
        '<a href="https://www.indeed.com/cmp/acme">Jobs</a><a href="/about">About</a>'
    )
    assert career_links(html, "https://acme.com/") == ["https://acme.com/careers"]


# -- Haiku guardrail: nothing invented ----------------------------------------------------


def test_validate_drops_titles_not_on_page_and_unknown_links():
    html = (
        '<h2>Open roles</h2><ul><li><a href="/jobs/1">Investment Analyst</a></li>'
        "<li>Asset Manager</li></ul>"
    )
    text, links = html_to_text(html, "https://acme.com/careers")
    read = CareersPageRead(
        page_kind="job_list",
        jobs=[
            ExtractedJob(title="Investment Analyst", url="https://acme.com/jobs/1"),
            ExtractedJob(title="Asset Manager", url="https://acme.com/jobs/made-up"),
            ExtractedJob(title="Head of AI", url=None),  # not on the page
        ],
    )
    out = validate(read, text, links)
    assert [j.title for j in out.jobs] == ["Investment Analyst", "Asset Manager"]
    assert out.jobs[1].url is None  # invented link removed, job kept (title is on the page)
    assert out.dropped_titles == ["Head of AI"] and out.dropped_links == 1
    assert out.checked


def test_no_openings_page_counts_as_checked():
    out = validate(CareersPageRead(page_kind="no_openings"), "There are no open positions.", [])
    assert out.checked and not out.jobs


def test_html_to_text_skips_inline_xbrl_header():
    text, _ = html_to_text(
        "<ix:header>us-gaap:Member 0001</ix:header><p>We had 54 employees.</p>", "https://x"
    )
    assert "us-gaap" not in text and "54 employees" in text


# -- job board helpers --------------------------------------------------------------------


def test_jsonld_jobposting():
    html = (
        '<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"JobPosting",'
        '"title":"Acquisitions Associate","datePosted":"2026-11-30T00:00:00Z","url":"https://acme.com/j/1"}]}</script>'
    )
    [p] = jobpostings_from_html(html, "https://acme.com/careers")
    assert (p.title, p.posted_at, p.url) == (
        "Acquisitions Associate",
        "2026-11-30",
        "https://acme.com/j/1",
    )


def test_workday_relative_dates():
    today = date(2026, 12, 6)
    assert workday_posted_on("Posted Today", today) == "2026-12-06"
    assert workday_posted_on("Posted Yesterday", today) == "2026-12-05"
    assert workday_posted_on("Posted 3 Days Ago", today) == "2026-12-03"
    assert workday_posted_on("Posted 30+ Days Ago", today) is None  # unknown, never guessed


def test_iso_dates():
    assert _iso(1764979200000) == "2025-12-06"  # Lever epoch ms
    assert _iso("2026-10-21T20:42:01-04:00") == "2026-10-21"
    assert _iso(None) is None


def test_keyword_matching_is_word_bounded():
    kw = ["acquisitions", "ai", "data", "asset management analyst"]
    assert match_keywords("Senior Analyst, Acquisitions", kw) == ["acquisitions"]
    assert match_keywords("Head of AI & Data", kw) == ["ai", "data"]
    assert match_keywords("Maintenance Technician", kw) == []  # "ai" inside a word doesn't count
    assert match_keywords("Asset Management Analyst", kw) == ["asset management analyst"]
    ex = ["data center", "talent pool"]
    assert match_keywords("Director, Data Center Construction", kw, ex) == []
    assert match_keywords("Analyst, Acquisitions - Future Openings Talent Pool", kw, ex) == []


# -- spend guard under concurrency ---------------------------------------------------------


def test_reservations_stop_parallel_overspend():
    g = SpendGuard(Caps(claude_usd=0.50, careers_haiku_usd=0.01))
    ok, blocked = [], []

    def worker():
        try:
            g.reserve_claude(0.003, bucket="careers_haiku")
            ok.append(1)
        except SpendCapExceeded:
            blocked.append(1)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 3 and len(blocked) == 7  # 3 x $0.003 fits in $0.01, a 4th doesn't


# -- fit --------------------------------------------------------------------------------


def test_fit_score_and_ranking():
    cfg = load_config("example")
    inside = Company("A", "edgar", company_type="reit", employees=300)
    unknown = Company("B", "seed", company_type="cre_lender")
    too_big = Company("C", "edgar", company_type="reit", employees=24000)
    wrong_type = Company("D", "seed", company_type="hotel_operator", employees=300)
    assert [fit_score(c, cfg) for c in (inside, unknown, too_big, wrong_type)] == [
        1.0,
        0.5,
        0.0,
        0.0,
    ]
    assert [c.name for c in rank_by_fit([too_big, unknown, inside], cfg)] == ["A", "B", "C"]


def test_clay_jobs_cell_parsing():
    from tripwire.clay import parse_jobs_cell

    cell = (
        '[{"title":"Credit Analyst","link":"https://www.linkedin.com/jobs/view/1","via":"LinkedIn"},'
        '{"job_title":"Data Engineer","url":"https://acme.com/j/2","posted_at":"2026-11-20"},'
        '{"title":"No Link Role"}]'
    )
    jobs = parse_jobs_cell(cell)
    assert [j["title"] for j in jobs] == ["Credit Analyst", "Data Engineer", "No Link Role"]
    assert (
        jobs[0]["url"].startswith("https://www.linkedin.com")
        and jobs[1]["posted_at"] == "2026-11-20"
    )
    assert parse_jobs_cell('{"jobs": [{"title": "X", "url": "https://a.b/c"}]}')[0]["title"] == "X"
    assert parse_jobs_cell("not json") == []


def test_privacy_clay_and_coverage_exports_are_gitignored():
    ignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text()
    assert "data/exports/" in ignore  # clay_hiring_*.csv and coverage_*.md live there


def test_non_cre_reits_are_flagged_from_10k_words():
    from tripwire.sources.edgar_10k import classify_focus, parse_10k_text

    tower = "We own and lease wireless towers and small cells to wireless carriers. " * 30
    assert parse_10k_text(tower).business_focus == "towers"
    office = "Our office towers in Manhattan and our office buildings and office properties. " * 30
    assert parse_10k_text(office).business_focus is None  # "office towers" is not a tower REIT
    # Mixed businesses flag on all non-CRE words together; the label is the biggest one.
    assert classify_focus(0, 0, {"towers": 40, "data_centers": 45}, 2) == "data_centers"
    # A property REIT that mentions data centers a few dozen times stays in.
    assert classify_focus(0, 0, {"data_centers": 43}, 24) is None
    assert classify_focus(0, 0, {"energy_infrastructure": 110}, 272) is None
