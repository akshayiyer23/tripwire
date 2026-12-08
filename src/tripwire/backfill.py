"""History backfill: SEC 8-K and Form D events for the last N days, for the backtest.

The daily run only looks back 90 days (acquisitions, Form D) or 180 days (officer changes, press
releases). A backtest "as of" 180 days ago needs the 180 days before that, so this collects up to
365 days for the firms that pass the fit gate (the backtest's universe), in batches so each run
stays under the Claude caps. Rows are tagged run_id "backfill-..." and silver adds them to the
latest daily run instead of replacing it. Labels are cached, so a rerun costs nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

from tripwire import db
from tripwire.config import Config
from tripwire.events import leader_matches
from tripwire.http import HttpClient
from tripwire.llm.client import LLM
from tripwire.models import Company
from tripwire.settings import DB_PATH
from tripwire.sources import edgar_events, form_d
from tripwire.spend import SpendCapExceeded


@dataclass
class Stats:
    firms: int = 0
    events: int = 0
    signals: int = 0
    errors: int = 0
    stopped: str = ""


def fit_firms(cfg: Config) -> list[Company]:
    """Firms that pass the fit gate, from the latest scored run."""
    con = db.connect(DB_PATH)
    try:
        rows = con.execute(
            """select c.name, c.cik, c.domain, c.ticker
               from gold.account_scores s join silver.stg_companies c using (company_id)
               where s.config_name = ? and s.fit_gate order by c.name""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    return [Company(n, "edgar", cik=cik, domain=d, ticker=t) for n, cik, d, t in rows]


def run(cfg: Config, http: HttpClient, llm: LLM, days: int, batch: int, batches: int) -> Stats:
    from tripwire.pipeline import event_weight

    today = datetime.now(UTC).date()
    firms = fit_firms(cfg)
    mine = [c for i, c in enumerate(firms) if i % batches == batch - 1]
    run_id = f"backfill-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{batch}of{batches}"
    titles = cfg.signals.new_leader.titles
    windows = {"2.01": days, "5.02": days, "press": days}
    st = Stats()
    rows = []
    for c in mine:
        st.firms += 1
        events = []
        try:
            if c.cik:
                events += edgar_events.company_events(http, llm, c, today, windows, max_press=40)
            events += form_d.company_events(http, c, today, days)
        except SpendCapExceeded as exc:
            st.stopped = f"{c.name}: {exc}"
            break
        except Exception:
            st.errors += 1
            continue
        for e in events:
            label, weight = event_weight(e, today)
            match = leader_matches(e.leader_title, titles)
            rows.append(
                (run_id, cfg.name, c.key, e.source, e.item_kind, e.headline, e.source_url,
                 e.event_date, label, e.leader_title, match, e.about_company, e.classifier,
                 e.summary, e.detail, weight)
            )  # fmt: skip
            st.events += 1
            st.signals += label in (
                "acquisition",
                "fund_close",
                "fund_raise",
                "capital_redeploy",
            ) or (label == "new_leader" and match)
    con = db.connect(DB_PATH)
    try:
        db.insert(con, "bronze.raw_events", db.EVENT_COLUMNS + ("weight_factor",), rows)
    finally:
        con.close()
    return st


def since(days: int, today: date | None = None) -> date:
    from datetime import timedelta

    return (today or datetime.now(UTC).date()) - timedelta(days=days)
