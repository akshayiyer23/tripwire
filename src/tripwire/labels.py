"""One labeling sheet for you: Stage 8 feedback and Stage 9 eval labels in one pass.

  tripwire labels:session   writes data/labels/label_session_<config>.csv (gitignored)
  tripwire labels:import    reads it back: feedback verdicts + eval labels, 20 tune / 10 holdout

The sheet has 30 firms: the top 20, plus 10 drawn from ranks 26-150 so the eval also sees weaker
firms. Only about 60 firms have a live signal, so the 10 are: 7 from the rest of the signal firms
(one per score band) and 3 with no signal at all (one each at score 10, 5 and 0: full fit, half
fit, fit gate failed). Rows are shuffled and rank / score are hidden so
they don't sway you. What the sheet hides is kept next to it in a key file
(label_session_<config>.key.csv, also gitignored), and read back at import.

Split: within each label (great / okay / poor), firms are ordered by a fixed hash of their id
and every third one is holdout, so both halves get a similar mix. A firm keeps its split on a
re-import. Holdout verdicts never feed `tripwire tune`; they only measure.
"""

from __future__ import annotations

import csv
import hashlib
import random
from dataclasses import dataclass
from pathlib import Path

from tripwire import db
from tripwire import prospects as pr
from tripwire.config import Config
from tripwire.feedback import LABELS_DIR, FeedbackError, record
from tripwire.settings import DB_PATH, EXPORTS_DIR
from tripwire.textfmt import clean_text, nice_title, short_location

TOP = 20
SAMPLE_SIGNAL = 7  # from signal firms ranked 26+, one per score band
SAMPLE_QUIET = 3  # no live signal: one per distinct score (10 / 5 / 0)
SAMPLE_FROM, SAMPLE_TO = 26, 150
HOLDOUT_EVERY = 3  # 30 firms -> 10 holdout
SEED = 20261208
LABELS = {"great", "okay", "poor"}
SHEET_COLUMNS = ["firm", "hq", "why_now", "signal_1", "signal_2", "signal_3", "buyer_title",
                 "opener", "label", "verdict", "opener_ok", "reason", "row_id"]  # fmt: skip
KEY_COLUMNS = ["row_id", "company_id", "name", "rank", "score", "group"]
KIND = {"hiring": "Hiring", "acquisition_or_fund_close": "Deal / fund", "new_leader": "New leader"}


def sheet_path(cfg: Config) -> Path:
    return LABELS_DIR / f"label_session_{cfg.name}.csv"


def key_for(sheet: Path) -> Path:
    """What a sheet hides (rank, score, group) sits next to it: <sheet>.key.csv."""
    return sheet.with_name(sheet.stem + ".key.csv")


def key_path(cfg: Config) -> Path:
    return key_for(sheet_path(cfg))


def pick_sample(pool: list, n: int = SAMPLE_SIGNAL, seed: int = SEED) -> list:
    """One firm from each of n equal score bands (pool sorted by score, high to low)."""
    pool = sorted(pool, key=lambda a: -a.score)
    rng = random.Random(seed)
    out = []
    for i in range(n):
        band = pool[i * len(pool) // n : (i + 1) * len(pool) // n]
        if band:
            out.append(rng.choice(band))
    return out


def quiet_firms(
    cfg: Config, skip: set[str], ranked: int, seed: int = SEED, every: bool = False
) -> list:
    """Firms with no live signal, ranked SAMPLE_FROM-SAMPLE_TO overall: one per distinct score
    (`every`: all of them, any rank)."""
    con = db.connect(DB_PATH)
    try:
        rows = con.execute(
            """select s.company_id, s.name, c.domain, c.ticker, c.cik, c.hq_state, s.tier, s.score,
                      s.rank, s.fit_reason
               from gold.account_scores s join silver.stg_companies c using (company_id)
               where s.config_name = ? and s.rank between ? and ? order by s.rank""",
            [cfg.name, 1 if every else SAMPLE_FROM, 100_000 if every else SAMPLE_TO],
        ).fetchall()
    finally:
        con.close()
    pool = [pr.Account(*r) for r in rows if r[0] not in skip]
    if every:
        return pool
    rng = random.Random(seed)
    scores = sorted({a.score for a in pool}, reverse=True)
    picks = [rng.choice([a for a in pool if a.score == sc]) for sc in scores[:SAMPLE_QUIET]]
    return picks


def signal_cell(a, s) -> str:
    what = nice_title(s.text) if s.type == "hiring" else a.rebrand(s.text)
    where = short_location(s.location) if s.location else (s.place or "")
    if s.location and not where:
        where = "US" if s.geo == "US" else ""  # a country or region only
    if where and where.split(",")[0].lower() in what.lower():
        where = ""  # the title already names it ("Director, REO Asset Management Miami, FL")
    meta = ", ".join(x for x in (where, s.date) if x)
    return f"{KIND.get(s.type, s.type)}: {what}" + (f" ({meta})" if meta else "") + f" {s.url}"


def top_signals(a, n: int = 3) -> list[str]:
    seen, out = set(), []
    for s in sorted(a.signals, key=lambda s: -s.points):
        k = (s.type, s.text.lower().strip())
        if k not in seen:
            seen.add(k)
            out.append(signal_cell(a, s))
    return (out + ["", "", ""])[:n]


def _first_rows(path: Path) -> dict[str, dict]:
    """company_id -> the first draft row (the top buyer's)."""
    out: dict[str, dict] = {}
    if path.exists():
        for r in csv.DictReader(path.open(newline="", encoding="utf-8-sig")):
            out.setdefault(r["company_id"], r)
    return out


def build_session(cfg: Config, llm) -> tuple[Path, list, list]:
    """The first sheet: the top 20 + 10 sampled from ranks 26-150."""
    accounts = pr.load_accounts(cfg, SAMPLE_TO + pr.WATCHLIST_LOOKAHEAD)
    pr.attach_research(cfg, accounts)  # research is what marks some firms non-US (Hines)
    us = [a for a in accounts if not pr.geography_flag(a.signals).startswith("non-US only")]
    top = us[:TOP]
    sample = pick_sample(us[SAMPLE_FROM - 1 : SAMPLE_TO])
    quiet = quiet_firms(cfg, {a.company_id for a in accounts}, len(us))
    sample += quiet
    rank = {a.company_id: i for i, a in enumerate(us + quiet, start=1)}
    groups = {a.company_id: "top20" for a in top} | {a.company_id: "sample_26_150" for a in sample}
    write_sheet(cfg, llm, top + sample, rank, groups, sheet_path(cfg))
    return sheet_path(cfg), top, sample


def export_sample(
    cfg: Config, llm, lo: int, hi: int, n: int, seed: int = SEED
) -> tuple[Path, list]:
    """A random n from the model's ranks lo-hi (today's order, US-first) that you haven't
    labeled, in the same sheet format, so the eval also sees firms the model ranked low."""
    from tripwire.eval import load_labels, rankings

    order = rankings(cfg)["model"]
    labeled = set(load_labels(cfg))
    pool = [cid for cid in order[lo - 1 : hi] if cid not in labeled]
    picked = random.Random(seed).sample(pool, min(n, len(pool)))
    rank = {cid: i for i, cid in enumerate(order, start=1)}
    live = {a.company_id: a for a in pr.load_accounts(cfg, 10_000)}
    pr.attach_research(cfg, list(live.values()))
    quiet = {a.company_id: a for a in quiet_firms(cfg, set(live), 0, seed=seed, every=True)}
    chosen = [live.get(cid) or quiet[cid] for cid in picked if cid in live or cid in quiet]
    path = LABELS_DIR / f"label_session_{cfg.name}_ranks{lo}-{hi}.csv"
    write_sheet(cfg, llm, chosen, rank, {a.company_id: f"random_{lo}_{hi}" for a in chosen}, path)
    return path, chosen


def write_sheet(cfg: Config, llm, chosen: list, rank: dict, groups: dict, path: Path) -> None:
    """The sheet (shuffled; no rank or score) and its key file next to it. Firms without a draft
    get one for the title the buyer rule picks (no Apollo), in a separate checkpoint so they
    never reach the exports."""
    today = pr.date.today()
    ck_dir = EXPORTS_DIR / "checkpoints" / cfg.name
    drafted = _first_rows(ck_dir / "copy.csv")
    need = [a for a in chosen if a.company_id not in drafted and a.signals]
    if need:
        pr.step_copy(cfg, llm, need, today, pilot=False, placeholder=True, checkpoint="copy_labels")
    extra = _first_rows(ck_dir / "copy_labels.csv")
    buyers = {}
    if (ck_dir / "buyers.csv").exists():
        for r in csv.DictReader((ck_dir / "buyers.csv").open(newline="", encoding="utf-8-sig")):
            if r.get("verified") == "True":
                buyers.setdefault(r["company_id"], r["title"])

    con = db.connect(DB_PATH)
    try:
        why = dict(con.execute(
            "select company_id, why_now from gold.account_explanations where config_name = ?",
            [cfg.name]).fetchall())  # fmt: skip
    finally:
        con.close()

    rows, keys = [], []
    for a in chosen:
        draft = drafted.get(a.company_id) or extra.get(a.company_id) or {}
        title = buyers.get(a.company_id) or (
            draft.get("role") and f"{draft['role']} (title only, no person looked up)"
        )
        if not title and a.signals:
            title = pr.buyer_rules(a.signals, cfg.buyer_rules, today)[0].titles[0] + " (title only)"
        opener = a.rebrand(draft.get("opener_best", "")) or "(no live signal, so no opener)"
        rows.append({"firm": a.display, "hq": a.hq_state or "", "why_now": a.rebrand(why.get(a.company_id, "")),
                     **dict(zip(("signal_1", "signal_2", "signal_3"), top_signals(a), strict=True)),
                     "buyer_title": title or "", "opener": opener,
                     "label": "", "verdict": "", "opener_ok": "", "reason": ""})  # fmt: skip
        keys.append({"company_id": a.company_id, "name": a.name, "rank": rank[a.company_id],
                     "score": round(a.score, 1), "group": groups[a.company_id]})  # fmt: skip
    order = list(range(len(rows)))
    random.Random(SEED).shuffle(order)
    LABELS_DIR.mkdir(parents=True, exist_ok=True)
    with (
        path.open("w", newline="", encoding="utf-8-sig") as f,
        key_for(path).open("w", newline="") as k,
    ):
        ws, wk = csv.DictWriter(f, SHEET_COLUMNS), csv.DictWriter(k, KEY_COLUMNS)
        ws.writeheader()
        wk.writeheader()
        for row_id, i in enumerate(order, start=1):
            ws.writerow({**rows[i], "row_id": row_id})
            wk.writerow({**keys[i], "row_id": row_id})


# -- import ---------------------------------------------------------------------------------------


@dataclass
class Imported:
    labeled: int = 0
    tune: int = 0
    holdout: int = 0
    feedback: int = 0
    errors: list[str] | None = None


def _hash(company_id: str) -> str:
    return hashlib.sha256(f"{SEED}:{company_id}".encode()).hexdigest()


def assign_splits(rows: list[dict], previous: dict[str, str]) -> dict[str, str]:
    """company_id -> tune | holdout. A third of the firms are holdout (30 -> 10), shared out
    across labels in proportion (largest remainder), so both halves get a similar mix. Firms
    keep an earlier split; new firms are taken in a fixed hash order."""
    out = {r["company_id"]: previous[r["company_id"]] for r in rows if r["company_id"] in previous}
    by_label = {lab: [r for r in rows if r["label"] == lab] for lab in sorted(LABELS)}
    total = round(len(rows) / HOLDOUT_EVERY)
    exact = {lab: len(rs) * total / len(rows) for lab, rs in by_label.items()} if rows else {}
    quota = {lab: int(x) for lab, x in exact.items()}
    for lab in sorted(exact, key=lambda lab: exact[lab] - quota[lab], reverse=True)[
        : total - sum(quota.values())
    ]:
        quota[lab] += 1
    for lab, rs in by_label.items():
        held = sum(out.get(r["company_id"]) == "holdout" for r in rs)
        for r in sorted(
            (r for r in rs if r["company_id"] not in out), key=lambda r: _hash(r["company_id"])
        ):
            out[r["company_id"]] = "holdout" if held < quota[lab] else "tune"
            held += out[r["company_id"]] == "holdout"
    return out


def read_session(cfg: Config, path: Path) -> tuple[list[dict], list[str]]:
    keys = {
        r["row_id"]: r for r in csv.DictReader(key_for(path).open(newline="", encoding="utf-8-sig"))
    }
    rows, errors = [], []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for line, r in enumerate(csv.DictReader(f), start=2):
            label = (r.get("label") or "").strip().lower()
            if not label:
                continue
            k = keys.get((r.get("row_id") or "").strip())
            if not k:
                errors.append(f"line {line}: row_id not in this session's key file")
                continue
            verdict = (r.get("verdict") or "").strip().lower()
            ok = (r.get("opener_ok") or "").strip().lower()[:1]
            problems = []
            if label not in LABELS:
                problems.append(f"label '{label}' (use great, okay or poor)")
            if verdict not in ("", "accept", "dismiss"):
                problems.append(f"verdict '{verdict}' (use accept or dismiss)")
            if ok not in ("", "y", "n"):
                problems.append(f"opener_ok '{r.get('opener_ok')}' (use y or n)")
            if problems:
                errors.append(f"line {line} ({r.get('firm')}): " + "; ".join(problems))
                continue
            rows.append({**k, "label": label, "verdict": verdict, "opener_ok": ok,
                         "reason": clean_text((r.get("reason") or "").strip())})  # fmt: skip
    return rows, errors


def already_imported(cfg: Config, path: Path) -> int:
    """How many labels from this sheet are already stored (0 = a new sheet)."""
    con = db.connect(DB_PATH)
    try:
        return con.execute(
            "select count(*) from bronze.raw_labels where config_name = ? and session_file = ?",
            [cfg.name, path.name],
        ).fetchone()[0]
    finally:
        con.close()


def import_session(cfg: Config, path: Path) -> Imported:
    rows, errors = read_session(cfg, path)
    con = db.connect(DB_PATH)
    try:
        previous = dict(con.execute(
            """select company_id, arg_max(split, labeled_at) from bronze.raw_labels
               where config_name = ? group by 1""", [cfg.name]).fetchall())  # fmt: skip
        splits = assign_splits(rows, previous)
        for r in rows:
            con.execute(
                """insert into bronze.raw_labels (config_name, company_id, company_name, label,
                   verdict, opener_ok, reason, split, sample_group, rank_at_label, score_at_label,
                   session_file) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [cfg.name, r["company_id"], r["name"], r["label"], r["verdict"] or None,
                 r["opener_ok"] or None, r["reason"] or None, splits[r["company_id"]], r["group"],
                 int(r["rank"]), float(r["score"]), path.name],
            )  # fmt: skip
    finally:
        con.close()
    out = Imported(labeled=len(rows), errors=errors)
    out.tune = sum(splits[r["company_id"]] == "tune" for r in rows)
    out.holdout = len(rows) - out.tune
    for r in rows:
        if not r["verdict"]:
            continue
        try:
            record(cfg, r["name"], r["verdict"], r["reason"], source="label_session",
                   split=splits[r["company_id"]], company_id=r["company_id"])  # fmt: skip
            out.feedback += 1
        except FeedbackError as exc:
            errors.append(f"{r['name']}: {exc}")
    return out
