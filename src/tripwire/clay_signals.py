"""Import the Clay signals export (jobs, news, job-board URLs) into bronze, with every drop logged.

Input: data/imports/clay_signals.csv (gitignored). Columns used:
  id                   our company key (cik:... / domain:...)
  Website Final        a domain, used only when we have none
  Employee Count       used only when we have none
  Use AI Source Page   the job board Claygent found -> saved as the firm's ATS board
  Formula              jobs JSON: [{title, url, postedDate, location}]
  Real Estate Events   news JSON: [{type, summary, amount, city, country, date, sourceUrl}]
  jobs                 Claygent's notes (logged only)
"Jobs_JSON" and "Recent Real Estate" are truncated previews and are ignored.

Jobs -> hiring signals, corporate roles only (property-level roles are dropped). News ->
deal / fund close / new leader signals, each re-checked against its summary:
  * the firm must be the one acting (not the buyer of its asset, not a subsidiary's executive)
  * sales, financings and reappointments are not buying signals
  * a succession that takes effect months from now counts half
  * many deals in one release on one day collapse into one "deal activity" signal
  * anything already found from SEC filings or newsrooms (same URL, or same firm + type
    within 7 days) is skipped
Everything imported is tagged source=clay.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from tripwire import db
from tripwire.config import Config
from tripwire.events import leader_matches
from tripwire.geo import NON_US, US, find_place
from tripwire.leaders import is_reappointment
from tripwire.llm.copy import display_name
from tripwire.money import REDEPLOY_MIN_USD, fmt, largest_amount
from tripwire.settings import DB_PATH, EXPORTS_DIR
from tripwire.sources.careers import detect_ats

# Same identity as silver.stg_companies and Company.key: cik, else domain, else name.
KEY_SQL = "coalesce('cik:' || cik, 'domain:' || lower(domain), 'name:' || lower(trim(name)))"
LOOKBACK_DAYS = 90
# Job-board vendors: a careers page hosted here is not one of the firm's own domains.
_ATS_HOSTS = ("myworkdayjobs", "lever.co", "jobvite", "taleo", "greenhouse", "ultipro", "ukg",
              "icims", "paycom", "adp.com", "appone", "dayforce", "paylocity", "smartrecruiters")  # fmt: skip
BAD_ANCHOR_DAYS = 180  # every dated job older than this -> the dates are wrong, not the jobs
SAVE_BOARDS = {"workday", "lever", "jobvite", "taleo", "greenhouse", "ukg"}
FUTURE_EFFECTIVE_DAYS = 30  # a leader starting later than this counts half
HALF = 0.5

# -- jobs ---------------------------------------------------------------------------------

_PROPERTY_ROLE = re.compile(
    r"maintenance|leasing|tenant|property portfolio|porter|custodian|janitor|\bstore\b|warehouse"
    r"|forklift|\bresident"
    r"|building (?:technology|engineer|systems)"
    r"|community relations|superintendent|admin(?:istrative)? assistant|facilit|property manager"
    r"|tenant coordinator|shipping|receiving|housekeep|concierge|groundskeep|laboratory operations"
    r"|\btrainer\b|general manager|\bdriver\b|technician"
    # hospitality, venue and store roles (Ryman, Kite's Starbucks, SmartStop stores)
    r"|\bcook\b|\bserver\b|restaurant|\bretail\b|tour guide|\baudio\b|lighting|\bvenue\b|valet"
    r"|\btrash\b|make ready|barista|starbucks|shift supervisor|district manager|building engineer"
    r"|chief engineer|property administrator|property coordinator|tenant coordinat",
    re.I,
)
# (category, pattern). First match wins; the category is stored as the matched keyword.
_CORPORATE_ROLE = [
    ("investor_relations", r"investor relations"),
    ("acquisitions", r"acquisition"),
    ("asset_portfolio_management", r"asset manag|portfolio (?:manag|analyst)"),
    ("investments", r"\binvest(?:ment|ments|ing)?\b|debt investment|underwrit"),
    (
        "fund_corporate_finance",
        r"\bfund\b|capital markets|corporate finance|treasury|controller|fp&a|accountant|accounting"
        r"|\btax\b|financial analyst|financial reporting",
    ),
    (
        "data_tech",
        r"\bdata\b|analytics|software|\bai\b|machine learning|information technology|technology"
        r"|network engineer|cyber|cloud|developer|systems engineer",
    ),
    ("analyst", r"\banalyst\b"),
]


def classify_job(title: str) -> tuple[str | None, str]:
    """(category, '') for a corporate role, (None, reason) otherwise."""
    m = _PROPERTY_ROLE.search(title)
    if m:
        return None, f"property-level role ('{m.group(0).lower()}')"
    if re.search(r"\bIT\b", title):  # case-sensitive: the word "it" is not IT
        return "data_tech", ""
    for cat, pat in _CORPORATE_ROLE:
        if re.search(pat, title, re.I):
            return cat, ""
    return None, "not a corporate role on the list"


def bad_date_anchor(jobs: list[dict], run_date: date) -> bool:
    """Every dated job is more than 180 days old: the dates are an artifact (e.g. a requisition
    created date), so they are discarded rather than trusted."""
    dates = [_iso(j.get("postedDate")) for j in jobs]
    dates = [d for d in dates if d]
    return bool(dates) and all((run_date - d).days > BAD_ANCHOR_DAYS for d in dates)


def job_date(raw: str | None, run_date: date, discard: bool) -> tuple[date | None, str, str]:
    """(posted date or None, confidence, drop reason or '')."""
    d = None if discard else _iso(raw)
    if d is None:
        return None, "low", ""  # unknown: counts as first seen today
    if d > run_date:
        return None, "", f"posted date {d} is in the future"
    if (run_date - d).days > LOOKBACK_DAYS:
        return None, "", f"posted {d}, older than {LOOKBACK_DAYS} days"
    return d, "high", ""


def _iso(s: str | None) -> date | None:
    try:
        return date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


# -- news ---------------------------------------------------------------------------------

_SALE = re.compile(
    r"\b(sold|sells|sale of|completed the sale|disposed|disposition|agreed to sell|to be acquired"
    r"|acquisition from|agreed to contribute)\b",
    re.I,
)
_FINANCING = re.compile(
    r"\b(?:secured|obtained|entered into|completed|closed)\s+(?:an?\s+|the\s+)?"
    r"(?:\$[\d.,]+\s*(?:million|billion|[mb]n?)?\s*(?:[A-Z]{3}\s+)?)?(?:in\s+)?(?:[\w-]+\s+){0,3}"
    r"(?:loan|financing|refinancing|credit facility|loan facility)\b|\brefinanc",
    re.I,
)
_BUY = re.compile(
    r"acqui[rs]|purchas|bought|joint venture|invest|develop|broke ground|ground lease|originat"
    r"|provided|expansion|took control|launched|formed|\bplans?\b|construct",
    re.I,
)
_FUND = re.compile(r"\bfund\b|platform|capital raise|\braised\b|commitments", re.I)
_SUB_ROLE = re.compile(r"\bregion(?:al)?\b|\bsubsidiary\b|\bdivision\b", re.I)
# C-suite and "Head of" roles first; a bare "President" only if nothing else is named
# ("Executive Vice President and Chief Financial Officer" is a CFO, not a president).
_ROLE = re.compile(
    r"(Chief [A-Z][a-z]+ Officer|Head of [A-Z][A-Za-z&]*(?: [A-Z][A-Za-z&]*)*|"
    r"\bCFO\b|\bCOO\b|\bCIO\b|\bCEO\b|\bCTO\b)"
)
_PRESIDENT = re.compile(r"(?<!Vice )\bPresident\b")
_EFFECTIVE = re.compile(r"effective\s+([A-Z][a-z]+ \d{1,2}(?:, \d{4})?)")


@dataclass
class Firm:
    key: str
    name: str
    ticker: str | None = None
    clay_name: str = ""

    @property
    def names(self) -> list[str]:
        out = {display_name(self.name), display_name(self.clay_name or self.name)}
        for n in list(out):
            first = n.split()[0] if n.split() else ""
            if len(first) >= 3 and first.lower() not in {"the", "first", "american", "one"}:
                out.add(first)
        if self.ticker:
            out.add(self.ticker)
        return sorted((x for x in out if x), key=len, reverse=True)


def firm_is_actor(summary: str, firm: Firm) -> bool:
    """The summary's subject is the firm (or its JV / affiliate / subsidiary), not a counterparty."""
    s = re.sub(r"^(?:a|an|the)\s+", "", summary.strip(), flags=re.I)
    for n in firm.names:
        n_ = re.escape(n)
        if re.match(rf"{n_}\b", s, re.I):
            return True
        if re.match(rf"joint venture (?:between|of|led by) {n_}\b", s, re.I):
            return True
        if re.match(rf"{n_}\b[\w\s.&'-]{{0,30}}(?:affiliate|subsidiary)", s, re.I):
            return True
        if re.match(
            rf"[^,]{{0,60}}, an? {n_}\b[\w\s.&'-]{{0,20}}(?:subsidiary|affiliate)", s, re.I
        ):
            return True
    return False


def effective_date(summary: str, announced: date) -> date | None:
    m = _EFFECTIVE.search(summary)
    if not m:
        return None
    text = m.group(1) if "," in m.group(1) else f"{m.group(1)}, {announced.year}"
    try:
        return datetime.strptime(text, "%B %d, %Y").date()
    except ValueError:
        return None


@dataclass
class Verdict:
    keep: bool
    label: str = ""  # acquisition | fund_close | new_leader
    weight: float = 1.0
    leader_title: str | None = None
    reason: str = ""


def judge_event(e: dict, firm: Firm, run_date: date, leader_titles: list[str]) -> Verdict:
    """Re-check Clay's label against its own summary."""
    summary = (e.get("summary") or "").strip()
    kind = (e.get("type") or "").lower()
    if not e.get("sourceUrl"):
        return Verdict(False, reason="no sourceUrl")
    d = _iso(e.get("date"))
    if d is None:
        return Verdict(False, reason="no date")
    if d > run_date:
        return Verdict(False, reason=f"dated {d}, in the future")
    if (run_date - d).days > LOOKBACK_DAYS:
        return Verdict(False, reason=f"dated {d}, before {run_date - timedelta(LOOKBACK_DAYS)}")
    amount = largest_amount(e.get("amount"), summary)
    if not firm_is_actor(summary, firm):
        if firm_is_seller(summary, firm):
            return _redeploy(amount, "a sale (the firm is the seller)")
        return Verdict(False, reason="another company is the actor (the firm is the counterparty)")

    if kind == "new_leader":
        if is_reappointment(summary):
            return Verdict(False, reason="reappointment, not a new person")
        m = _ROLE.search(summary) or _PRESIDENT.search(summary)
        role = m.group(0) if m else None
        if role is None:
            return Verdict(False, reason="no senior role named")
        after = summary[m.end() : m.end() + 80]
        sub = re.match(r"\s+of\s+([A-Z][\w.&' -]+)", after)
        if _SUB_ROLE.search(summary) or (
            sub and not any(n.lower() in sub.group(1).lower() for n in firm.names)
        ):
            return Verdict(False, reason=f"{role} of a subsidiary or region, not the firm itself")
        if not leader_matches(role, leader_titles):
            return Verdict(False, reason=f"{role} is not one of the leader titles")
        eff = effective_date(summary, d)
        if eff and (eff - run_date).days > FUTURE_EFFECTIVE_DAYS:
            return Verdict(True, "new_leader", HALF, role, f"takes effect {eff}: half weight")
        return Verdict(True, "new_leader", 1.0, role)

    if _SALE.search(summary):
        return _redeploy(amount, "a sale")
    if _FINANCING.search(summary) and not re.search(r"\bprovided\b", summary, re.I):
        return _redeploy(amount, "a financing")
    if kind == "fund_close":
        if _FUND.search(summary) and not re.search(r"\binvestment in\b", summary, re.I):
            return Verdict(True, "fund_close")
        kind = "deal"  # e.g. an investment in a joint venture: a deal, not a fund close
    if _BUY.search(summary):
        return Verdict(
            True,
            "acquisition",
            reason="relabeled from fund_close" if e.get("type") == "fund_close" else "",
        )
    return Verdict(False, reason="not an acquisition, investment or fund close")


def _redeploy(amount: float, what: str) -> Verdict:
    """Sales and financings of $100M+ free up capital to redeploy: kept at half a deal's weight."""
    if amount >= REDEPLOY_MIN_USD:
        return Verdict(
            True,
            "capital_redeploy",
            HALF,
            reason=f"{what} of {fmt(amount)}: capital to redeploy (added back)",
        )
    return Verdict(False, reason=f"{what} under $100M" if amount else f"{what}, no amount given")


def firm_is_seller(summary: str, firm: Firm) -> bool:
    """'Brookdale completed its acquisition from Welltower of ...': the firm sold."""
    return any(
        re.search(rf"\b(?:from|with)\s+{re.escape(n)}\b", summary, re.I) for n in firm.names
    ) and bool(re.search(r"acqui[rs]|purchas|bought", summary, re.I))


def event_geography(e: dict) -> str:
    c = (e.get("country") or "").strip()
    if c in (US, NON_US):
        return c
    geo, _ = find_place(" ".join(x for x in (e.get("city"), e.get("summary")) if x))
    return geo


@dataclass
class ClayEvent:
    firm_key: str
    label: str
    headline: str
    summary: str
    url: str
    date: date
    weight: float
    geography: str
    location: str | None
    leader_title: str | None = None
    n_merged: int = 1


def collapse(events: list[ClayEvent], firm: Firm) -> list[ClayEvent]:
    """Several deals in one release on one day -> one 'deal activity' signal."""
    groups: dict[tuple, list[ClayEvent]] = defaultdict(list)
    out = []
    for ev in events:
        if ev.label == "acquisition":
            groups[(ev.date, ev.url)].append(ev)
        else:
            out.append(ev)
    for (d, url), evs in groups.items():
        if len(evs) == 1:
            out.append(evs[0])
            continue
        cities = list(dict.fromkeys(e.location for e in evs if e.location))
        geo = US if any(e.geography == US for e in evs) else evs[0].geography
        biggest = max(evs, key=lambda e: largest_amount(e.summary))
        where = f" ({', '.join(cities[:6])})" if cities else ""
        headline = f"{display_name(firm.name)} announced {len(evs)} deals in one release{where}"
        out.append(
            ClayEvent(
                firm.key,
                "acquisition",
                headline,
                biggest.summary,
                url,
                d,
                max(e.weight for e in evs),
                geo,
                ", ".join(cities[:6]) or None,
                n_merged=len(evs),
            )  # fmt: skip
        )
    return out


def is_duplicate(ev: ClayEvent, existing: list[tuple[str, str, date, str]]) -> str | None:
    """existing = [(company_key, signal type, date, url)] from SEC / newsroom signals."""
    stype = "new_leader" if ev.label == "new_leader" else "acquisition_or_fund_close"
    for key, t, d, url in existing:
        if url and url == ev.url:
            return f"already found from its {'SEC filing' if 'sec.gov' in url else 'source'} (same URL)"
        if key == ev.firm_key and t == stype and abs((d - ev.date).days) <= 7:
            return f"same firm and type within 7 days of an existing signal ({d})"
    return None


# -- import -------------------------------------------------------------------------------


@dataclass
class ImportStats:
    rows: int = 0
    firms_matched: int = 0
    jobs_kept: int = 0
    jobs_low_confidence: int = 0
    events_kept: dict[str, int] = field(default_factory=dict)
    events_half_weight: int = 0
    events_merged_away: int = 0
    boards_saved: list[str] = field(default_factory=list)
    domains_saved: int = 0
    dropped: list[tuple[str, str, str, str]] = field(default_factory=list)  # firm, kind, item, why
    log_path: Path | None = None


def read_rows(path: Path) -> list[dict]:
    csv.field_size_limit(sys.maxsize)
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _json_list(cell: str) -> list[dict]:
    cell = (cell or "").strip()
    if not cell:
        return []
    data = json.loads(cell)
    return data if isinstance(data, list) else []


def import_signals(cfg: Config, path: Path, run_date: date | None = None) -> ImportStats:
    run_date = run_date or date.today()
    now = datetime.now(UTC)
    import_id = f"clay-{now:%Y%m%dT%H%M%SZ}"
    st = ImportStats()
    titles = cfg.signals.new_leader.titles
    con = db.connect(DB_PATH)
    try:
        latest = con.execute(
            f"""select {KEY_SQL}, name, ticker, domain, employees
                from silver.stg_companies where config_name = ?""",
            [cfg.name],
        ).fetchall()
        firms = {k: Firm(k, n, t) for k, n, t, _, _ in latest}
        have = {k: (dom, emp) for k, _, _, dom, emp in latest}
        existing = [
            (k, t, d, u)
            for k, t, d, u in con.execute(
                """select company_key, signal_type, signal_date, source_url
                   from silver.stg_event_signals where config_name = ? and source <> 'clay'""",
                [cfg.name],
            ).fetchall()
        ]
        known_urls = {
            u
            for (u,) in con.execute(
                "select distinct url from bronze.raw_job_postings where config_name = ? and url is not null",
                [cfg.name],
            ).fetchall()
        }

        postings, imported_hiring, imported_postings, events, overrides = [], [], [], [], []
        for row in read_rows(path):
            st.rows += 1
            key = (row.get("id") or "").strip()
            firm = firms.get(key)
            if firm is None:
                st.dropped.append(
                    (row.get("company", ""), "row", key, "company id not in this config")
                )
                continue
            st.firms_matched += 1
            firm.clay_name = row.get("company", "")
            dom, emp = have.get(key, (None, None))

            # domain / employees only where we have none; the board URL always
            site = (row.get("Website Final") or "").strip().lower().removeprefix("www.")
            if site and not dom and "." in site:
                overrides.append((cfg.name, key, "domain", site, "clay", "Clay: Website Final"))
                st.domains_saved += 1
            count = re.sub(r"[^\d]", "", row.get("Employee Count") or "")
            if count and emp is None:
                overrides.append(
                    (cfg.name, key, "employees", count, "clay", "Clay: Employee Count")
                )
            brand = (row.get("Enrich company") or "").strip()
            if brand and not brand.startswith(("❌", "No ")) and len(brand) < 60:
                overrides.append(
                    (cfg.name, key, "brand_name", brand, "clay", "Clay: Enrich company")
                )
            page = row.get("Use AI Source Page") or ""
            src_host = re.sub(r"^https?://", "", page).split("/")[0]
            src_host = ".".join(src_host.split(".")[-2:])  # careers.maac.com -> maac.com
            own = ".".join((dom or site or "").lower().split(".")[-2:])
            if (src_host and "." in src_host and src_host.lower() != own
                    and not any(v in src_host for v in _ATS_HOSTS)):  # fmt: skip
                overrides.append((cfg.name, key, "alt_domain", src_host.lower(), "clay",
                                  row.get("Use AI Source Page")))  # fmt: skip
            jobs = _json_list(row.get("Formula", ""))
            board_urls = [row.get("Use AI Source Page") or ""] + [j.get("url") or "" for j in jobs]
            for platform, ident in detect_ats(" ".join(board_urls)):
                if platform in SAVE_BOARDS:
                    overrides.append((cfg.name, key, "ats_board", f"{platform}|{ident}", "clay",
                                      row.get("Use AI Source Page")))  # fmt: skip
                    st.boards_saved.append(f"{firm.name}: {platform}")
                    break

            # jobs
            discard = bad_date_anchor(jobs, run_date)
            if discard:
                st.dropped.append((firm.name, "job dates", f"{len(jobs)} jobs",
                                   f"every date older than {BAD_ANCHOR_DAYS} days: dates discarded"))  # fmt: skip
            kept_here = 0
            for j in jobs:
                title, url = (j.get("title") or "").strip(), (j.get("url") or "").strip()
                if not title or not url:
                    st.dropped.append((firm.name, "job", title or "?", "no title or URL"))
                    continue
                cat, why = classify_job(title)
                if cat is None:
                    st.dropped.append((firm.name, "job", title, why))
                    continue
                posted, conf, why = job_date(j.get("postedDate"), run_date, discard)
                if why:
                    st.dropped.append((firm.name, "job", title, why))
                    continue
                kept_here += 1
                imported_postings.append(
                    (import_id, "clay", cfg.name, key, title, url, posted, "via Clay")
                )
                if url in known_urls:
                    continue
                via = "via Clay" + ("; date unknown, low confidence" if conf == "low" else "")
                st.jobs_low_confidence += conf == "low"
                postings.append(
                    (import_id, cfg.name, key, title, url, row.get("Use AI Source Page") or url,
                     "clay", "5_clay", posted, j.get("location"), cat, via, now)
                )  # fmt: skip
                st.jobs_kept += 1
            if jobs:
                imported_hiring.append((import_id, "clay", cfg.name, key, firm.name, True,
                                        len(jobs), path.name))  # fmt: skip

            # news
            kept: list[ClayEvent] = []
            for e in _json_list(row.get("Real Estate Events", "")):
                v = judge_event(e, firm, run_date, titles)
                item = f"{e.get('date')} {e.get('type')}: {(e.get('summary') or '')[:90]}"
                if not v.keep:
                    st.dropped.append((firm.name, "news", item, v.reason))
                    continue
                if v.weight < 1:
                    st.events_half_weight += 1
                    kind = (
                        "news (added back)"
                        if v.label == "capital_redeploy"
                        else "news (kept, half weight)"
                    )
                    st.dropped.append((firm.name, kind, item, v.reason))
                headline = (
                    f"New {v.leader_title}" if v.label == "new_leader" else (e.get("summary") or "")
                )
                kept.append(
                    ClayEvent(
                        key,
                        v.label,
                        headline,
                        e.get("summary") or "",
                        e["sourceUrl"],
                        _iso(e["date"]),
                        v.weight,
                        event_geography(e),
                        e.get("city"),
                        v.leader_title,
                    )  # fmt: skip
                )
            merged = collapse(kept, firm)
            st.events_merged_away += len(kept) - len(merged)
            for ev in merged:
                dup = is_duplicate(ev, existing)
                if dup:
                    st.dropped.append((firm.name, "news", f"{ev.date} {ev.headline[:90]}", dup))
                    eff = effective_date(ev.summary, ev.date) if ev.label == "new_leader" else None
                    if eff and ev.weight < 1:
                        # SEC leader summaries are dropped (they name people), so the effective
                        # date Clay found is carried onto that signal: dbt halves its weight.
                        overrides.append((cfg.name, key, "leader_effective",
                                          f"{ev.leader_title}|{eff}", "clay", ev.url))  # fmt: skip
                        st.dropped.append((firm.name, "news (date carried to SEC signal)",
                                           ev.headline, f"takes effect {eff}"))  # fmt: skip
                    continue
                kind = "clay_deal_activity" if ev.n_merged > 1 else "clay_news"
                k = "deal_activity" if ev.n_merged > 1 else ev.label
                st.events_kept[k] = st.events_kept.get(k, 0) + 1
                events.append(
                    (import_id, cfg.name, key, "clay", kind, ev.headline, ev.url, ev.date, ev.label,
                     ev.leader_title, ev.label == "new_leader", True, "clay+rules", ev.summary,
                     json.dumps({"merged": ev.n_merged}), ev.weight, ev.geography, ev.location)
                )  # fmt: skip
            note = (row.get("jobs") or "").strip()
            if note and not jobs:
                st.dropped.append((firm.name, "job notes", "Claygent notes", note[:160]))

        db.insert(con, "bronze.raw_overrides",
                  ("config_name", "company_key", "field", "value", "via", "evidence"), overrides)  # fmt: skip
        db.insert(con, "bronze.raw_job_postings",
                  ("run_id", "config_name", "company_key", "title", "url", "source_url", "source",
                   "layer", "posted_at", "location", "matched_keywords", "via_label", "seen_at"),
                  postings)  # fmt: skip
        db.insert(con, "bronze.raw_imported_hiring",
                  ("import_id", "source", "config_name", "company_key", "company_name", "checked",
                   "n_jobs", "file"), imported_hiring)  # fmt: skip
        db.insert(con, "bronze.raw_imported_postings",
                  ("import_id", "source", "config_name", "company_key", "title", "url", "posted_at",
                   "via_label"), imported_postings)  # fmt: skip
        db.insert(con, "bronze.raw_events", db.EVENT_COLUMNS + ("weight_factor", "geography", "location"),
                  events)  # fmt: skip
    finally:
        con.close()

    st.log_path = EXPORTS_DIR / f"clay_import_log_{cfg.name}.csv"
    st.log_path.parent.mkdir(parents=True, exist_ok=True)
    with st.log_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["firm", "kind", "item", "reason"])
        w.writerows(st.dropped)
    return st
