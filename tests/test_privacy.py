"""Private configs (gitignored config/*.yaml) must never leak into public, git-tracked files.

For every private config on this machine, the config's name and every excluded customer's
name must not appear in any tracked file. On CI there are no private configs, so this skips.
"""

import subprocess
from pathlib import Path

import pytest

from tripwire.config import load_config, normalize_name

ROOT = Path(__file__).resolve().parents[1]
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".duckdb", ".woff", ".woff2"}


def _private_configs() -> list[Path]:
    return [p for p in (ROOT / "config").glob("*.yaml") if p.name != "example.yaml"]


def _tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [ROOT / line for line in out.splitlines() if line]


def _private_terms(path: Path) -> set[str]:
    cfg = load_config(str(path))
    terms = {cfg.name, cfg.name.replace("-", " ")}
    names = [ex.name for ex in cfg.universe.exclude if ex.name]
    terms |= set(names) | {normalize_name(n) for n in names}
    return {t.lower() for t in terms if len(t) >= 4}  # skip tiny tokens like "BXP"-length noise


@pytest.mark.skipif(not _private_configs(), reason="no private configs on this machine")
def test_private_terms_not_in_public_files():
    terms = set().union(*(_private_terms(p) for p in _private_configs()))
    leaks = []
    for f in _tracked_files():
        if f.suffix in BINARY_SUFFIXES or not f.is_file():
            continue
        text = f.read_text(errors="ignore").lower()
        leaks += [f"{f.relative_to(ROOT)}: '{t}'" for t in terms if t in text]
    assert not leaks, "Private names found in files that would be committed:\n" + "\n".join(leaks)


# -- Stage 5 outputs: buyers, drafts and their checkpoints ------------------------------------

# Every column of the top-25 export, sorted into "company-level" and "people / words to a person".
# A new export column must be added here, so nobody adds one without deciding where it may go.
COMPANY_COLUMNS = {
    "section", "company", "tier", "score", "geography_flag", "signals", "hook", "hook_source_link",
    "hook_date", "pain", "send_window", "hiring_confidence",
}  # fmt: skip
PEOPLE_COLUMNS = {
    "buyer_name", "buyer_title", "buyer_rule_used", "verified_employer", "opener_best",
    "opener_runner_up", "judge_scores", "follow_up_day5", "buyer_source",
}  # fmt: skip


def test_every_export_column_is_classified():
    from tripwire import prospects

    assert set(prospects.EXPORT_COLUMNS) == COMPANY_COLUMNS | PEOPLE_COLUMNS
    assert prospects.PEOPLE_COLUMNS == PEOPLE_COLUMNS


def _ignored(path: str) -> bool:
    return subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0


def test_exports_and_checkpoints_are_gitignored():
    from tripwire import prospects

    for step in ("research", "buyers", "copy"):
        assert _ignored(f"data/exports/checkpoints/any-config/{step}.csv"), step
    assert _ignored("data/exports/accounts_any-config.csv")
    assert _ignored("data/exports/accounts_any-config_sheet.csv")
    assert _ignored("data/cache/apollo/abc.json")  # raw Apollo responses (names, LinkedIn)
    for cols in (prospects.BUYER_COLS, prospects.COPY_COLS):
        assert cols  # checkpoint files hold people data: they only live under data/exports/


def test_no_people_data_in_tracked_files():
    """No tracked file may contain a buyer name or a LinkedIn URL from a local checkpoint."""
    import csv

    names, links = set(), set()
    for f in (ROOT / "data" / "exports" / "checkpoints").glob("*/buyers.csv"):
        for row in csv.DictReader(f.open()):
            if row.get("name") and len(row["name"]) >= 5:
                names.add(row["name"].lower())
            if row.get("linkedin_url"):
                links.add(row["linkedin_url"].lower())
    if not names and not links:
        pytest.skip("no buyer checkpoints on this machine")
    leaks = []
    for f in _tracked_files():
        if f.suffix in BINARY_SUFFIXES or not f.is_file():
            continue
        text = f.read_text(errors="ignore").lower()
        leaks += [f"{f.relative_to(ROOT)}: '{t}'" for t in names | links if t in text]
    assert not leaks, "People data found in files that would be committed:\n" + "\n".join(leaks)


# -- Clay export (company data + people's names in news summaries) ---------------------------


def test_clay_export_and_import_log_are_gitignored():
    assert _ignored("data/imports/clay_signals.csv")
    assert _ignored("data/imports/clay_predictleads_top23.csv")
    assert _ignored("data/exports/predictleads_import_log_any-config.csv")
    assert _ignored("data/exports/instantly_any-config.csv")  # names; no emails
    assert _ignored("data/logs/daily_20261208.log")
    assert _ignored("data/tripwire.duckdb")  # snapshots and daily changes
    assert _ignored("data/labels/feedback_any-config.csv")  # your verdicts (company names)
    assert _ignored("data/labels/label_session_any-config.csv")  # your labels
    assert _ignored("data/labels/label_session_any-config.key.csv")  # what the sheet hides
    assert _ignored("data/labels/label_session_any-config_ranks40-150.csv")  # the lower-rank sheet
    assert _ignored("data/cache/lookups/any-config/abc.json")  # cached lookups
    assert _ignored("data/exports/checkpoints/any-config/copy_labels.csv")  # drafts for the sheet
    assert _ignored("data/tune_backups/20261208T000000Z/signal_weights.csv")
    assert _ignored("data/imports/anything_else.csv")
    assert _ignored("data/exports/clay_import_log_any-config.csv")


def test_no_names_from_the_clay_export_in_tracked_files():
    """People named in Clay's leader summaries must not appear in any tracked file."""
    import json
    import re

    from tripwire.clay_signals import read_rows

    path = ROOT / "data" / "imports" / "clay_signals.csv"
    if not path.exists():
        pytest.skip("no Clay export on this machine")
    names = set()
    for row in read_rows(path):
        cell = (row.get("Real Estate Events") or "").strip()
        for e in json.loads(cell) if cell else []:
            if e.get("type") == "new_leader":
                # "named Pat Doe Executive ..." -> the two words after the verb
                m = re.search(r"\b(?:named|appointed|promoted|reappointed)\s+(?:President\s+)?"
                              r"([A-Z][a-z]+(?: [A-Z]\.)? [A-Z][a-zA-Z'-]+)", e.get("summary", ""))  # fmt: skip
                if m:
                    names.add(m.group(1).lower())
    assert names, "expected leader names in the Clay export"
    leaks = []
    for f in _tracked_files():
        if f.suffix in BINARY_SUFFIXES or not f.is_file():
            continue
        text = f.read_text(errors="ignore").lower()
        leaks += [f"{f.relative_to(ROOT)}: '{n}'" for n in names if n in text]
    assert not leaks, "Names from the Clay export found in tracked files:\n" + "\n".join(leaks)
