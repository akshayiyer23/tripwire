"""Readers for public job-board feeds. Each returns a list of postings, or None if the
board couldn't be read (so the waterfall moves on). An empty list means "read it: 0 openings".

Layer 1 (job board APIs): greenhouse, lever, ashby, workable, bamboohr, recruitee, jazzhr, rippling
Layer 2 (enterprise ATS):  workday, ukg (featured jobs only), icims, adp, paylocity, oracle_hcm

Skipped on purpose (see docs/build-log.md): SmartRecruiters (robots.txt), Dayforce (403),
Paycom (allowed path doesn't serve jobs; everything else disallowed), UKG's JSON search
endpoint (robots.txt).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from html import unescape
from urllib.parse import urljoin, urlparse

from tripwire.http import HttpClient
from tripwire.models import Posting
from tripwire.robots import Robots

LAYER_1 = (
    "greenhouse",
    "lever",
    "ashby",
    "workable",
    "bamboohr",
    "recruitee",
    "jazzhr",
    "rippling",
)
LAYER_2 = (
    "workday", "ukg", "icims", "adp", "paylocity", "oracle_hcm", "jobvite", "taleo", "phenom",
    "sf_rmk",
)  # fmt: skip
WORKDAY_MAX_PAGES = 50  # 20 jobs per page: up to 1,000 postings per board
# The live lookup worker reads fewer pages (TRIPWIRE_WORKDAY_MAX_PAGES): Workday allows ~1 request
# every 2 s, so 50 pages alone would take 100 s; big boards are searched for scoring roles instead.
WORKDAY_SEARCH_WORDS = (
    "acquisitions",
    "asset management",
    "investment",
    "underwriting",
    "portfolio",
    "data",
)


def workday_max_pages() -> int:
    try:
        return max(1, int(os.environ.get("TRIPWIRE_WORKDAY_MAX_PAGES", WORKDAY_MAX_PAGES)))
    except ValueError:
        return WORKDAY_MAX_PAGES


class Blocked(Exception):
    """robots.txt disallows this URL."""


def _date_text(text: str) -> str | None:
    """'Dec 5, 2026' -> '2026-12-05'."""
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _iso(value) -> str | None:
    """Normalize the many date shapes boards use into YYYY-MM-DD (or None)."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):  # Lever: epoch milliseconds
        return datetime.fromtimestamp(value / 1000, UTC).date().isoformat()
    s = str(value)
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    return None


_WD_LOCALE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
_WD_NOT_SITE = {
    "wday",
    "job",
    "jobs",
    "details",
    "login",
    "assets",
    "introduceyourself",
    "apply",
    "userhome",
}


def workday_board(url: str) -> tuple[str, str, str] | None:
    """(host, tenant, site) of any Workday careers URL, or None. Handles
      https://acme.wd5.myworkdayjobs.com/External            (tenant in the host)
      https://acme.wd1.myworkdayjobs.com/en-US/External/job/Austin-TX/Analyst_R123
      https://wd1.myworkdaysite.com/en-US/recruiting/acme/AcmeCareers/login   (tenant in the path)
    plus JSON-escaped slashes, trailing junk and deep links to one job."""
    url = url.replace("\\/", "/").rstrip("\\/ ")
    m = re.match(
        r"https?://([a-z0-9-]+\.(?:wd\d+\.myworkdayjobs|myworkdaysite)\.com|wd\d+\.myworkdaysite\.com)(/[^?#\s\"'<>]*)?",
        url,
        re.I,
    )
    if not m:
        return None
    host = m.group(1).lower()
    parts = [x for x in (m.group(2) or "").split("/") if x]
    parts = [x for x in parts if not _WD_LOCALE.match(x)]
    if host.endswith(".myworkdaysite.com"):
        if len(parts) >= 3 and parts[0].lower() == "recruiting":
            tenant, site = parts[1], parts[2]
        else:
            return None
    else:
        tenant = host.split(".")[0]
        site = parts[0] if parts else ""
    if not site or site.lower() in _WD_NOT_SITE or not re.fullmatch(r"[A-Za-z0-9_-]+", site):
        return None
    return host, tenant, site


def workday_posted_on(text: str | None, today: date) -> str | None:
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago'. '30+ Days Ago' is unknown."""
    if not text:
        return None
    t = text.lower()
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\s+days? ago", t)
    if m and "+" not in t:
        return (today - timedelta(days=int(m.group(1)))).isoformat()
    return None


class BoardReader:
    def __init__(self, http: HttpClient, robots: Robots) -> None:
        self.http = http
        self.robots = robots
        self.today = datetime.now(UTC).date()

    def _get(self, url: str, **kw):
        if not self.robots.allowed(url):
            raise Blocked(url)
        return self.http.get(url, source="job_boards", ttl_hours=12, **kw)

    def _post(self, url: str, body: dict):
        if not self.robots.allowed(url):
            raise Blocked(url)
        return self.http.post(
            url,
            source="job_boards",
            json_body=body,
            ttl_hours=12,
            headers={"Accept": "application/json"},
        )

    def read(self, platform: str, ident: str) -> tuple[list[Posting] | None, str]:
        """Returns (postings or None, the URL we read)."""
        fn: Callable[[str], tuple[list[Posting] | None, str]] | None = getattr(
            self, f"_{platform}", None
        )
        if fn is None:
            return None, ""
        try:
            return fn(ident)
        except Blocked as b:
            return None, f"robots:{b}"
        except Exception as exc:  # malformed payloads: move on to the next layer
            return None, f"error:{type(exc).__name__}"

    # -- layer 1 -------------------------------------------------------------

    def _greenhouse(self, token):
        u = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
        r = self._get(u)
        if r.status != 200:
            return None, u
        return [
            Posting(
                j["title"],
                j.get("absolute_url"),
                u,
                _iso(j.get("first_published")),
                (j.get("location") or {}).get("name"),
            )
            for j in r.json()["jobs"]
        ], u

    def _lever(self, site):
        u = f"https://api.lever.co/v0/postings/{site}?mode=json"
        r = self._get(u)
        if r.status != 200:
            return None, u
        return [
            Posting(
                j["text"],
                j.get("hostedUrl"),
                u,
                _iso(j.get("createdAt")),
                (j.get("categories") or {}).get("location"),
            )
            for j in r.json()
        ], u

    def _ashby(self, board):
        u = f"https://api.ashbyhq.com/posting-api/job-board/{board}"
        r = self._get(u)
        if r.status != 200:
            return None, u
        return [
            Posting(j["title"], j.get("jobUrl"), u, _iso(j.get("publishedAt")), j.get("location"))
            for j in r.json()["jobs"]
        ], u

    def _workable(self, account):
        u = f"https://apply.workable.com/api/v1/widget/accounts/{account}"
        r = self._get(u)
        if r.status != 200:
            return None, u
        return [
            Posting(
                j["title"],
                j.get("url") or j.get("shortlink"),
                u,
                _iso(j.get("published_on") or j.get("created_at")),
                j.get("city"),
            )
            for j in r.json()["jobs"]
        ], u

    def _bamboohr(self, sub):
        u = f"https://{sub}.bamboohr.com/careers/list"
        r = self._get(u)
        if r.status != 200:
            return None, u
        out = []
        for j in r.json()["result"]:
            loc = j.get("location") or {}
            out.append(
                Posting(
                    j["jobOpeningName"],
                    f"https://{sub}.bamboohr.com/careers/{j['id']}",
                    u,
                    None,
                    ", ".join(x for x in (loc.get("city"), loc.get("state")) if x) or None,
                )
            )
        return out, u

    def _recruitee(self, sub):
        u = f"https://{sub}.recruitee.com/api/offers/"
        r = self._get(u)
        if r.status != 200:
            return None, u
        return [
            Posting(
                j["title"], j.get("careers_url"), u, _iso(j.get("published_at")), j.get("location")
            )
            for j in r.json()["offers"]
        ], u

    def _jazzhr(self, sub):
        u = f"https://{sub}.applytojob.com/apply"
        r = self._get(u)
        if r.status != 200:
            return None, u
        jobs, seen = [], set()
        for href, text in re.findall(
            r'<a[^>]+href="([^"]*/apply/[A-Za-z0-9]{6,}/[^"]*)"[^>]*>(.*?)</a>', r.text, re.S
        ):
            title = " ".join(unescape(re.sub(r"<[^>]+>", " ", text)).split())
            if title and href not in seen:
                seen.add(href)
                jobs.append(Posting(title, href, u))
        return jobs, u

    def _rippling(self, slug):
        u = f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs"
        r = self._get(u)
        if r.status != 200:
            return None, u
        return [
            Posting(j["name"], j.get("url"), u, None, (j.get("workLocation") or {}).get("label"))
            for j in r.json()
        ], u

    # -- layer 2 -------------------------------------------------------------

    def _workday(self, board_url):
        board = workday_board(board_url)
        if not board:
            return None, board_url
        host, tenant, site = board
        u = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
        link_base = (
            f"https://{host}/recruiting/{tenant}/{site}"
            if host.endswith(".myworkdaysite.com")
            else f"https://{host}/{site}"
        )
        jobs: list[Posting] = []
        seen: set[str] = set()

        def page(offset: int, search: str = "") -> tuple[int, int] | None:
            """One page of 20; returns (rows on the page, the board's total) or None on failure."""
            r = self._post(
                u, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": search}
            )
            if r.status != 200:
                return None
            data = r.json()
            batch = data.get("jobPostings") or []
            for j in batch:
                link = f"{link_base}{j.get('externalPath', '')}"
                if not j.get("title") or link in seen:
                    continue  # a malformed row on a later page shouldn't sink the whole board
                seen.add(link)
                jobs.append(Posting(j["title"], link, u, workday_posted_on(j.get("postedOn"), self.today),
                                    j.get("locationsText")))  # fmt: skip
            return len(batch), data.get("total") or 0

        total = 0
        for n in range(workday_max_pages()):
            got = page(n * 20)
            if got is None:
                return (jobs or None), u
            # Workday sends the total only with the first page; later pages say 0.
            total = total or got[1]
            if got[0] < 20 or len(jobs) >= total:
                break
        # A big board (an operator with 1,000+ property jobs) is read newest-first only so far: also
        # search it for the kinds of roles that score, so they aren't missed past the last page.
        if total > len(jobs):
            for word in WORKDAY_SEARCH_WORDS:
                if page(0, word) is None:
                    break
        return jobs, u

    def _jobvite(self, slug):
        """Jobvite's public career page lists every job in a table (no robots.txt on the host)."""
        u = f"https://jobs.jobvite.com/{slug}/jobs"
        r = self._get(u)
        if r.status != 200:
            return None, u
        jobs = []
        # Jobs are grouped under <h3> section headings: the department.
        parts = re.split(r'<h3 class="h2">(.*?)</h3>', r.text)
        sections = [(None, parts[0]), *zip(parts[1::2], parts[2::2], strict=False)]
        for dept, chunk in sections:
            for href, title, loc in re.findall(
                r'<td class="jv-job-list-name">\s*<a href="([^"]+)">(.*?)</a>.*?'
                r'<td class="jv-job-list-location">(.*?)</td>',
                chunk,
                re.S,
            ):
                where = " ".join(unescape(re.sub(r"<[^>]+>", " ", loc)).split()).replace(" ,", ",")
                team = unescape(dept).strip() if dept else None
                jobs.append(
                    Posting(unescape(title).strip(), urljoin(u, href), u, None, where or None, team)
                )
        return jobs, u

    def _taleo(self, search_url):
        """Taleo Business Edition's public search page: title link, then location."""
        u = search_url.replace("&amp;", "&")
        r = self._get(u)
        if r.status != 200:
            return None, u
        jobs, seen = [], set()
        # title link, then a <div> with the location and a <div> with the category
        for href, title, loc, dept in re.findall(
            r'<a href="([^"]*viewRequisition[^"]*)" class="viewJobLink">(.*?)</a></h4>\s*'
            r"<div[^>]*>(.*?)</div>\s*(?:<div[^>]*>(.*?)</div>)?",
            r.text,
            re.S,
        ):
            href = unescape(href)
            if href in seen:
                continue
            seen.add(href)
            jobs.append(
                Posting(unescape(title).strip(), href, u, None, unescape(loc).strip() or None,
                        unescape(dept).strip() or None)
            )  # fmt: skip
        return jobs, u

    def _phenom(self, base):
        """Phenom career sites (careers.<firm>.com/us/en) embed each results page as JSON."""
        base = base.rstrip("/")
        jobs, seen = [], set()
        for page in range(20):
            u = f"{base}/search-results" + (f"?from={page * 10}&s=1" if page else "")
            r = self._get(u)
            if r.status != 200:
                return (jobs or None), u
            i = r.text.find('"eagerLoadRefineSearch":')
            if i < 0:
                return (jobs or None), u
            data, _ = json.JSONDecoder().raw_decode(r.text, i + len('"eagerLoadRefineSearch":'))
            batch = (data.get("data") or {}).get("jobs") or []
            new = 0
            for j in batch:
                key = j.get("jobSeqNo") or j.get("jobId") or j.get("title")
                if not j.get("title") or key in seen:
                    continue
                seen.add(key)
                new += 1
                where = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
                link = j.get("applyUrl") or (
                    f"{base}/job/{j.get('jobSeqNo')}" if j.get("jobSeqNo") else None
                )
                jobs.append(Posting(j["title"], link, f"{base}/search-results",
                                    _iso(j.get("postedDate")), where or None,
                                    j.get("category") or j.get("subCategory")))  # fmt: skip
            if not new or len(jobs) >= (data.get("totalHits") or 0):
                break
        return jobs, f"{base}/search-results"

    def _sf_rmk(self, base):
        """SAP SuccessFactors career sites: a server-rendered results table, 25 rows a page."""
        base = base.rstrip("/")
        jobs, seen = [], set()
        for page in range(40):
            u = f"{base}/search/?q=&startrow={page * 25}"
            r = self._get(u)
            if r.status != 200:
                return (jobs or None), u
            new = 0
            for row in re.findall(r'<tr class="data-row">(.*?)</tr>', r.text, re.S):
                m = re.search(
                    r'<a[^>]+href="([^"]+)"[^>]*class="jobTitle-link"[^>]*>([^<]+)</a>', row
                ) or re.search(
                    r'<a[^>]+class="jobTitle-link"[^>]+href="([^"]+)"[^>]*>([^<]+)</a>', row
                )
                if not m or m.group(1) in seen:
                    continue
                seen.add(m.group(1))
                new += 1
                loc = re.search(r'<span class="jobLocation">\s*([^<]+?)\s*</span>', row)
                when = re.search(r'<span class="jobDate[^"]*">\s*([^<]+?)\s*</span>', row)
                jobs.append(Posting(unescape(m.group(2)).strip(), urljoin(base + "/", m.group(1)),
                                    f"{base}/search/", _date_text(when.group(1)) if when else None,
                                    loc.group(1) if loc else None))  # fmt: skip
            if not new:
                break
        return (jobs or None), f"{base}/search/"

    def _ukg(self, board_url):
        u = board_url.rstrip("/") + "/"
        r = self._get(u)
        if r.status != 200:
            return None, u
        m = re.search(r"initialFeaturedOpportunities:\s*(\[.*?\])\s*,\s*\n", r.text, re.S)
        if not m:
            return None, u
        jobs = [
            Posting(
                j["Title"],
                f"{u}OpportunityDetail?opportunityId={j['Id']}",
                u,
                _iso(j.get("PostedDate")),
            )
            for j in json.loads(m.group(1))
        ]
        # Only *featured* jobs are on the allowed page. Zero featured != zero openings.
        return (jobs or None), u

    def _icims(self, host):
        u = host.rstrip("/") + "/jobs/search?ss=1&in_iframe=1"
        r = self._get(u)
        if r.status != 200:
            return None, u
        jobs, seen = [], set()
        for href, text in re.findall(
            r'<a[^>]+href="([^"]*/jobs/\d+/[^"]*/job[^"]*)"[^>]*>(.*?)</a>', r.text, re.S
        ):
            # iCIMS puts a screen-reader label ("Title") inside the link: drop it first.
            text = re.sub(
                r'<[^>]*class="[^"]*field-label[^"]*"[^>]*>.*?</[^>]+>', " ", text, flags=re.S
            )
            title = " ".join(unescape(re.sub(r"<[^>]+>", " ", text)).split())
            key = re.search(r"/jobs/(\d+)/", href).group(1)
            if title and key not in seen and not title.lower().startswith(("apply", "view")):
                seen.add(key)
                jobs.append(Posting(title, href.split("?")[0], u))
        return jobs, u

    def _adp(self, cid):
        u = (
            "https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/"
            f"job-requisitions?cid={cid}&lang=en_US&locale=en_US&ccId=19000101_000001&$top=100"
        )
        r = self._get(u)
        if r.status != 200:
            return None, u
        board = f"https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid={cid}&ccId=19000101_000001&lang=en_US"
        out = []
        for j in r.json().get("jobRequisitions", []):
            locs = j.get("requisitionLocations") or [{}]
            city = ((locs[0].get("address") or {}).get("cityName")) if locs else None
            out.append(
                Posting(
                    j.get("requisitionTitle", "").strip(),
                    f"{board}&jobId={j.get('itemID')}",
                    u,
                    _iso(j.get("postDate")),
                    city,
                )
            )
        return out, u

    def _paylocity(self, board_url):
        r = self._get(board_url)
        if r.status != 200:
            return None, board_url
        m = re.search(r"window\.pageData\s*=\s*(\{.*?\});\s*\n", r.text, re.S)
        if not m:
            return None, board_url
        data = json.loads(m.group(1))
        return [
            Posting(
                j["JobTitle"],
                f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{j['JobId']}",
                board_url,
                _iso(j.get("PublishedDate")),
                j.get("LocationName"),
            )
            for j in data.get("Jobs", [])
        ], board_url

    def _oracle_hcm(self, site_url):
        p = urlparse(site_url)
        site = site_url.rstrip("/").rsplit("/", 1)[-1]
        u = (
            f"https://{p.netloc}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
            f"?onlyData=true&expand=requisitionList&finder=findReqs;siteNumber={site},limit=200"
        )
        r = self._get(u)
        if r.status != 200:
            return None, u
        items = r.json().get("items") or [{}]
        return [
            Posting(
                j["Title"],
                f"https://{p.netloc}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                u,
                _iso(j.get("PostedDate")),
                j.get("PrimaryLocation"),
            )
            for j in items[0].get("requisitionList", [])
        ], u
