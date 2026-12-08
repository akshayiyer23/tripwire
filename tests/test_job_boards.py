"""Board readers against saved real responses (trimmed to 3 jobs). No network."""

import json
from pathlib import Path

import httpx
import pytest

from tripwire.http import HttpClient
from tripwire.robots import Robots
from tripwire.sources.job_boards import BoardReader

BOARDS = Path(__file__).parent / "fixtures" / "boards"

# What each reader should be called with, which fixture answers, and the URL pattern it hits.
CASES = [
    ("greenhouse", "divcowest", "greenhouse.json", "boards-api.greenhouse.io"),
    ("lever", "harrisonst", "lever.json", "api.lever.co"),
    ("bamboohr", "rockpoint", "bamboohr.json", "rockpoint.bamboohr.com"),
    ("jazzhr", "healthpeak", "jazzhr.html", "applytojob.com"),
    (
        "workday",
        "https://walkerdunlop.wd1.myworkdayjobs.com/WD",
        "workday.json",
        "myworkdayjobs.com",
    ),
    ("icims", "https://careers-hines.icims.com", "icims.html", "icims.com"),
    ("adp", "1367e3fe-0095-4657-b0e2-9265cc103f80", "adp.json", "workforcenow.adp.com"),
    (
        "paylocity",
        "https://recruiting.paylocity.com/recruiting/jobs/All/4c52ecb5-155c-4aed-9149-2682d91b72d8",
        "paylocity.html",
        "paylocity.com",
    ),
    (
        "oracle_hcm",
        "https://ehap.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX",
        "oracle_hcm.json",
        "oraclecloud.com",
    ),
    ("jobvite", "starwoodcapitalgroup", "jobvite.html", "jobs.jobvite.com"),
    ("phenom", "https://careers.howardhughes.com/us/en", "phenom.html", "careers.howardhughes.com"),
    ("sf_rmk", "https://careers.suncommunities.com", "sf_rmk.html", "careers.suncommunities.com"),
    (
        "taleo",
        "https://phe.tbe.taleo.net/phe03/ats/careers/v2/searchResults?cws=40&org=ALEXANDRIARE",
        "taleo.html",
        "taleo.net",
    ),
    (
        "ukg",
        "https://recruiting2.ultipro.com/WAT1004WALLC/JobBoard/c2ab2071-d1bf-4d4d-82d2-fffd8240b6af",
        "ukg.html",
        "ultipro.com",
    ),
]


def _reader(
    tmp_path, fixture: str, host: str, robots_txt: str = ""
) -> tuple[BoardReader, list[str]]:
    body = (BOARDS / fixture).read_text()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200 if robots_txt else 404, text=robots_txt)
        seen.append(url)
        assert host in url
        return httpx.Response(200, text=body)

    http = HttpClient(tmp_path, "test-agent", transport=httpx.MockTransport(handler))
    return BoardReader(http, Robots(http)), seen


@pytest.mark.parametrize("platform,ident,fixture,host", CASES)
def test_reader_parses_real_payload(tmp_path, platform, ident, fixture, host):
    reader, seen = _reader(tmp_path, fixture, host)
    postings, source_url = reader.read(platform, ident)
    assert postings, f"{platform}: expected jobs from {fixture}"
    assert 1 <= len(postings) <= 3
    for p in postings:
        assert p.title.strip()
        assert p.source_url  # every posting is traceable
        if platform != "jazzhr":
            assert p.url and p.url.startswith("http")
    assert source_url and seen


def test_reader_respects_robots(tmp_path):
    reader, seen = _reader(
        tmp_path, "greenhouse.json", "greenhouse", robots_txt="User-agent: *\nDisallow: /"
    )
    postings, where = reader.read("greenhouse", "divcowest")
    assert postings is None and where.startswith("robots:")
    assert seen == []  # never requested the disallowed URL


def test_empty_board_is_zero_openings_not_failure(tmp_path):
    body = json.dumps({"jobs": []})
    http = HttpClient(
        tmp_path,
        "t",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(404 if r.url.path == "/robots.txt" else 200, text=body)
        ),
    )
    postings, _ = BoardReader(http, Robots(http)).read("greenhouse", "acme")
    assert postings == []  # read fine, 0 jobs -> counts as "checked"


def test_ukg_with_no_featured_jobs_is_not_reported_as_zero(tmp_path):
    page = "<script>initialFeaturedOpportunities: [],\n</script>"
    http = HttpClient(
        tmp_path,
        "t",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(404 if r.url.path == "/robots.txt" else 200, text=page)
        ),
    )
    postings, _ = BoardReader(http, Robots(http)).read(
        "ukg", "https://recruiting.ultipro.com/X/JobBoard/abc"
    )
    assert postings is None  # unknown, not "0 openings"


def test_board_404_falls_through(tmp_path):
    http = HttpClient(
        tmp_path, "t", transport=httpx.MockTransport(lambda r: httpx.Response(404, text=""))
    )
    postings, _ = BoardReader(http, Robots(http)).read("lever", "nope")
    assert postings is None


def test_icims_titles_drop_the_screen_reader_label(tmp_path):
    reader, _ = _reader(tmp_path, "icims.html", "icims.com")
    postings, _ = reader.read("icims", "https://careers-hines.icims.com")
    assert postings and not any(p.title.startswith("Title") for p in postings)


def test_workday_reads_past_page_two_when_total_is_only_on_page_one(tmp_path):
    """Workday sends `total` with the first page only; later pages say 0."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/robots.txt"):
            return httpx.Response(404)
        offset = json.loads(request.content)["offset"]
        n = 20 if offset < 60 else 5
        jobs = [{"title": f"Job {offset + i}", "externalPath": f"/job/x_{offset + i}",
                 "postedOn": "Posted Today"} for i in range(n)]  # fmt: skip
        return httpx.Response(200, json={"total": 65 if offset == 0 else 0, "jobPostings": jobs})

    http = HttpClient(tmp_path, "t", transport=httpx.MockTransport(handler))
    postings, _ = BoardReader(http, Robots(http)).read(
        "workday", "https://acme.wd1.myworkdayjobs.com/External"
    )
    assert len(postings) == 65


def test_departments_come_through_where_the_feed_has_them(tmp_path):
    for platform, ident, fixture, host in (
        ("jobvite", "starwoodcapitalgroup", "jobvite.html", "jobs.jobvite.com"),
        ("phenom", "https://careers.howardhughes.com/us/en", "phenom.html", "howardhughes"),
    ):
        reader, _ = _reader(tmp_path / platform, fixture, host)
        postings, _ = reader.read(platform, ident)
        assert postings and all(p.department for p in postings), platform
