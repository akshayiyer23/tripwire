"""Is a leader change a new person? A reappointment (the same person back in a role they held)
is not a buying signal, from any source: SEC 8-K, press releases, newsrooms or Clay."""

from __future__ import annotations

import re

_BACK = re.compile(
    r"\bre-?appointed\b|\bre-?appointment\b|\bre-?elected\b|\bre-?join\w*|\breturn(?:s|ed|ing)? (?:to (?:the|his|her|their) "
    r"(?:role|position)|as)\b|\bresum\w+ (?:the |his |her |their )?(?:role|position|duties)\b"
    r"|\bagain serve\b|\bonce again\b",
    re.I,
)
_SENTENCE = re.compile(r"(?<=[.;])\s+(?=[A-Z])")


def _title_re(title: str) -> str:
    return r"\s+".join(re.escape(w) for w in title.split())


def core_role(title: str) -> str:
    """'Interim Chief Financial Officer and Treasurer' -> 'Chief Financial Officer'."""
    t = re.sub(r"^(?:interim|acting|co-)\s*", "", title.strip(), flags=re.I)
    return re.split(r"\s+and\s+|\s*[,&/]\s*", t)[0].strip() or title


def is_reappointment(text: str | None, title: str | None = None) -> bool:
    """True when the text says the role went to someone coming back to it: "reappointed X as
    CEO", "re-elected", "returns as", or "previously served as [the Company's] CEO" (the same
    title, at this firm). With a title, only sentences naming that role count, so an 8-K that
    also re-elects directors doesn't hide a new CFO."""
    text = text or ""
    if title:
        title = core_role(title)
    for s in _SENTENCE.split(text):
        if title and not re.search(_title_re(title), s, re.I):
            continue
        if _BACK.search(s):
            return True
        if title and re.search(
            r"previously (?:served|was) as (?:the Company'?s |our |its )?"
            + _title_re(title)
            + r"(?!\s+(?:of|at|for)\s+(?!the Company))",
            s,
            re.I,
        ):
            return True
    return False


def recheck_stored(http) -> list[tuple[str, str, str]]:
    """Re-read every stored new_leader event's source (from the cache) and relabel the
    reappointments as 'other'. Returns (company_key, title, url) for each one changed."""
    from tripwire import db
    from tripwire.settings import DB_PATH
    from tripwire.sources.edgar_events import html_to_text, item_section

    con = db.connect(DB_PATH)
    try:
        rows = con.execute(
            """select distinct company_key, item_kind, source_url, leader_title,
                      coalesce(headline, '') || '. ' || coalesce(summary, '') || '. ' || coalesce(detail, '')
               from bronze.raw_events where label = 'new_leader'"""
        ).fetchall()
        changed = []
        for key, kind, url, title, own in rows:
            text = own
            if kind in ("8k_5.02", "8k_press", "news") and url:
                try:
                    page = http.get(
                        url, source="edgar" if "sec.gov" in url else "pages", ttl_hours=None
                    )
                    body = html_to_text(page.text, url)[0] if page.ok else ""
                    text += " " + (item_section(body, "5.02") if kind == "8k_5.02" else body)[:8000]
                except Exception:  # an unreachable page: judge on what's stored
                    pass
            if is_reappointment(text, title):
                # every document of the same filing (the 8-K and its press exhibit) goes too
                folder = url.rsplit("/", 1)[0] + "/" if "sec.gov/Archives" in url else url
                changed.append((key, title, url))
                con.execute(
                    """update bronze.raw_events set label = 'other',
                       classifier = coalesce(classifier, '') || '+reappointment'
                       where label = 'new_leader' and company_key = ?
                         and (source_url = ? or starts_with(source_url, ?))""",
                    [key, url, folder],
                )
        # earlier reappointments carry over to the rest of their filing (the 8-K and its exhibit)
        for key, url, title in con.execute(
            """select distinct n.company_key, n.source_url, n.leader_title
               from bronze.raw_events n join bronze.raw_events r
                 on r.company_key = n.company_key and r.classifier like '%+reappointment'
                and starts_with(n.source_url, regexp_replace(r.source_url, '[^/]+$', ''))
               where n.label = 'new_leader' and n.source_url like '%sec.gov/Archives%'"""
        ).fetchall():
            changed.append((key, title, url))
            con.execute(
                """update bronze.raw_events set label = 'other',
                   classifier = coalesce(classifier, '') || '+reappointment'
                   where label = 'new_leader' and company_key = ? and source_url = ?""",
                [key, url],
            )
    finally:
        con.close()
    return changed
