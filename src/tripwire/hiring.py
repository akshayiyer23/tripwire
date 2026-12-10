"""The hiring waterfall: for each company, try sources in order and stop at the first that works.

  0. Externally managed REIT with no staff  -> hiring_status = externally_managed (not counted)
  1. Job board APIs        greenhouse, lever, ashby, workable, bamboohr, recruitee, jazzhr, rippling
  2. Enterprise ATS        workday, ukg (featured only), icims, adp, paylocity, oracle_hcm
  3. schema.org JSON-LD    JobPosting markup on the careers pages we fetched
  4. Claude Haiku          reads the careers page; titles/links must exist on the page ($0.25 cap)
  5. Clay                  results you imported with `tripwire clay:import-hiring` (weekly)
  7. Apollo                results from `tripwire apollo:jobs` (off by default, capped)
(6. Adzuna is skipped: its terms exclude lead generation. See docs/build-log.md.)

"Checked" means we found a jobs source we could read, even if it lists 0 roles.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from tripwire.llm.client import LLM, LLMError
from tripwire.llm.extract_jobs import extract_jobs
from tripwire.models import Company, HiringResult, Posting
from tripwire.sources.careers import CareersFinder
from tripwire.sources.job_boards import LAYER_1, LAYER_2, BoardReader
from tripwire.sources.jsonld import jobpostings_from_html
from tripwire.spend import SpendCapExceeded

LAYER_ORDER = LAYER_1 + LAYER_2
NO_FEED = {
    "dayforce",
    "paycom",
    "smartrecruiters",
    "taleo",
    "jobvite",
    "successfactors",
    "clearcompany",
}


@dataclass
class ImportedHiring:
    """A Clay or Apollo result for one company, loaded from the database."""

    source: str  # 'clay' | 'apollo'
    postings: list[Posting]
    checked: bool
    imported_at: str


def match_keywords(title: str, keywords: list[str], exclude: list[str] | None = None) -> list[str]:
    if exclude and any(x.lower() in title.lower() for x in exclude):
        return []
    return [
        k
        for k in keywords
        if re.search(rf"(?<![a-z0-9]){re.escape(k.lower())}(?![a-z0-9])", title.lower())
    ]


class HiringWaterfall:
    def __init__(
        self,
        finder: CareersFinder,
        reader: BoardReader,
        llm: LLM | None,
        imported: dict[str, ImportedHiring] | None = None,
    ) -> None:
        self.finder = finder
        self.reader = reader
        self.llm = llm
        self.imported = imported or {}
        self.haiku_cap_hit = False

    def check(self, c: Company) -> HiringResult:
        if c.externally_managed and not c.employees:
            who = c.manager_name or "an outside manager"
            return HiringResult(
                "externally_managed",
                layer="0_externally_managed",
                source="10-K",
                board_url=c.manager_evidence,
                note=f"managed by {who}",
            )
        result = self._check_known_board(c) if c.ats_board else None
        if result is None:
            result = (
                self._check_site(c) if c.domain else HiringResult("unchecked", reason="no_domain")
            )
        if result.status == "checked":
            return result
        # Layers 5 and 7: results imported from Clay / Apollo.
        imp = self.imported.get(c.key)
        if imp and imp.checked:
            layer = "7_apollo" if imp.source == "apollo" else "5_clay"  # clay, clay_predictleads
            return HiringResult(
                "checked",
                layer=layer,
                source=imp.source,
                careers_url=result.careers_url,
                postings=imp.postings,
                detected=result.detected,
                note=f"imported {imp.imported_at[:10]}",
            )
        return result

    def _check_known_board(self, c: Company) -> HiringResult | None:
        """A saved board (from Clay, board discovery, or an earlier site scan): read its public feed
        directly. No homepage needed, so a site that blocks cloud IPs (HTTP 403 in CI) still gets
        its jobs read. If the board stops working, the site is scanned as before."""
        platform, _, ident = (c.ats_board or "").partition("|")
        if platform not in LAYER_ORDER:
            return None
        postings, url = self.reader.read(platform, ident)
        if postings is None:
            return None  # fall back to scanning the site
        return HiringResult(
            "checked",
            layer="1_job_board_api" if platform in LAYER_1 else "2_enterprise_ats",
            source=platform,
            board_url=url,
            ats_board=c.ats_board,
            postings=postings,
            detected=[platform],
            note="featured openings only (full list is robots-disallowed)"
            if platform == "ukg"
            else "saved board read directly",
        )

    def _check_site(self, c: Company) -> HiringResult:
        scan = self.finder.scan(c.domain)
        detected = [p for p, _ in scan.detected]
        if scan.homepage_status != 200:
            reason = {"robots": "blocked_by_robots", "error": "site_unreachable"}.get(
                str(scan.homepage_status), f"homepage_http_{scan.homepage_status}"
            )
            return HiringResult("unchecked", reason=reason)

        # Layers 1-2: a public feed for the platform we detected.
        attempts = []
        for platform, ident in sorted(
            scan.detected, key=lambda d: LAYER_ORDER.index(d[0]) if d[0] in LAYER_ORDER else 99
        ):
            if platform not in LAYER_ORDER:
                continue
            postings, url = self.reader.read(platform, ident)
            attempts.append(f"{platform}:{'ok' if postings is not None else url or 'failed'}")
            if postings is not None:
                layer = "1_job_board_api" if platform in LAYER_1 else "2_enterprise_ats"
                note = (
                    "featured openings only (full list is robots-disallowed)"
                    if platform == "ukg"
                    else None
                )
                return HiringResult(
                    "checked",
                    layer=layer,
                    source=platform,
                    board_url=url,
                    careers_url=scan.careers_url,
                    ats_board=f"{platform}|{ident}",  # saved, so later runs skip the site scan
                    postings=postings,
                    detected=detected,
                    note=note,
                )

        # Layer 3: JobPosting markup on any page we fetched (skip the homepage's own markup noise).
        for url, html in scan.pages:
            found = jobpostings_from_html(html, url)
            if found:
                return HiringResult(
                    "checked",
                    layer="3_jsonld",
                    source="jsonld",
                    board_url=url,
                    careers_url=scan.careers_url,
                    postings=found,
                    detected=detected,
                )

        if not scan.careers_url:
            return HiringResult(
                "unchecked",
                reason="no_careers_page",
                detected=detected,
                note="; ".join(attempts) or None,
            )

        # Layer 4: Haiku reads the careers page.
        reason = "careers_page_without_job_list"
        page_html = next((h for u, h in scan.pages if u == scan.careers_url), None)
        if self.llm is not None and page_html and not self.haiku_cap_hit:
            try:
                read = extract_jobs(self.llm, page_html, scan.careers_url, c.name)
                if read.checked:
                    postings = [Posting(j.title, j.url, scan.careers_url) for j in read.jobs]
                    note = (
                        f"haiku dropped {len(read.dropped_titles)} title(s) not on page"
                        if read.dropped_titles
                        else None
                    )
                    return HiringResult(
                        "checked",
                        layer="4_haiku",
                        source="careers_page",
                        board_url=scan.careers_url,
                        careers_url=scan.careers_url,
                        postings=postings,
                        detected=detected,
                        note=note,
                    )
            except SpendCapExceeded:
                self.haiku_cap_hit = True
                reason = "haiku_cap_reached"
            except LLMError:
                reason = "haiku_error"
        elif self.llm is None:
            reason = "haiku_disabled"

        no_feed = [p for p in detected if p in NO_FEED]
        failed = [a.split(":", 1)[0] for a in attempts if not a.endswith(":ok")]
        if reason == "careers_page_without_job_list":
            if failed and failed[0] == "ukg":
                reason = "ukg_no_featured_jobs"  # page read fine; full list is robots-disallowed
            elif failed:
                reason = f"ats_feed_failed:{failed[0]}"
            elif no_feed:
                reason = f"jobs_on_{no_feed[0]}_no_public_feed"
        return HiringResult(
            "unchecked",
            reason=reason,
            careers_url=scan.careers_url,
            detected=detected,
            note="; ".join(attempts) or None,
        )

    def run(self, companies: list[Company], workers: int = 16) -> list[HiringResult]:
        with ThreadPoolExecutor(workers) as pool:
            return list(pool.map(self.check, companies))
