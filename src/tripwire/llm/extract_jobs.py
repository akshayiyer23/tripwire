"""Waterfall layer 4: Claude Haiku reads a careers page and lists the job postings on it.

Guardrail against invented jobs: every title Haiku returns must appear in the page text,
and every link must be a link that is actually on the page. Anything else is dropped and
counted, so we can report how often the model tried to add something that wasn't there.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from tripwire.html_text import html_to_text, norm
from tripwire.llm.client import LLM

MAX_PAGE_CHARS = 40_000  # ~10K tokens; longer pages are cut and flagged

SYSTEM = """You read the text of one company careers web page and report the job openings
listed on it. Links appear in the text as `anchor text <url>`.

Rules:
- Only report jobs that are listed on this page. Copy each title exactly as written.
- For each job, give the url that the page links to for that job, copied exactly, or null if
  the job has no link of its own.
- Do not report job categories, departments, benefits, "join our talent network" links, or
  generic "view all openings" links as jobs.
- page_kind is "job_list" if specific openings are listed, "no_openings" if the page says
  there are currently no openings, otherwise "no_job_list" (e.g. the openings are loaded
  elsewhere, or the page only describes culture and benefits)."""


class ExtractedJob(BaseModel):
    title: str
    url: str | None = None


class CareersPageRead(BaseModel):
    page_kind: Literal["job_list", "no_openings", "no_job_list"]
    jobs: list[ExtractedJob] = Field(default_factory=list)


@dataclass
class PageJobs:
    page_kind: str
    jobs: list[ExtractedJob] = field(default_factory=list)
    dropped_titles: list[str] = field(default_factory=list)  # not found on the page
    dropped_links: int = 0  # link not on the page; job kept, source falls back to page URL
    truncated: bool = False

    @property
    def checked(self) -> bool:
        """We 'checked' hiring if we saw real openings or an explicit 'no openings' notice."""
        return bool(self.jobs) or self.page_kind == "no_openings"


def validate(read: CareersPageRead, text: str, links: list[tuple[str, str]]) -> PageJobs:
    page_norm = norm(text)
    hrefs = {u for u, _ in links}
    out = PageJobs(page_kind=read.page_kind)
    seen: set[str] = set()
    for job in read.jobs:
        t = norm(job.title)
        if not t or t not in page_norm:
            out.dropped_titles.append(job.title)
            continue
        url = job.url if job.url in hrefs else None
        if job.url and url is None:
            out.dropped_links += 1
        key = f"{t}|{url}"
        if key in seen:
            continue
        seen.add(key)
        out.jobs.append(ExtractedJob(title=job.title.strip(), url=url))
    return out


def extract_jobs(llm: LLM, html: str, page_url: str, company: str) -> PageJobs:
    text, links = html_to_text(html, page_url)
    truncated = len(text) > MAX_PAGE_CHARS
    page = text[:MAX_PAGE_CHARS]
    read = llm.parse(
        bucket="careers_haiku",
        system=SYSTEM,
        user=f"Company: {company}\nPage URL: {page_url}\n\n<page>\n{page}\n</page>",
        output_model=CareersPageRead,
        max_tokens=4000,
    )
    result = validate(read, page, links)
    result.truncated = truncated
    return result
