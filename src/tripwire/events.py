"""Stage 3: events -> acquisition / fund close / new leader signals.

  EDGAR 8-K (public firms)     Items 2.01, 5.02 and press-release exhibits, labeled by Haiku
  Form D (all firms)           private fund raises, rule-based (no LLM)
  Newsroom (private firms)     the company's own news page, read by Haiku with checks
  PR Newswire RSS (all firms)  daily real-estate feeds, headlines naming a firm, labeled by Haiku
Skipped (see docs/build-log.md): Google News RSS (robots.txt), GDELT (rate-limited to nothing).
"""

from __future__ import annotations

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from tripwire.config import Config
from tripwire.html_text import norm
from tripwire.http import HttpClient, OfflineCacheMiss
from tripwire.llm.classify_events import classify_headlines
from tripwire.llm.client import LLM, LLMError
from tripwire.models import Company, Event
from tripwire.robots import Robots
from tripwire.sources import edgar_events, form_d, newsroom
from tripwire.spend import SpendCapExceeded


def leader_matches(title: str | None, wanted: list[str]) -> bool:
    """'Chief Investment Officer' matches 'chief investment officer'; 'CIO' matches 'cio'."""
    if not title:
        return False
    t = norm(title)
    for w in wanted:
        w = norm(w)
        if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", t):
            return True
    return False


class EventCollector:
    def __init__(self, cfg: Config, http: HttpClient, llm: LLM | None) -> None:
        self.cfg = cfg
        self.http = http
        self.llm = llm
        self.robots = Robots(http)
        self.today = datetime.now(UTC).date()
        self.errors: Counter[str] = Counter()  # real failures: a page or call that broke
        # Items the newsroom reader dropped because they couldn't be verified on the page (too old,
        # no date, headline not found). Filters doing their job, not failures; only counts > 0.
        self.dropped: Counter[str] = Counter()
        # company key -> read | not_found | no_domain | error | covered_by_8k (a public firm)
        self.newsroom: dict[str, str] = {}

    def _safe(self, fn, c: Company) -> list[Event]:
        try:
            return fn(c)
        except SpendCapExceeded:
            self.errors["spend_cap"] += 1
        except (LLMError, OfflineCacheMiss) as exc:
            self.errors[type(exc).__name__] += 1
        except Exception as exc:  # one bad page must not stop the run
            self.errors[f"error:{type(exc).__name__}"] += 1
        return []

    def _edgar(self, c: Company) -> list[Event]:
        return edgar_events.company_events(self.http, self.llm, c, self.today) if self.llm else []

    def _form_d(self, c: Company) -> list[Event]:
        return form_d.company_events(self.http, c, self.today)

    def _newsroom(self, c: Company) -> list[Event]:
        if not (self.llm and c.domain):
            self.newsroom[c.key] = "no_domain"
            return []
        self.newsroom[c.key] = "error"  # until it's read; an exception leaves it here
        page = newsroom.find_newsroom(self.http, self.robots, c.domain)
        if not page:
            self.newsroom[c.key] = "not_found"
            return []
        items, dropped = newsroom.read_newsroom(self.llm, page[1], page[0], c.name, self.today)
        self.newsroom[c.key] = "read"
        for reason, n in dropped.items():
            if n:
                self.dropped[f"newsroom_{reason}"] += n
        return [
            Event(
                c.key,
                "newsroom",
                "news",
                x.item.headline,
                x.item.url,
                x.item.date,
                x.label,
                x.leader_title,
            )
            for x in items
        ]

    def _wire(self, companies: list[Company]) -> list[Event]:
        items = newsroom.wire_items(self.http, self.robots)
        out = []
        for c in companies:
            mine = [i for i in items if newsroom.name_in_headline(c, i.headline)]
            if not mine or not self.llm:
                continue
            labels = self._safe(
                lambda c=c, mine=mine: classify_headlines(
                    self.llm, c.name, [i.headline for i in mine]
                ),
                c,
            )
            for lab in labels:
                i = mine[lab.index]
                out.append(
                    Event(
                        c.key,
                        "prnewswire",
                        "news",
                        i.headline,
                        i.url,
                        i.date,
                        lab.label,
                        lab.leader_title,
                        about_company=lab.about_company,
                    )
                )
        return out

    def run(self, companies: list[Company]) -> list[Event]:
        src = self.cfg.sources
        jobs: list[tuple[str, list[Company]]] = [("edgar", [c for c in companies if c.cik])]
        if src.form_d:
            jobs.append(("form_d", companies))
        news_targets = [
            c
            for c in companies
            if (not c.cik and src.newsroom_private) or (c.cik and src.newsroom_public)
        ]
        jobs.append(("newsroom", news_targets))
        for c in companies:  # a public firm's press releases arrive as 8-K filings instead
            if c.cik and not src.newsroom_public:
                self.newsroom[c.key] = "covered_by_8k"
        fns = {"edgar": self._edgar, "form_d": self._form_d, "newsroom": self._newsroom}
        events: list[Event] = []
        with ThreadPoolExecutor(8) as pool:
            for name, targets in jobs:
                for batch in pool.map(lambda c, f=fns[name]: self._safe(f, c), targets):
                    events += batch
        if src.wire_rss:
            events += self._wire(companies)
        return events
