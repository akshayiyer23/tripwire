"""Events from public companies' own 8-K filings (free, official, dated).

  Item 2.01  completion of an acquisition or disposition        (last 90 days)
  Item 5.02  officer appointments                               (last 180 days)
  Item 7.01 / 8.01  press releases attached as Exhibit 99       (last 180 days; earnings
                    releases, Item 2.02, are skipped)
Each filing is labeled once by Haiku (filings never change, so the label is cached forever).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from tripwire.html_text import html_to_text
from tripwire.http import HttpClient
from tripwire.llm.classify_events import classify_filing
from tripwire.llm.client import LLM
from tripwire.models import Company, Event

WINDOW_DAYS = {"2.01": 90, "5.02": 180, "press": 180}
MAX_PRESS_PER_COMPANY = 12
_ITEM_HEAD = re.compile(r"\bItem\s*(\d\.\d\d)\b", re.I)


@dataclass
class Filing:
    accession: str
    filed: str
    report_date: str
    items: str
    primary_doc: str


def recent_8ks(
    http: HttpClient, cik: str, today: date, max_days: int | None = None
) -> list[Filing]:
    r = http.get(f"https://data.sec.gov/submissions/CIK{cik}.json", source="edgar", ttl_hours=24)
    if not r.ok:
        return []
    rec = r.json()["filings"]["recent"]
    oldest = today - timedelta(days=max_days or max(WINDOW_DAYS.values()))
    out = []
    for i, form in enumerate(rec["form"]):
        if form not in ("8-K", "8-K/A"):
            continue
        filed = rec["filingDate"][i]
        if date.fromisoformat(filed) < oldest:
            break  # newest first
        out.append(
            Filing(
                rec["accessionNumber"][i].replace("-", ""),
                filed,
                rec["reportDate"][i] or filed,
                rec["items"][i],
                rec["primaryDocument"][i],
            )
        )
    return out


def item_section(text: str, item: str) -> str:
    """The text under 'Item 2.01' up to the next 'Item x.xx' heading or the signatures."""
    t = " ".join(text.split())
    first = next((m for m in _ITEM_HEAD.finditer(t) if m.group(1) == item), None)
    if first is None:
        return ""
    start = first.start()
    ends = [m.start() for m in _ITEM_HEAD.finditer(t, start + 10) if m.group(1) != item][:1]
    sig = t.find("SIGNATURE", start)
    if sig > start:
        ends.append(sig)
    return t[start : min(ends) if ends else len(t)][:6000]


def _looks_like_headline(line: str) -> bool:
    if not 25 <= len(line) <= 250 or len(line.split()) < 5:
        return False
    if re.search(
        r"\.html?\b|^exhibit\s*99|contacts?:|^for immediate release|^\(?nyse|^news release$",
        line,
        re.I,
    ):
        return False
    return not line.isupper() or len(line.split()) >= 6


def press_release(http: HttpClient, cik: str, f: Filing) -> tuple[str, str, str] | None:
    """(exhibit url, headline line, text) for the Exhibit 99 press release, if any."""
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{f.accession}"
    idx = http.get(base + "/index.json", source="edgar", ttl_hours=None)
    if not idx.ok:
        return None
    ex = [
        x["name"]
        for x in idx.json()["directory"]["item"]
        if re.search(r"ex[-_]?99|exhibit[-_]?99|dex99", x["name"], re.I)
        and x["name"].endswith((".htm", ".html"))
    ]
    if not ex:
        return None
    url = f"{base}/{ex[0]}"
    doc = http.get(url, source="edgar", ttl_hours=None)
    if not doc.ok:
        return None
    text = html_to_text(doc.text, url)[0]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    headline = next((ln for ln in lines if _looks_like_headline(ln)), "")
    return url, headline, " ".join(text.split())[:4000]


def company_events(
    http: HttpClient,
    llm: LLM,
    c: Company,
    today: date,
    windows: dict[str, int] | None = None,
    max_press: int = MAX_PRESS_PER_COMPANY,
) -> list[Event]:
    """`windows` / `max_press` widen the look-back for a history backfill (`tripwire backfill`)."""
    window = windows or WINDOW_DAYS
    events: list[Event] = []
    press_seen = 0
    for f in recent_8ks(http, c.cik, today, max(window.values())):
        age = (today - date.fromisoformat(f.filed)).days
        doc_url = (
            f"https://www.sec.gov/Archives/edgar/data/{int(c.cik)}/{f.accession}/{f.primary_doc}"
        )
        jobs: list[tuple[str, str, str, str]] = []  # (kind, url, headline, text)
        if (
            "2.01" in f.items
            and age <= window["2.01"]
            or "5.02" in f.items
            and age <= window["5.02"]
        ):
            body = http.get(doc_url, source="edgar", ttl_hours=None)
            text = html_to_text(body.text, doc_url)[0] if body.ok else ""
            for item in ("2.01", "5.02"):
                if item in f.items and age <= window[item]:
                    sec = item_section(text, item)
                    if sec:
                        jobs.append((f"8k_{item}", doc_url, "", sec))
        if (
            ("7.01" in f.items or "8.01" in f.items)
            and "2.02" not in f.items
            and press_seen < max_press
        ):
            pr = press_release(http, c.cik, f)
            if pr:
                press_seen += 1
                jobs.append(("8k_press", pr[0], pr[1], pr[2]))
        for kind, url, headline, text in jobs:
            lab = classify_filing(llm, c.name, kind, text)
            if kind == "8k_2.01" and re.match(
                r"\s*item 2\.01[^.]*\.\s*as previously disclosed", text, re.I
            ):
                # the item only points back to an earlier 8-K: say what it reports, not the pointer
                headline = "Completed a previously disclosed acquisition or disposition of assets (8-K Item 2.01)"
            if kind == "8k_5.02":
                # Officer-change summaries tend to name the person; use a template instead.
                headline = (
                    f"Appointed {lab.leader_title}"
                    if lab.label == "new_leader"
                    else "Officer change (8-K Item 5.02)"
                )
            events.append(
                Event(
                    company_key=c.key,
                    source="edgar_8k",
                    item_kind=kind,
                    headline=(headline or lab.summary or f"8-K {kind[3:]}")[:300],
                    source_url=url,
                    event_date=f.report_date if kind != "8k_press" else f.filed,
                    label=lab.label,
                    leader_title=lab.leader_title,
                    summary=None if kind == "8k_5.02" else (lab.summary or None),
                )
            )
    return events
