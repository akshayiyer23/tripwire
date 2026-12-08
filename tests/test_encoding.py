"""UTF-8 end to end: no output may contain "¬" (UTF-8 read as Mac Roman: "¬£" for "£", "¬†" for
a non-breaking space), and every CSV a person opens carries a byte-order mark so Excel reads it
as UTF-8."""

import re
from pathlib import Path

import pytest

from tripwire.textfmt import clean_text

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "garbled, clean",
    [
        ("UK sale for ¬£1.2bn", "UK sale for £1.2bn"),
        ("EVP, CIO¬†& Interim CFO", "EVP, CIO & Interim CFO"),
        ("Â£5m", "£5m"),
        ("itâ€™s", "it’s"),
        ("EVP, CIO & CFO", "EVP, CIO & CFO"),
        ("zero​width", "zerowidth"),
        ("£5m at the café", "£5m at the café"),  # already right: untouched
    ],
)
def test_clean_text_repairs_mojibake_and_odd_spaces(garbled, clean):
    assert clean_text(garbled) == clean


def test_inserts_are_cleaned():
    import duckdb

    from tripwire import db

    con = duckdb.connect()
    con.execute("create table t (a varchar, b integer)")
    db.insert(con, "t", ("a", "b"), [("Acme¬†sold a UK portfolio for ¬£1.2bn", 1)])
    assert con.execute("select a from t").fetchone()[0] == "Acme sold a UK portfolio for £1.2bn"


PEOPLE_FACING = [  # (file, the open(...) that writes a CSV a person opens)
    ("src/tripwire/labels.py", "path.open"),
    ("src/tripwire/feedback.py", "path.open"),
    ("src/tripwire/prospects.py", "plain.open"),
    ("src/tripwire/prospects.py", "sheet.open"),
    ("src/tripwire/delivery/instantly.py", "out.open"),
    ("src/tripwire/clay.py", "path.open"),
    ("src/tripwire/clay_signals.py", "st.log_path.open"),
    ("src/tripwire/predictleads.py", "st.log_path.open"),
]


@pytest.mark.parametrize("path, call", PEOPLE_FACING)
def test_people_facing_csvs_have_a_byte_order_mark(path, call):
    src = (ROOT / path).read_text()
    writes = re.findall(re.escape(call) + r'\("w"[^)]*\)', src)
    assert writes and all('encoding="utf-8-sig"' in w for w in writes), (path, writes)


def test_no_output_contains_mojibake():
    """Every local output that exists (exports, labels, logs): none may contain '¬'."""
    files = [p for d in ("data/exports", "data/labels", "data/logs") for p in (ROOT / d).rglob("*")
             if p.is_file() and p.suffix in (".csv", ".md", ".txt", ".json")]  # fmt: skip
    bad = [
        str(p.relative_to(ROOT))
        for p in files
        if "¬" in p.read_text(encoding="utf-8-sig", errors="replace")
    ]
    assert bad == []


def test_every_csv_reader_handles_a_byte_order_mark():
    """A CSV written with a byte-order mark must read back with its first column intact (the
    Instantly file once came out empty because 'section' read as '\\ufeffsection')."""
    offenders = []
    for path in (ROOT / "src").rglob("*.py"):
        for line in path.read_text().splitlines():
            if "DictReader(" in line and ".open(" in line and "utf-8-sig" not in line:
                offenders.append(f"{path.relative_to(ROOT)}: {line.strip()}")
    assert offenders == []
