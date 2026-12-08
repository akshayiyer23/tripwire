"""robots.txt matching per RFC 9309, using real files we hit in Stage 2."""

from tripwire.robots import parse_robots

UKG = """User-agent: *
Disallow: /
Allow: */JobBoard/
Disallow: */JobBoardView
Disallow: */JobBoard/*/Styles
"""

SMARTRECRUITERS = """User-agent: LinkedInBot
Allow: /v1/companies/
User-agent: *
Disallow: /
"""

PAYCOM = """User-agent: *
Disallow: /
Allow: /v4/ats/web.php/portal/
Allow: /api/ats/job-postings/
"""


def allowed(text, path):
    rules, _ = parse_robots(text)
    return rules.allowed(path)


def test_ukg_board_page_allowed_but_search_json_disallowed():
    assert allowed(UKG, "/WAT1004WALLC/JobBoard/c2ab2071-d1bf-4d4d-82d2-fffd8240b6af/")
    assert not allowed(UKG, "/WAT1004WALLC/JobBoard/c2ab/JobBoardView/LoadSearchResults")
    assert not allowed(UKG, "/WAT1004WALLC/JobBoard/c2ab/Styles/site.css")
    assert not allowed(UKG, "/anything-else")


def test_smartrecruiters_only_allows_linkedinbot():
    assert not allowed(SMARTRECRUITERS, "/v1/companies/acme/postings")


def test_paycom_portal_allowed_rest_blocked():
    assert allowed(PAYCOM, "/v4/ats/web.php/portal/ABC/career-page")
    assert not allowed(PAYCOM, "/v4/ats/web.php/jobs?clientkey=ABC")


def test_empty_or_missing_file_allows_everything():
    assert allowed("", "/careers")


def test_dollar_anchor_and_agent_specific_group():
    text = "User-agent: tripwire\nDisallow: /*.pdf$\nUser-agent: *\nDisallow: /\n"
    assert allowed(text, "/careers")  # our own group applies, not "*"
    assert not allowed(text, "/files/report.pdf")
    assert allowed(text, "/files/report.pdf?x=1")


def test_sitemaps_are_collected():
    _, maps = parse_robots("Sitemap: https://acme.com/sitemap.xml\nUser-agent: *\nDisallow:\n")
    assert maps == ["https://acme.com/sitemap.xml"]
