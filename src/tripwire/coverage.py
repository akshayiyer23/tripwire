"""Hiring coverage: what share of firms could we check (found a readable jobs source)?

Externally managed REITs with no staff are excluded from the denominator: their hiring
happens at the manager, so "no careers page" would be the wrong answer for them.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from tripwire import db
from tripwire.config import Config
from tripwire.fit import fit_score, rank_by_fit
from tripwire.models import Company
from tripwire.settings import DB_PATH

LAYER_LABELS = {
    "1_job_board_api": "1 · Job board APIs (Greenhouse, Lever, BambooHR, JazzHR, ...)",
    "2_enterprise_ats": "2 · Enterprise ATS (Workday, UKG, iCIMS, ADP, Paylocity, Oracle)",
    "3_jsonld": "3 · schema.org JobPosting markup",
    "4_haiku": "4 · Claude Haiku read the careers page",
    "5_clay": "5 · Clay (imported)",
    "7_apollo": "7 · Apollo job postings (imported)",
}


@dataclass
class Row:
    company: Company
    status: str
    layer: str | None
    source: str | None
    reason: str | None
    detected: str | None
    careers_url: str | None
    n_postings: int
    n_matching: int
    note: str | None
    fit: float


def load_rows(cfg: Config) -> list[Row]:
    con = db.connect(DB_PATH)
    try:
        q = """
        with latest as (
            select *, row_number() over (partition by company_key order by checked_at desc) rn
            from bronze.raw_hiring_checks where config_name = ?
        )
        select c.name, c.source, c.company_type, c.domain, c.employees, c.cik, c.ticker,
               c.externally_managed, c.manager_name,
               h.hiring_status, h.layer, h.source, h.reason, h.detected, h.careers_url,
               h.n_postings, h.n_matching, h.note, c.hq_state, c.business_focus, c.fit_override
        from bronze.raw_companies c
        join latest h on h.rn = 1 and h.company_key = (
            case when c.cik is not null then 'cik:' || c.cik
                 when c.domain is not null then 'domain:' || lower(c.domain)
                 else 'name:' || lower(trim(c.name)) end)
        where c.config_name = ?
        """
        out = []
        for r in con.execute(q, [cfg.name, cfg.name]).fetchall():
            c = Company(
                name=r[0],
                source=r[1],
                company_type=r[2],
                domain=r[3],
                employees=r[4],
                cik=r[5],
                ticker=r[6],
                externally_managed=bool(r[7]),
                manager_name=r[8],
                hq_state=r[18],
                # so poor-fit firms (agency mREITs, towers, data centers ...) drop out of "top by fit"
                business_focus=r[19],
                fit_override=r[20],
            )
            out.append(
                Row(
                    c,
                    r[9],
                    r[10],
                    r[11],
                    r[12],
                    r[13],
                    r[14],
                    r[15] or 0,
                    r[16] or 0,
                    r[17],
                    fit_score(c, cfg),
                )
            )
        return out
    finally:
        con.close()


def summarize(rows: list[Row]) -> dict:
    eligible = [r for r in rows if r.status != "externally_managed"]
    checked = [r for r in eligible if r.status == "checked"]
    return {
        "total": len(rows),
        "externally_managed": len(rows) - len(eligible),
        "eligible": len(eligible),
        "checked": len(checked),
        "pct": 100 * len(checked) / len(eligible) if eligible else 0.0,
        "by_layer": Counter(r.layer for r in checked),
        "unchecked_by_reason": Counter(r.reason for r in eligible if r.status != "checked"),
        "hiring_now": sum(1 for r in checked if r.n_matching > 0),
    }


def top_by_fit(rows: list[Row], cfg: Config, n: int) -> list[Row]:
    by_company = {id(r.company): r for r in rows}
    ranked = rank_by_fit([r.company for r in rows if r.status != "externally_managed"], cfg)
    return [by_company[id(c)] for c in ranked[:n]]


def report_markdown(cfg: Config, rows: list[Row], top_n: int = 80) -> str:
    s, top = summarize(rows), summarize(top_by_fit(rows, cfg, top_n))
    lines = [f"# Hiring coverage · {cfg.name}", ""]
    lines += [
        "| | Firms | Checked | Coverage |",
        "|---|---|---|---|",
        f"| All firms (excl. {s['externally_managed']} externally managed) | {s['eligible']} | {s['checked']} | **{s['pct']:.0f}%** |",
        f"| Top {top_n} by fit | {top['eligible']} | {top['checked']} | **{top['pct']:.0f}%** |",
        "",
        "## By waterfall layer",
        "",
        "| Layer | Firms | Share of eligible |",
        "|---|---|---|",
    ]
    for layer, label in LAYER_LABELS.items():
        n = s["by_layer"].get(layer, 0)
        lines.append(f"| {label} | {n} | {100 * n / max(s['eligible'], 1):.0f}% |")
    lines += [
        "",
        f"Firms with at least one matching open role right now: **{s['hiring_now']}**",
        "",
        "## Unchecked by reason",
        "",
        "| Reason | Firms |",
        "|---|---|",
    ]
    for reason, n in s["unchecked_by_reason"].most_common():
        lines.append(f"| {reason} | {n} |")
    lines += [
        "",
        "## Unchecked firms",
        "",
        "| Firm | Fit | Domain | Reason | Platforms seen |",
        "|---|---|---|---|---|",
    ]
    unchecked = sorted(
        (r for r in rows if r.status == "unchecked"), key=lambda r: (-r.fit, r.company.name)
    )
    for r in unchecked:
        lines.append(
            f"| {r.company.name} | {r.fit:.1f} | {r.company.domain or '-'} | {r.reason} | {r.detected or '-'} |"
        )
    ext = sorted(
        (r for r in rows if r.status == "externally_managed"), key=lambda r: r.company.name
    )
    lines += [
        "",
        f"## Externally managed ({len(ext)}, not counted)",
        "",
        "| REIT | Manager |",
        "|---|---|",
    ]
    for r in ext:
        lines.append(
            f"| {r.company.name} | {r.company.manager_name or 'named in 10-K, not parsed'} |"
        )
    return "\n".join(lines) + "\n"
