"""An Instantly-ready lead CSV (dry run). tripwire never stores email addresses, so the email
column is left empty: fill it in Instantly from your own verified source. Nothing is uploaded or
sent from here. The file names people, so it lives only in the gitignored data/exports/.
"""

from __future__ import annotations

import csv
from pathlib import Path

from tripwire.settings import EXPORTS_DIR

COLUMNS = [
    "email", "first_name", "last_name", "company_name", "website", "title", "linkedin_url",
    "personalization", "follow_up_day5", "send_window", "tripwire_score", "why_now", "source_link",
]  # fmt: skip


def write(config_name: str, export_csv: Path, out_dir: Path = EXPORTS_DIR) -> tuple[Path, int]:
    """From the private accounts export: one row per verified buyer that has a draft."""
    rows = []
    with export_csv.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if (
                r.get("verified_employer") != "Y"
                or not r.get("opener_best")
                or r.get("section") != "top"
            ):
                continue
            first, _, last = (r.get("buyer_name") or "").partition(" ")
            rows.append({
                "email": "",  # never stored by tripwire
                "first_name": first, "last_name": last, "company_name": r["company"],
                "website": "", "title": r.get("buyer_title", ""), "linkedin_url": "",
                "personalization": r["opener_best"], "follow_up_day5": r.get("follow_up_day5", ""),
                "send_window": r.get("send_window", ""), "tripwire_score": r.get("score", ""),
                "why_now": r.get("hook", ""), "source_link": r.get("hook_source_link", ""),
            })  # fmt: skip
    out = out_dir / f"instantly_{config_name}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return out, len(rows)
