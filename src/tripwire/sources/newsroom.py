"""Company newsrooms and press-release wires (Google News RSS is robots-disallowed; GDELT
rate-limits us to nothing. See docs/build-log.md).

Newsroom: find the company's news/press page; Haiku lists the dated items and labels them.
Layouts differ too much for fixed rules (some sites put the date inside the link, others put the
headline outside it), but every headline, link and date Haiku returns must appear on the page.
Items without a date on the page are dropped: no date, no signal. Haiku re-reads a page only
when its set of links changes.

Wire: PR Newswire's real-estate RSS feeds (allowed; ~20 items covering ~3 days each), read daily
so history accumulates. A headline is matched to a firm only if it contains the firm's name.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from email.utils import parsedate_to_datetime

from pydantic import BaseModel

from tripwire.config import normalize_name
from tripwire.html_text import html_to_text, norm
from tripwire.http import HttpClient
from tripwire.llm.classify_events import Label, title_supported
from tripwire.llm.client import LLM
from tripwire.models import Company
from tripwire.robots import Robots
from tripwire.sources.careers import CareersFinder

NEWS_WORDS = re.compile(r"\bnews\b|newsroom|press|media[-_ ]?(?:center|room)|announcements?", re.I)
NEWS_PATHS = (
    "/news",
    "/news/",
    "/newsroom",
    "/press",
    "/press-releases",
    "/media",
    "/news-and-insights",
    "/about/news",
    "/company/news",
)
WINDOW_DAYS = 180
WIRE_FEEDS = (
    "https://www.prnewswire.com/rss/financial-services-latest-news/real-estate-list.rss",
    "https://www.prnewswire.com/rss/general-business-latest-news/commercial-real-estate-list.rss",
)

_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
# Explicit table: deriving the number from the regex list above was off by one after "sept".
_MONTH_NUM = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        start=1,
    )
}
_DATE = re.compile(
    rf"\b(?:(?P<mon>(?:{_MONTHS})[a-z]*)\.?\s+(?P<day>\d{{1,2}}),?\s+(?P<year>20\d\d)"
    rf"|(?P<day2>\d{{1,2}})\s+(?P<mon2>(?:{_MONTHS})[a-z]*)\.?,?\s+(?P<year2>20\d\d)"
    r"|(?P<iso>20\d\d-\d\d-\d\d)"
    r"|(?P<m3>\d{1,2})/(?P<d3>\d{1,2})/(?P<y3>20\d\d))\b",
    re.I,
)


@dataclass
class NewsItem:
    headline: str
    url: str
    date: str  # ISO


def parse_date(text: str) -> str | None:
    m = _DATE.search(text)
    if not m:
        return None
    try:
        if m.group("iso"):
            return date.fromisoformat(m.group("iso")).isoformat()
        if m.group("y3"):
            return date(int(m.group("y3")), int(m.group("m3")), int(m.group("d3"))).isoformat()
        mon = (m.group("mon") or m.group("mon2"))[:3].lower()
        day = int(m.group("day") or m.group("day2"))
        year = int(m.group("year") or m.group("year2"))
        return date(year, _MONTH_NUM[mon], day).isoformat()
    except ValueError:
        return None


NEWS_SYSTEM = """You read the text of one company's news / press web page. Links appear as
`text <url>`. List the news items on the page that are about THIS company.
For each item give:
- headline: copied exactly from the page
- url: the item's link copied exactly from the page, or null
- date_text: the item's date exactly as printed on the page, or null if none is shown
- label: "acquisition" (the company buys property/portfolio/company), "fund_close" (closes or
  raises a fund), "new_leader" (hires/promotes an executive), "disposition" (sells assets), "other"
- leader_title: for new_leader, the role as written in the headline, else null
Never include people's names in any field except when they are part of the copied headline."""


class PageNewsItem(BaseModel):
    headline: str
    url: str | None = None
    date_text: str | None = None
    label: Label
    leader_title: str | None = None


class PageNews(BaseModel):
    items: list[PageNewsItem]


@dataclass
class LabeledNews:
    item: NewsItem
    label: str
    leader_title: str | None


def read_newsroom(
    llm: LLM, html: str, page_url: str, company: str, today: date
) -> tuple[list[LabeledNews], dict[str, int]]:
    """Haiku lists dated items; every headline, link and date must be on the page.
    Returns (items within the window, {reason: count} for items dropped)."""
    text, links = html_to_text(html, page_url)
    hrefs = {u for u, _ in links}
    fingerprint = "|".join(sorted(hrefs))  # unchanged links -> reuse the cached answer
    page = text[:30_000]
    out = llm.parse(
        bucket="events_haiku",
        system=NEWS_SYSTEM,
        output_model=PageNews,
        max_tokens=12000,
        user=f"Company: {company}\nPage URL: {page_url}\n\n<page>\n{page}\n</page>",
        cache_key=f"newsroom|{company}|{page_url}|{fingerprint}",
    )
    page_norm, kept = norm(page), []
    dropped = dict.fromkeys(
        ("headline_not_on_page", "no_date_on_page", "date_not_on_page", "older_than_window"), 0
    )
    for it in out.items:
        d = parse_date(it.date_text or "")
        if not (it.headline and norm(it.headline) in page_norm):
            dropped["headline_not_on_page"] += 1
            continue
        if not it.date_text or not d:
            dropped["no_date_on_page"] += 1
            continue
        if norm(it.date_text) not in page_norm:
            dropped["date_not_on_page"] += 1
            continue
        label, title = it.label, it.leader_title
        if label == "new_leader" and not title_supported(title, it.headline):
            label, title = "other", None
        if not 0 <= (today - date.fromisoformat(d)).days <= WINDOW_DAYS:
            dropped["older_than_window"] += 1
            continue
        url = it.url if it.url in hrefs else page_url
        kept.append(LabeledNews(NewsItem(it.headline.strip(), url, d), label, title))
    return kept, dropped


def find_newsroom(http: HttpClient, robots: Robots, domain: str) -> tuple[str, str] | None:
    return CareersFinder(http, robots).find_page(domain, NEWS_WORDS, NEWS_PATHS)


# -- PR Newswire -----------------------------------------------------------------------


def wire_items(http: HttpClient, robots: Robots) -> list[NewsItem]:
    out = []
    for feed in WIRE_FEEDS:
        if not robots.allowed(feed):
            continue
        r = http.get(feed, source="news", ttl_hours=6)
        if not r.ok:
            continue
        for it in ET.fromstring(r.text).findall("./channel/item"):
            title, link, pub = it.findtext("title"), it.findtext("link"), it.findtext("pubDate")
            if not (title and link and pub):
                continue
            try:
                d = parsedate_to_datetime(pub).date().isoformat()
            except (TypeError, ValueError):
                continue
            out.append(NewsItem(" ".join(title.split()), link.strip(), d))
    return out


def name_in_headline(company: Company, headline: str) -> bool:
    """The firm's full (normalized) name must appear as whole words in the headline."""
    n = normalize_name(company.name)
    if len(n) < 5 or len(n.split()) == 1 and len(n) < 7:
        return False  # too short to match safely (e.g. "udr")
    return (
        re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", normalize_name(headline)) is not None
    )


def recent(items: list[NewsItem], today: date, days: int = WINDOW_DAYS) -> list[NewsItem]:
    return [i for i in items if 0 <= (today - date.fromisoformat(i.date)).days <= days]
