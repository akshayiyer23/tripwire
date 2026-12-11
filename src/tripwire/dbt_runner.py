"""Run dbt from Python so `tripwire run` is one command."""

from __future__ import annotations

import json
import os

from tripwire.settings import DB_PATH, DBT_DIR


class DbtFailed(RuntimeError):
    pass


def run_dbt(
    command: str, config_name: str, *, select: str | None = None, extra_vars: dict | None = None
) -> list[tuple[str, str]]:
    """Run a dbt command (`build`, `run`, `test`, `seed`, `parse`). Returns [(node_name, status)]."""
    from dbt.cli.main import dbtRunner  # imported lazily: dbt is slow to import

    os.environ["TRIPWIRE_DB"] = str(DB_PATH)
    args = [
        command,
        "--project-dir",
        str(DBT_DIR),
        "--profiles-dir",
        str(DBT_DIR),
        "--vars",
        json.dumps({"config_name": config_name, **(extra_vars or {})}),
        "--quiet",
    ]
    if command in ("build", "seed"):
        # Seeds are a few rows of tuning knobs; reload them so a changed column never breaks a run.
        args.append("--full-refresh")
    if select:
        args += ["--select", select]
    res = dbtRunner().invoke(args)
    if res.exception:
        raise DbtFailed(f"dbt {command} crashed: {res.exception}")
    if command == "parse":  # returns the manifest, not node results
        if not res.success:
            raise DbtFailed("dbt parse failed: see dbt/logs/dbt.log")
        return []
    results = [(r.node.name, str(r.status)) for r in (res.result or [])]
    if not res.success:
        bad = [f"{n} ({s})" for n, s in results if s not in ("success", "pass")]
        raise DbtFailed(f"dbt {command} failed: {', '.join(bad) or 'see dbt/logs/dbt.log'}")
    return results
