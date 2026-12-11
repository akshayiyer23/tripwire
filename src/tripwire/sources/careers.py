"""Find a company's careers page and which job platform (ATS) it uses.

Discovery order: links on the homepage -> sitemap.xml -> common paths like /careers.
Every request checks robots.txt first. LinkedIn and Indeed links are never followed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from tripwire.http import HttpClient, Response
from tripwire.robots import Robots
from tripwire.sources.job_boards import workday_board

COMMON_PATHS = (
    "/careers",
    "/careers/",
    "/about/careers",
    "/about-us/careers",
    "/company/careers",
    "/join-us",
    "/join-our-team",
    "/careers-2",
    "/opportunities",
    "/employment",
    "/jobs",
)
CAREER_WORDS = re.compile(
    r"career|jobs?\b|join[-_ ]?(?:us|our)|opportunit|work[-_ ](?:with|for)[-_ ]us|employment|openings",
    re.I,
)
NEVER_FOLLOW = re.compile(r"linkedin\.com|indeed\.com|glassdoor\.com|ziprecruiter\.com")
_HREF = re.compile(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', re.I | re.S)
_SRC = re.compile(r'<(?:iframe|script)\b[^>]*src=["\']([^"\']+)["\']', re.I)
_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)

# (platform, regex). Group 1 is the board identifier the reader needs.
ATS_PATTERNS: list[tuple[str, str]] = [
    (
        "greenhouse",
        r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)",
    ),
    ("greenhouse", r"greenhouse\.io/embed/job_board(?:/js)?\?for=([A-Za-z0-9_-]+)"),
    ("lever", r"jobs\.lever\.co/([A-Za-z0-9_.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"),
    ("workable", r"apply\.workable\.com/([A-Za-z0-9_-]{2,})"),
    ("bamboohr", r"//([a-z0-9-]+)\.bamboohr\.com"),
    ("recruitee", r"//([a-z0-9-]+)\.recruitee\.com"),
    ("jazzhr", r"//([a-z0-9-]+)\.applytojob\.com"),
    ("rippling", r"ats\.rippling\.com/([A-Za-z0-9_-]+)"),
    (
        # any Workday careers URL (also JSON-escaped "https:\/\/..."); workday_board() reads it
        "workday",
        r"(https?:(?:\\?/){2}(?:[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com|wd\d+\.myworkdaysite\.com)(?:\\?/[A-Za-z0-9_.%-]+){1,6})",
    ),
    (
        "ukg",
        r"(https?://(?:recruiting2?\.ultipro\.com|[a-z0-9-]+\.rec\.pro\.ukg\.net)"
        r"/[A-Z0-9]+/JobBoard/[0-9a-f-]{36})",
    ),
    ("jobvite", r"jobs\.jobvite\.com/([A-Za-z0-9_-]+)"),
    (
        "taleo",
        r"(https?://[a-z0-9]+\.tbe\.taleo\.net/[a-z0-9]+/ats/careers/v2/searchResults\?[^\s\"'<>]*)",
    ),
    ("icims", r"(https?://(?:careers-|jobs-)?[a-z0-9-]+\.icims\.com)"),
    (
        "adp",
        r"workforcenow\.adp\.com/mascsr/default/mdf/recruitment/recruitment\.html\?cid=([0-9a-f-]{36})",
    ),
    ("paylocity", r"(https?://recruiting\.paylocity\.com/recruiting/jobs/All/[0-9a-f-]{36})"),
    (
        "oracle_hcm",
        r"(https?://[a-z0-9.-]+\.oraclecloud\.com/hcmUI/CandidateExperience/[a-z]{2}/sites/[A-Za-z0-9_]+)",
    ),
    # Seen on our firms but no allowed public feed (see docs/build-log.md): detection only.
    ("dayforce", r"(dayforcehcm\.com)"),
    ("paycom", r"(paycomonline\.net)"),
    ("smartrecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/([A-Za-z0-9_-]+)"),
    ("successfactors", r"(successfactors\.(?:com|eu)|sapsf\.com)"),
    ("clearcompany", r"(clearcompany\.com)"),
]
_BAD_SLUGS = {
    "embed",
    "js",
    "v1",
    "api",
    "jobs",
    "www",
    "careers",
    "apply",
    "static",
    "assets",
    "intranet",
    "en",
    "us",
}
_BAD_ICIMS = re.compile(r"//(?:www|intranet[-.][^/]*|[^/]*intranet[^/]*)\.icims\.com")


@dataclass
class CareersScan:
    homepage_status: int | str | None = None  # HTTP status, 'robots', or 'error'
    careers_url: str | None = None
    pages: list[tuple[str, str]] = field(default_factory=list)  # (url, html) we fetched
    detected: list[tuple[str, str]] = field(default_factory=list)  # (platform, board id)
    found_via: str | None = None  # 'homepage' | 'sitemap' | 'common_path'


def detect_ats(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for platform, rx in ATS_PATTERNS:
        if any(p == platform for p, _ in found):
            continue
        for m in re.finditer(rx, text):
            ident = m.group(1).replace("&amp;", "&")
            if platform == "workday":
                board = workday_board(ident)
                if not board:
                    continue  # a logo or login link without a site name: keep looking
                host, tenant, site = board
                ident = (
                    f"https://{host}/recruiting/{tenant}/{site}"
                    if host.startswith("wd")
                    else f"https://{host}/{site}"
                )
            if ident.lower() in _BAD_SLUGS:
                continue
            if platform == "icims" and _BAD_ICIMS.search(ident):
                continue
            found.append((platform, ident))
            break
    return found


def career_links(html: str, base: str) -> list[str]:
    out = []
    for href, text in _HREF.findall(html):
        label = re.sub(r"<[^>]+>", " ", text)
        if CAREER_WORDS.search(href) or CAREER_WORDS.search(label):
            url = urljoin(base, href.strip())
            if url.startswith("http") and not NEVER_FOLLOW.search(url):
                out.append(url)
    return list(dict.fromkeys(out))


class CareersFinder:
    def __init__(self, http: HttpClient, robots: Robots) -> None:
        self.http = http
        self.robots = robots

    def fetch(self, url: str) -> tuple[int | str, Response | None]:
        if not self.robots.allowed(url):
            return "robots", None
        try:
            r = self.http.get(url, source="pages", ttl_hours=24)
        except Exception:
            return "error", None
        return r.status, r

    def _homepage(self, domain: str) -> tuple[int | str, Response | None]:
        status, r = self.fetch(f"https://{domain}/")
        if (r is None or status != 200) and not domain.startswith("www."):
            s2, r2 = self.fetch(f"https://www.{domain}/")
            if r2 is not None and s2 == 200:
                return s2, r2
        return status, r

    def _sitemap_candidates(
        self, base: str, domain: str, words: re.Pattern = CAREER_WORDS
    ) -> list[str]:
        urls = self.robots.sitemaps(base) or [base + "/sitemap.xml", base + "/sitemap_index.xml"]
        found: list[str] = []
        for sm in urls[:2]:
            status, r = self.fetch(sm)
            if r is None or status != 200:
                continue
            locs = _LOC.findall(r.text)
            # A sitemap index points at more sitemaps: follow the one about pages, once.
            subs = [u for u in locs if u.endswith(".xml")]
            if subs and len(subs) == len(locs):
                pick = next((u for u in subs if "page" in u.lower()), subs[0])
                s2, r2 = self.fetch(pick)
                locs = _LOC.findall(r2.text) if r2 is not None and s2 == 200 else []
            found += [
                u
                for u in locs
                if words.search(urlparse(u).path)
                and domain.split(":")[0].removeprefix("www.") in urlparse(u).netloc
            ]
        # Shortest path first: /careers beats /careers/benefits-at-acme
        return sorted(dict.fromkeys(found), key=lambda u: len(urlparse(u).path))[:3]

    def find_page(
        self, domain: str, words: re.Pattern, paths: tuple[str, ...]
    ) -> tuple[str, str] | None:
        """Generic section finder (e.g. the newsroom): homepage links -> sitemap -> common paths."""
        status, home = self._homepage(domain)
        if home is None or status != 200:
            return None
        base = f"{urlparse(home.url).scheme}://{urlparse(home.url).netloc}"
        bare = domain.removeprefix("www.")
        links = [
            urljoin(home.url, h.strip())
            for h, text in _HREF.findall(home.text)
            if words.search(h) or words.search(re.sub(r"<[^>]+>", " ", text))
        ]
        links = [
            u
            for u in dict.fromkeys(links)
            if urlparse(u).netloc.removeprefix("www.").endswith(bare)
        ]
        for candidates in (
            links[:2],
            self._sitemap_candidates(base, domain, words),
            [base + p for p in paths],
        ):
            for url in candidates[:4]:
                s, page = self.fetch(url)
                if page is not None and s == 200 and page.url.rstrip("/") != home.url.rstrip("/"):
                    return page.url, page.text
        return None

    def scan(self, domain: str) -> CareersScan:
        out = CareersScan()
        status, home = self._homepage(domain)
        out.homepage_status = status
        if home is None or status != 200:
            return out
        out.pages.append((home.url, home.text))
        base = f"{urlparse(home.url).scheme}://{urlparse(home.url).netloc}"

        links = career_links(home.text, home.url)
        ats_links = [u for u in links if detect_ats(u)]
        same_site = [
            u
            for u in links
            if urlparse(u).netloc.removeprefix("www.").endswith(domain.removeprefix("www."))
        ]
        candidates, via = ats_links[:1] + same_site[:2], "homepage"
        if not candidates:
            candidates, via = self._sitemap_candidates(base, domain), "sitemap"
        if not candidates:
            candidates, via = [base + p for p in COMMON_PATHS], "common_path"

        tried = 0
        for url in candidates:
            if tried >= (6 if via == "common_path" else 3):
                break
            tried += 1
            s, page = self.fetch(url)
            if page is None or s != 200 or page.url.rstrip("/") == home.url.rstrip("/"):
                continue
            out.pages.append((page.url, page.text))
            out.careers_url = out.careers_url or page.url
            out.found_via = out.found_via or via
            # One hop deeper: the careers page often links or embeds the real job board.
            deeper = career_links(page.text, page.url) + [
                urljoin(page.url, s) for s in _SRC.findall(page.text)
            ]
            for d in [x for x in deeper if detect_ats(x)][:1]:
                s3, p3 = self.fetch(d)
                if p3 is not None and s3 == 200:
                    out.pages.append((p3.url, p3.text))
            if detect_ats(" ".join(u + " " + t for u, t in out.pages)):
                break
        if out.careers_url is None and ats_links:
            out.careers_url = ats_links[0]
        out.detected = detect_ats(" ".join(u + " " + t for u, t in out.pages))
        return out
