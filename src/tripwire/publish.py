"""`tripwire publish`: the scored output -> Supabase, for the site.

  tripwire publish --config <name>             public tables (companies and signals only)
  tripwire publish --config <name> --private   the room: buyer titles, drafts, review queue
  --dry-run                                    write the payload to data/exports/publish_preview/

Public tables never carry a person's name, a buyer title, a draft, a label or the config's name:
`check_public` scans the whole payload and refuses to publish if any of those appear. The config
name is the one secret the public data could leak, so firm ids are built from the company alone.

Writes go over Supabase's REST API with the service role key (from .env or CI secrets, never the
browser). A table is refreshed by upserting this publish's rows, then deleting rows from earlier
publishes (`publish_id`), so the site never sees an empty table mid-publish.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx

from tripwire import db, room_check
from tripwire.config import Config
from tripwire.money import first_amount
from tripwire.settings import DB_PATH, DBT_DIR, EXPORTS_DIR, get_settings

PREVIEW_DIR = EXPORTS_DIR / "publish_preview"
BATCH = 500

# -- privacy ---------------------------------------------------------------------------------------

FORBIDDEN_KEYS = re.compile(
    r"person|first_name|last_name|full_name|email|phone|linkedin|buyer|opener|follow_up|label|verdict|"
    r"reason_text|config_name|apollo",
    re.I,
)


class PublishPrivacyError(RuntimeError):
    pass


def check_public(
    tables: dict[str, list[dict]], secrets: list[str], allow: frozenset[str] = frozenset()
) -> None:
    """Refuse a public payload with a people / draft / label column, a secret string anywhere
    (the private config's name, draft openers), or a LinkedIn link."""
    blob_parts = []
    for table, rows in tables.items():
        for row in rows[:1]:
            bad = [k for k in row if FORBIDDEN_KEYS.search(k) and k not in allow]
            if bad:
                raise PublishPrivacyError(f"public table {table} has private columns: {bad}")
        blob_parts.append(json.dumps(rows, default=str).lower())
    blob = "\n".join(blob_parts)
    if "linkedin.com" in blob:
        raise PublishPrivacyError(
            "a linkedin.com link is in the public payload (the site never links there)"
        )
    for s in secrets:
        if s and len(s) >= 4 and s.lower() in blob:
            raise PublishPrivacyError(
                "a private string (config name or a draft) is in the public payload"
            )


# -- derived fields ---------------------------------------------------------------------------------

PROPERTY_WORDS = {
    "multifamily": r"multifamily|apartments?|residential|single[- ]family|build[- ]to[- ]rent|\bbtr\b|rental homes|housing",
    "industrial": r"industrial|logistics|warehouses?|distribution cent",
    "office": r"\boffice\b",
    "retail": r"retail|shopping|grocery|\bmalls?\b|outlet",
    "net_lease": r"net lease",
    "self_storage": r"self[- ]storage|\bstorage\b",
    "healthcare": r"healthcare|health care|medical|senior (?:living|housing)|life science",
    "hospitality": r"hotels?|hospitality|resorts?|lodging",
    "data_centers": r"data cent",
    "student_housing": r"student housing|student",
    "manufactured_housing": r"manufactured housing|manufactured home|\brv\b|outdoor resorts",
    "land": r"\bland\b|farmland|timberland",
}
_PROPERTY_RX = {k: re.compile(v, re.I) for k, v in PROPERTY_WORDS.items()}
_FOCUS_TO_TYPE = {"data_centers": "data_centers", "timber": "land"}


def property_types(texts: list[str], business_focus: str | None = None) -> list[str]:
    """Approximate property types from the firm's name, its signals and its fund names."""
    blob = " ".join(t for t in texts if t)
    out = [k for k, rx in _PROPERTY_RX.items() if rx.search(blob)]
    if business_focus in _FOCUS_TO_TYPE and _FOCUS_TO_TYPE[business_focus] not in out:
        out.append(_FOCUS_TO_TYPE[business_focus])
    return out


def firm_id(name: str, company_key: str) -> str:
    """'udr-3f9a1c': a readable slug plus a short hash of the company (never the config)."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "firm"
    return f"{slug}-{hashlib.sha256(company_key.encode()).hexdigest()[:6]}"


# -- building the payload ---------------------------------------------------------------------------


@dataclass
class Payload:
    publish_id: str
    tables: dict[str, list[dict]] = field(default_factory=dict)

    @property
    def published_at(self) -> str:
        """The publish time, set on every row: an upsert never re-applies the column's default,
        so without this the site's "Published" date would stay at the first publish forever."""
        return datetime.strptime(self.publish_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).isoformat()

    def counts(self) -> dict[str, int]:
        return {t: len(r) for t, r in self.tables.items()}


def _names(con, cfg: Config) -> dict[str, str]:
    """company key -> the name people use (discovery's real estate arm, Clay's brand, else the
    SEC name cleaned up)."""
    from tripwire.prospects import brand_name, display_name

    over = db.overrides(con, cfg.name)
    rows = con.execute(
        """select coalesce('cik:' || cik, 'domain:' || lower(domain), 'name:' || lower(trim(name))), name, domain
           from silver.stg_companies where config_name = ?""",
        [cfg.name],
    ).fetchall()
    out = {}
    for key, name, domain in rows:
        brand = over.get((key, "brand_name"))
        if brand and brand[1] == "discovery":
            out[key] = brand[0]
            continue
        b = brand_name(name, None, brand[0] if brand else "", domains=(domain or "",))
        out[key] = b or display_name(name)
    return out


def public_link(url: str | None, careers: str | None) -> str | None:
    """The link the site shows for a signal. Never LinkedIn: an imported job found there links the
    firm's own careers page instead, and is left off the site when we don't know that page."""
    if url and "linkedin.com" in url.lower():
        return careers
    return url


def _job_boards(con, cfg: Config) -> dict[str, str]:
    """company_id -> the firm's own job board or careers page, from its latest hiring check."""
    return dict(con.execute(
        """select md5(config_name || '|' || company_key), arg_max(coalesce(board_url, careers_url), checked_at)
           from bronze.raw_hiring_checks
           where config_name = ? and coalesce(board_url, careers_url) is not null
             and coalesce(board_url, careers_url) not ilike '%linkedin.com%'
           group by all""", [cfg.name]).fetchall())  # fmt: skip


def build_public(cfg: Config) -> Payload:
    p = Payload(datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    con = db.connect(DB_PATH, read_only=True)
    try:
        names = _names(con, cfg)
        firms = con.execute(
            """select coalesce('cik:' || c.cik, 'domain:' || lower(c.domain), 'name:' || lower(trim(c.name))) as key,
                      s.company_id, c.domain, c.hq_state, c.company_type, s.score, s.display_score, s.tier, s.rank,
                      e.why_now, s.patterns, e.score_breakdown, s.hiring_points, s.event_points, s.leader_points,
                      s.fit_points, c.hiring_volume, c.is_discovered, c.discovered_on, c.business_focus
               from gold.account_scores s
               join silver.stg_companies c using (config_name, company_id)
               left join gold.account_explanations e using (config_name, company_id)
               where s.config_name = ?
               order by s.rank""",
            [cfg.name],
        ).fetchall()
        sigs = con.execute(
            """select company_id, signal_id, signal_type, coalesce(role_weight, subtype), headline, detail,
                      effective_date, source_url, source, points, geography, location, scored,
                      case when signal_type = 'hiring' then subtype end
               from gold.account_signal_points where config_name = ?""",
            [cfg.name],
        ).fetchall()
        boards = _job_boards(con, cfg)
        vehicles = dict(con.execute(
            "select lower(trim(name)), vehicles from silver.stg_discovered where config_name = ? and status = 'accepted'",
            [cfg.name]).fetchall())  # fmt: skip
        id_of: dict[str, str] = {}
        by_firm: dict[str, list] = {}
        for s in sigs:
            by_firm.setdefault(s[0], []).append(s)
        firm_rows = []
        for (key, cid, domain, state, ctype, score, disp, tier, rank, why, patterns, breakdown, hp, ep, lp, fp,
             volume, disc, disc_on, focus) in firms:  # fmt: skip
            name = names.get(key) or key
            fid = firm_id(name, key)
            id_of[cid] = fid
            texts = [
                name,
                *(x[4] for x in by_firm.get(cid, [])),
                *(vehicles.get(name.lower().strip()) or []),
            ]
            firm_rows.append({
                "id": fid, "name": name, "domain": domain, "hq_state": state, "company_type": ctype,
                "property_types": property_types(texts, focus), "score": round(score, 2),
                "display_score": int(disp), "tier": tier, "rank": int(rank), "why_now": why or "",
                "patterns": patterns or "", "score_breakdown": breakdown or "", "hiring_points": hp,
                "event_points": ep, "leader_points": lp, "fit_points": fp, "hiring_volume": volume,
                "is_discovered": bool(disc), "discovered_on": disc_on, "is_lender": focus == "commercial_mortgage",
                "publish_id": p.publish_id, "published_at": p.published_at,
            })  # fmt: skip
        p.tables["firms"] = firm_rows
        # Hiring subtype is the role's weight class (core / support / intern) and role_category its
        # team (investments, data_ai, ...). A non-US signal is shown with geography "non-US" and no
        # points: it never scores.
        p.tables["signals"] = [{
            "id": sid, "firm_id": id_of[cid], "signal_type": t, "subtype": sub, "role_category": cat,
            "headline": head, "amount_usd": first_amount(head, detail) or None, "signal_date": d,
            "source_url": link, "source": src, "points": round(pts, 2) if scored else None,
            "geography": geo if scored else "non-US", "location": loc, "publish_id": p.publish_id,
        } for cid, sid, t, sub, head, detail, d, url, src, pts, geo, loc, scored, cat in sigs
          if cid in id_of and (link := public_link(url, boards.get(cid)))]  # fmt: skip

        by_name = {r["name"].lower(): r["id"] for r in firm_rows}
        p.tables["daily_changes"] = [{
            "day": day, "firm_id": by_name.get((name or "").lower()), "firm_name": name, "change_type": kind,
            "detail": detail,
        } for day, name, kind, detail in con.execute(
            """select snapshot_date, name, change_type, detail from bronze.raw_daily_changes
               where config_name = ? and snapshot_date >= current_date - 30""", [cfg.name]).fetchall()]  # fmt: skip

        p.tables["discovery_funnel"] = [{
            "run_id": r[0], "run_on": r[1], "candidates": r[2], "by_source": json.loads(r[3] or "{}"),
            "known": r[4], "excluded": r[5], "after_dedupe": r[6], "accepted": r[7], "review": r[8],
            "rejected": r[9], "deferred": r[10], "rejected_by_reason": _rejected_by_reason(con, cfg),
        } for r in con.execute(
            """select run_id, run_on, candidates, by_source, known, excluded, after_dedupe, accepted, review,
                      rejected, deferred from bronze.raw_discovery_runs where config_name = ?
               order by recorded_at desc limit 1""", [cfg.name]).fetchall()]  # fmt: skip

        p.tables["backtest"] = _backtest(con, cfg)
        p.tables["runs"] = [{
            "run_id": r[0], "mode": r[1], "started_at": r[2], "finished_at": r[3], "status": r[4],
            "runtime_s": r[5], "claude_usd": r[6], "http_calls": r[7], "n_companies": r[8],
        } for r in con.execute(
            """select run_id, mode, started_at, finished_at, status, runtime_s, claude_usd, http_calls, n_companies
               from bronze.raw_runs where config_name = ? order by started_at desc limit 60""", [cfg.name]).fetchall()]  # fmt: skip
        p.tables["source_health"] = _source_health(con, cfg)
    finally:
        con.close()
    p.tables["weights"] = _weights()
    p.tables["eval_summary"] = _eval_summary(cfg)
    p.tables["site_stats"] = _site_stats(p) + _coverage_stats(cfg)
    return p


def _coverage_stats(cfg: Config) -> list[dict]:
    """Hiring coverage: of the top 80 firms by fit, the share whose job list we could read."""
    from tripwire.coverage import load_rows, summarize, top_by_fit

    rows = load_rows(cfg)
    out = []
    for n, key in ((80, "hiring_coverage_top80"), (len(rows), "hiring_coverage_all")):
        sm = summarize(top_by_fit(rows, cfg, n))
        out.append({"key": key, "value": round(sm["pct"], 1),
                    "caption": f"hiring coverage, {'top 80 by fit' if n == 80 else 'all firms'} (% whose job list was read)"})  # fmt: skip
    return out


def _rejected_by_reason(con, cfg: Config) -> dict[str, int]:
    rows = con.execute(
        """select split_part(reason, ':', 1), count(*) from silver.stg_discovered
           where config_name = ? and status = 'rejected' group by 1""",
        [cfg.name],
    ).fetchall()
    return {k: n for k, n in rows}


def _backtest(con, cfg: Config) -> list[dict]:
    from tripwire.backtest import wilson

    out = []
    for h, as_of, eligible, top_n, hits, n, base in con.execute(
        """select horizon_days, as_of, eligible, top_n, model_hits, model_n, base_rate
           from bronze.raw_backtest_results where config_name = ? order by horizon_days""",
        [cfg.name],
    ).fetchall():
        rate = hits / n if n else 0.0
        lo, hi = wilson(hits, n)
        out.append({
            "horizon_days": h, "as_of": as_of, "top_n": top_n, "model_rate": rate, "model_ci_lo": lo,
            "model_ci_hi": hi, "base_rate": base, "lift": rate / base if base else None,
            "lift_ci_lo": lo / base if base else None, "lift_ci_hi": hi / base if base else None,
            "eligible": eligible,
        })  # fmt: skip
    return out


def _source_health(con, cfg: Config) -> list[dict]:
    out = []
    runs = [r for (r,) in con.execute(
        "select run_id from bronze.raw_runs where config_name = ? and mode = 'full' order by started_at desc limit 2",
        [cfg.name]).fetchall()]  # fmt: skip
    if runs:
        for source, read, total, last in con.execute(
            """select coalesce(source, layer, 'unknown'), count(*) filter (where hiring_status = 'checked'),
                      count(*), max(checked_at)
               from bronze.raw_hiring_checks where run_id = ? and source is not null and source <> '10-K'
               group by 1""",
            [runs[0]],
        ).fetchall():
            out.append({"source": f"jobs:{source}", "kind": "jobs", "read": read, "total": total,
                        "rate": read / total if total else None, "last_refreshed": last})  # fmt: skip
    # 10-K checks are not job boards: a firm run by an outside manager has no staff (and no board) of
    # its own, and a firm that mostly lends is scored at half. Both are read from its annual report.
    ext_firms, ext_last = con.execute(
        """select count(distinct company_key), max(checked_at) from bronze.raw_hiring_checks
           where config_name = ? and source = '10-K' and hiring_status = 'externally_managed'""",
        [cfg.name],
    ).fetchone()
    lenders, lender_last = con.execute(
        """select count(*) filter (where business_focus = 'commercial_mortgage'), max(loaded_at)
           from silver.stg_companies where config_name = ?""",
        [cfg.name],
    ).fetchone()
    out.append({"source": "tenk:externally_managed", "kind": "tenk", "read": ext_firms or 0,
                "total": ext_firms or 0, "rate": None, "last_refreshed": ext_last})  # fmt: skip
    out.append({"source": "tenk:lender", "kind": "tenk", "read": lenders or 0, "total": lenders or 0,
                "rate": None, "last_refreshed": lender_last})  # fmt: skip
    for source, n, last in con.execute(
        """select source, count(*), max(seen_at) from bronze.raw_events
           where config_name = ? and run_id not like 'lookup-%' group by 1""",
        [cfg.name],
    ).fetchall():
        out.append({"source": f"events:{source}", "kind": "events", "read": n, "total": n, "rate": None,
                    "last_refreshed": last})  # fmt: skip
    for source, firms, last in con.execute(
        """select source, count(distinct company_key), max(imported_at) from bronze.raw_imported_hiring
           where config_name = ? group by 1""",
        [cfg.name],
    ).fetchall():
        out.append({"source": f"import:{source}", "kind": "import", "read": firms, "total": firms, "rate": None,
                    "last_refreshed": last})  # fmt: skip
    return out


def _weights() -> list[dict]:
    path = DBT_DIR / "seeds" / "signal_weights.csv"
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [{
            "signal_type": r["signal_type"], "weight": float(r["weight"]),
            "half_life_days": float(r["half_life_days"]) if r.get("half_life_days") else None,
            "lookback_days": int(float(r["lookback_days"])) if r.get("lookback_days") else None,
            "note": r.get("note") or r.get("description") or None,
        } for r in csv.DictReader(f)]  # fmt: skip


EVAL_CAVEATS = (
    "From a private labeling round on this universe: 30 of the 40 labels came from the model's own "
    "top 20 and 10 at random from ranks 40-150; one held-out label (a lender) helped shape the lender "
    "rule; lenders now score at half, which moved one accepted lender out of the top 25."
)


def _eval_summary(cfg: Config) -> list[dict]:
    from tripwire import eval as ev
    from tripwire.backtest import wilson

    labels = ev.load_labels(cfg)
    if not labels:
        return []
    order = ev.pair_order(ev.rankings(cfg), labels)
    by = {(r.ranking, r.subset): r for r in order}
    out = []
    for subset in ("all", "holdout"):
        m, b = by.get(("model", subset)), by.get(("hiring-only", subset))
        if not m or not b or not m.pairs:
            continue
        mlo, mhi = wilson(m.right, m.pairs)
        blo, bhi = wilson(b.right, b.pairs)
        out.append({
            "metric": f"pairwise_{subset}", "model": m.rate, "model_ci_lo": mlo, "model_ci_hi": mhi,
            "baseline": b.rate, "baseline_ci_lo": blo, "baseline_ci_hi": bhi,
            "n": sum(1 for v in labels.values() if subset == "all" or v["split"] == "holdout"),
            "caveats": EVAL_CAVEATS,
        })  # fmt: skip
    return out


def _site_stats(p: Payload) -> list[dict]:
    from datetime import date, timedelta

    week = date.today() - timedelta(days=7)
    sigs7 = sum(1 for s in p.tables["signals"] if s["signal_date"] and s["signal_date"] >= week)
    disc7 = sum(1 for f in p.tables["firms"] if f["discovered_on"] and f["discovered_on"] >= week)
    lift = next((b for b in p.tables["backtest"] if b["horizon_days"] == 90), None)
    stats = [
        ("firms_tracked", len(p.tables["firms"]), "firms tracked"),
        ("signals_7d", sigs7, "signals in the last 7 days"),
        ("discovered_7d", disc7, "new firms discovered this week"),
        (
            "discovered_total",
            sum(f["is_discovered"] for f in p.tables["firms"]),
            "firms found by discovery",
        ),
    ]
    if lift and lift["lift"]:
        stats += [("backtest_lift", lift["lift"], "backtest lift, top 25 vs random 25 (90 days)"),
                  ("backtest_lift_lo", lift["lift_ci_lo"], "lift, 95% interval low"),
                  ("backtest_lift_hi", lift["lift_ci_hi"], "lift, 95% interval high")]  # fmt: skip
    return [{"key": k, "value": float(v), "caption": caption} for k, v, caption in stats]


def room_card(a, draft: dict) -> room_check.Card:
    """One room card's drafts with the facts they may use (signals, research, 10-K)."""
    from tripwire.hooks import HIRING, LEADER

    texts = [a.rebrand(draft.get("opener_best", "")), a.rebrand(draft.get("follow_up", ""))]
    from tripwire.prospects import _day

    source = [
        f"{s.text} {s.detail or ''} {s.location or ''} {_day(s.date)} {' '.join(s.facts)}"
        for s in a.signals
    ]
    source += [f["fact"] for f in a.firm_facts]
    return room_check.Card(
        a.display, [t for t in texts if t],
        roles=[s.text for s in a.signals if s.type == HIRING],
        leaders=[s.text for s in a.signals if s.type == LEADER],
        source="\n".join(source),
    )  # fmt: skip


def build_private(cfg: Config) -> Payload:
    """The room: top 25 with buyer titles (never names), drafts and send windows; review queue."""
    from tripwire import prospects as pr
    from tripwire.geo import send_window

    p = Payload(datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    top, _ = pr.prepare(cfg)
    ck = EXPORTS_DIR / "checkpoints" / cfg.name
    buyers, drafts = {}, {}
    if (ck / "buyers.csv").exists():
        for r in csv.DictReader((ck / "buyers.csv").open(newline="", encoding="utf-8-sig")):
            if r.get("verified") == "True":
                buyers.setdefault(r["company_id"], r["title"])  # the title only
    if (ck / "copy.csv").exists():
        for r in csv.DictReader((ck / "copy.csv").open(newline="", encoding="utf-8-sig")):
            drafts.setdefault(r["company_id"], r)
            if r.get("placeholder") == "True" and r.get(
                "role"
            ):  # no person found: the rule's title
                buyers.setdefault(r["company_id"], f"{r['role']} (suggested title)")
    con = db.connect(DB_PATH, read_only=True)
    try:
        names = _names(con, cfg)
        keys = dict(con.execute(
            """select company_id, coalesce('cik:' || cik, 'domain:' || lower(domain), 'name:' || lower(trim(name)))
               from silver.stg_companies where config_name = ?""", [cfg.name]).fetchall())  # fmt: skip
        review = con.execute(
            """select candidate_key, name, firm_type, confidence, reason, evidence_urls[1], max_offering, first_seen
               from silver.stg_discovered where config_name = ? and status = 'review'
               order by confidence desc nulls last, max_offering desc nulls last""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    problems = room_check.room_problems([room_card(a, drafts.get(a.company_id, {})) for a in top])
    if problems:
        raise RuntimeError("Room check failed, nothing published:\n  " + "\n  ".join(problems))
    p.tables["room_accounts"] = [{
        "firm_id": firm_id(names.get(keys[a.company_id], a.display), keys[a.company_id]), "rank": i,
        "buyer_title": buyers.get(a.company_id), "opener": a.rebrand(drafts.get(a.company_id, {}).get("opener_best", "")),
        "follow_up": a.rebrand(drafts.get(a.company_id, {}).get("follow_up", "")), "send_window": send_window(a.hq_state),
    } for i, a in enumerate(top, 1)]  # fmt: skip
    p.tables["review_queue"] = [{
        "candidate_key": k, "name": n, "firm_type": t, "confidence": c, "reason": r, "evidence_url": u,
        "max_offering": o, "first_seen": f,
    } for k, n, t, c, r, u, o, f in review]  # fmt: skip
    return p


# -- writing ---------------------------------------------------------------------------------------

# table -> (primary key, refresh): "replace" drops rows from earlier publishes; "upsert" keeps them
PUBLIC_TABLES = {
    "firms": ("id", "replace"),
    "signals": ("id", "replace"),
    "daily_changes": (None, "window"),
    "discovery_funnel": ("run_id", "upsert"),
    "backtest": ("horizon_days", "upsert"),
    "eval_summary": ("metric", "upsert"),
    "runs": ("run_id", "upsert"),
    "source_health": ("source", "sync"),
    "weights": ("signal_type", "sync"),
    "site_stats": ("key", "sync"),
}
PRIVATE_TABLES = {
    "room_accounts": ("firm_id", "truncate"),
    "review_queue": ("candidate_key", "truncate"),
}


def auth_headers(key: str) -> dict[str, str]:
    """Supabase's new keys (sb_secret_..., sb_publishable_...) are not JWTs and go in the `apikey`
    header only; Supabase's docs say not to send them as `Authorization: Bearer`. A legacy
    service_role JWT also needs the Bearer header."""
    if key.startswith("sb_"):
        return {"apikey": key}
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def project_url(url: str) -> str:
    """'https://abc.supabase.co/rest/v1/' or 'https://abc.supabase.co' -> 'https://abc.supabase.co'
    (Supabase shows both; the code adds the /rest/v1 or /storage/v1 path itself)."""
    from urllib.parse import urlparse

    u = urlparse(url.strip())
    if u.scheme != "https" or not u.netloc:
        raise RuntimeError(
            "SUPABASE_URL must be the project's https:// URL (keys never go over plain HTTP)"
        )
    return f"https://{u.netloc}"


class Supabase:
    def __init__(self, url: str, key: str) -> None:
        self.base = project_url(url) + "/rest/v1"
        self._headers = {**auth_headers(key), "Content-Type": "application/json"}
        self._client = httpx.Client(timeout=60)

    def _h(self, schema: str, prefer: str = "") -> dict:
        h = dict(self._headers)
        h["Content-Profile"] = h["Accept-Profile"] = schema
        if prefer:
            h["Prefer"] = prefer
        return h

    def upsert(
        self, table: str, rows: list[dict], schema: str = "public", on_conflict: str | None = None
    ) -> None:
        for i in range(0, len(rows), BATCH):
            r = self._client.post(
                f"{self.base}/{table}", params={"on_conflict": on_conflict} if on_conflict else None,
                headers=self._h(schema, "resolution=merge-duplicates,return=minimal"),
                content=json.dumps(rows[i : i + BATCH], default=str),
            )  # fmt: skip
            if r.status_code >= 300:
                raise RuntimeError(
                    f"Supabase upsert {schema}.{table} failed: HTTP {r.status_code} {r.text[:200]}"
                )

    def delete(self, table: str, filters: dict[str, str], schema: str = "public") -> None:
        r = self._client.delete(
            f"{self.base}/{table}", params=filters, headers=self._h(schema, "return=minimal")
        )
        if r.status_code >= 300:
            raise RuntimeError(
                f"Supabase delete {schema}.{table} failed: HTTP {r.status_code} {r.text[:200]}"
            )


def client() -> Supabase:
    s = get_settings()
    if not s.supabase_url or not s.supabase_service_role_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set in .env (see .env.example)"
        )
    return Supabase(s.supabase_url, s.supabase_service_role_key.get_secret_value())


def sync_filter(keys: list) -> str:
    """PostgREST filter for "not one of these keys", each quoted (keys hold ':' and spaces)."""
    quoted = ",".join('"' + str(k).replace("\\", "\\\\").replace('"', '\\"') + '"' for k in keys)
    return f"not.in.({quoted})"


def push(p: Payload, private: bool = False) -> None:
    sb = client()
    tables = PRIVATE_TABLES if private else PUBLIC_TABLES
    schema = "private" if private else "public"
    for table, (pk, mode) in tables.items():
        rows = p.tables.get(table, [])
        if mode == "window":  # daily changes: the published window is replaced, older history stays
            days = sorted({str(r["day"]) for r in rows})
            if days:
                sb.delete(table, {"day": f"gte.{days[0]}"})
            sb.upsert(table, rows)
        elif mode == "truncate":
            sb.delete(table, {pk: "not.is.null"}, schema)
            sb.upsert(table, rows, schema)
        else:
            sb.upsert(table, rows, schema, on_conflict=pk)
            if mode == "replace":  # rows from earlier publishes go only after the new ones are in
                sb.delete(table, {"publish_id": f"neq.{p.publish_id}"})
            elif mode == "sync" and rows:  # a row this publish no longer has (a source dropped from
                # the report, say) is removed; an empty publish never wipes the table
                sb.delete(table, {pk: sync_filter([r[pk] for r in rows])}, schema)


def preview(p: Payload, private: bool = False) -> Path:
    out = PREVIEW_DIR / ("private" if private else "public")
    out.mkdir(parents=True, exist_ok=True)
    for table, rows in p.tables.items():
        (out / f"{table}.json").write_text(
            json.dumps(rows, default=str, indent=1), encoding="utf-8"
        )
    return out


def verify_access(url: str, publishable_key: str) -> dict[str, str]:
    """What the browser's publishable key (the anon role) can do. Expected: read public firms; get
    nothing from the private schema; write nothing anywhere."""
    base = project_url(url) + "/rest/v1"
    h = auth_headers(publishable_key)
    out = {}
    r = httpx.get(f"{base}/firms", params={"select": "id", "limit": "1"}, headers=h, timeout=30)
    out["read public.firms"] = (
        "ok" if r.status_code == 200 and r.json() else f"FAILED ({r.status_code})"
    )
    for table in PRIVATE_TABLES:
        r = httpx.get(f"{base}/{table}", params={"select": "*", "limit": "1"},
                      headers={**h, "Accept-Profile": "private"}, timeout=30)  # fmt: skip
        leaked = r.status_code == 200 and bool(r.json())
        out[f"read private.{table}"] = "LEAKED" if leaked else f"refused ({r.status_code})"
    # Questions people asked and the agent log are server-only (migration 0003).
    for table in ("answers", "agent_log"):
        r = httpx.get(
            f"{base}/{table}", params={"select": "*", "limit": "1"}, headers=h, timeout=30
        )
        leaked = r.status_code == 200 and bool(r.json())
        out[f"read public.{table}"] = "LEAKED" if leaked else f"refused ({r.status_code})"
    r = httpx.post(f"{base}/firms", headers={**h, "Content-Type": "application/json"},
                   content=json.dumps([{"id": "x", "name": "x", "score": 0, "display_score": 0, "tier": "C",
                                        "rank": 0}]), timeout=30)  # fmt: skip
    out["write public.firms"] = "ALLOWED" if r.status_code < 300 else f"refused ({r.status_code})"
    return out
