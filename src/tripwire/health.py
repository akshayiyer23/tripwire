"""Run health: does each source still work as well as it did? Fails loudly (non-zero exit) when
one drops, so the daily job goes red instead of quietly delivering a thinner digest.

  * job boards: of the firms a source read last full run, the share it still reads this run.
    Below MIN_KEEP_RATE (with at least MIN_FIRMS firms) -> fail.
  * events: each source's event count this run vs its median over the last few full runs.
    Zero where the median was MIN_EVENTS+ -> fail; under half -> warning.
  * the run itself: status other than success -> fail.
Only full pipeline runs count (not pilots, backfills or imports).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

from tripwire import db
from tripwire.settings import DB_PATH

MIN_KEEP_RATE = 0.8
MIN_FIRMS = 3
MIN_EVENTS = 3
HISTORY = 5


@dataclass
class Health:
    run_id: str = ""
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures


def board_health(prev: dict[str, str], now: dict[str, bool], h: Health) -> None:
    """prev: firm -> the source that read it last run. now: firm -> read this run?"""
    by_source: dict[str, list[bool]] = {}
    for firm, source in prev.items():
        if firm in now:
            by_source.setdefault(source, []).append(now[firm])
    for source, kept in sorted(by_source.items()):
        rate = sum(kept) / len(kept)
        h.lines.append(f"jobs  {source:<22} {sum(kept)}/{len(kept)} firms still read ({rate:.0%})")
        if len(kept) >= MIN_FIRMS and rate < MIN_KEEP_RATE:
            h.failures.append(
                f"{source}: read {sum(kept)} of {len(kept)} firms it read last run ({rate:.0%})"
            )


def event_health(history: dict[str, list[int]], now: dict[str, int], h: Health) -> None:
    """history: source -> event counts of earlier full runs. now: source -> this run's count."""
    for source in sorted(set(history) | set(now)):
        past = history.get(source, [])
        if not past:
            continue
        mid, n = median(past), now.get(source, 0)
        h.lines.append(f"events {source:<21} {n} this run (median {mid:g} over {len(past)} runs)")
        if n == 0 and mid >= MIN_EVENTS:
            h.failures.append(f"{source}: no events this run (median {mid:g})")
        elif n < mid / 2:
            h.warnings.append(f"{source}: {n} events, under half the median ({mid:g})")


def check(config_name: str) -> Health:
    con = db.connect(DB_PATH, read_only=True)
    try:
        runs = con.execute(
            """select run_id, status from bronze.raw_runs
               where config_name = ? and mode = 'full' order by started_at desc limit ?""",
            [config_name, HISTORY + 1],
        ).fetchall()
        h = Health()
        if not runs:
            h.failures.append("no full run found")
            return h
        h.run_id, status = runs[0]
        if status != "success":
            h.failures.append(f"run {h.run_id} ended with status {status}")
        if len(runs) > 1:
            prev = dict(con.execute(
                """select company_key, coalesce(source, layer, 'unknown') from bronze.raw_hiring_checks
                   where run_id = ? and hiring_status = 'checked'""", [runs[1][0]]).fetchall())  # fmt: skip
            now = dict(con.execute(
                """select company_key, bool_or(hiring_status = 'checked') from bronze.raw_hiring_checks
                   where run_id = ? group by 1""", [h.run_id]).fetchall())  # fmt: skip
            board_health(prev, now, h)
        counts: dict[str, dict[str, int]] = {}
        for run_id, source, n in con.execute(
            f"""select run_id, source, count(*) from bronze.raw_events
                where run_id in ({",".join("?" for _ in runs)}) group by all""",
            [r[0] for r in runs],
        ).fetchall():
            counts.setdefault(run_id, {})[source] = n
        history: dict[str, list[int]] = {}
        for run_id, _ in runs[1:]:
            for source in {s for c in counts.values() for s in c}:
                history.setdefault(source, []).append(counts.get(run_id, {}).get(source, 0))
        event_health(history, counts.get(h.run_id, {}), h)
    finally:
        con.close()
    return h
