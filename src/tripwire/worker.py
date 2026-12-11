"""The live lookup worker (Render free tier): a small FastAPI app around `tripwire lookup --json`.

  POST /lookups   {id, company, domain?}   (Bearer WORKER_TOKEN)   -> 202, runs in the background
  GET  /health                                                     -> warming | ready, queue size

Stateless: on boot it pulls the database snapshot from the private Supabase bucket and writes the
config from env; every job's state and result go to Supabase (public.lookups, server-only), so a
restart loses nothing the site needs. One lookup runs at a time, as a subprocess, so its memory is
freed when it ends. Lookups are public mode (no exclude list) and never use Apollo; each result
passes the same privacy check as the site's data before it is written.
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from tripwire.lookup_jobs import board_retry_worth_it, check_result, queue_board, update

JOB_TIMEOUT_S = 300  # Greystar (a 1,300-job Workday board, dozens of funds) measured 229 s
QUEUE_MAX = 5
SNAPSHOT_MAX_AGE_S = 24 * 3600
# DuckDB and dbt kept small: the instance has 512 MB and a tenth of a CPU
LOOKUP_ENV = {
    "TRIPWIRE_DBT_THREADS": "1",
    "TRIPWIRE_DUCKDB_THREADS": "1",
    "TRIPWIRE_DUCKDB_MEMORY": "256MB",
    # Workday at ~1 request / 2 s: the newest 240 jobs plus role searches, so a big board fits the
    # job's time limit (Greystar's 1,343 jobs timed out the whole lookup at 50 pages)
    "TRIPWIRE_WORKDAY_MAX_PAGES": "12",
    # Form D at 1 SEC request a second: the newest 25 filings (Greystar's adviser office has dozens)
    "TRIPWIRE_FORM_D_MAX_FILINGS": "25",
}


class Job(BaseModel):
    id: str = Field(min_length=6, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    company: str = Field(min_length=2, max_length=120)
    domain: str | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9.-]+$")


class State:
    status = "warming"  # warming | ready | failed
    snapshot_at: float | None = None
    seen: set[str] = set()
    jobs: queue.Queue[Job] = queue.Queue(maxsize=QUEUE_MAX)
    busy = False
    error: str | None = None
    last_job: dict | None = None  # seconds, exit code and memory after the latest lookup


state = State()


# -- boot ------------------------------------------------------------------------------------------


def write_config() -> None:
    """The private config and seed from env (same as the daily CI run), to gitignored paths."""
    name = os.environ["TRIPWIRE_PRIVATE_CONFIG"]
    for var, path in (("TRIPWIRE_CONFIG_B64", Path("config") / f"{name}.yaml"),
                      ("TRIPWIRE_SEED_B64", Path("data/seeds") / f"companies_{name}.csv")):  # fmt: skip
        if os.environ.get(var) and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(os.environ[var]))
            path.chmod(0o600)


def refresh_snapshot() -> None:
    from tripwire import snapshot

    snapshot.pull()
    state.snapshot_at = time.time()


def warm_dbt() -> None:
    """Parse the dbt project once with the lookup's vars, so each lookup reuses the parse. In a
    subprocess: importing dbt in the server would keep ~70 MB of it loaded for good."""
    code = "import sys; from tripwire.dbt_runner import run_dbt; run_dbt('parse', sys.argv[1])"
    name = f"{os.environ['TRIPWIRE_PRIVATE_CONFIG']}__lookup"
    subprocess.run(
        [sys.executable, "-c", code, name],
        check=True,
        env={**os.environ, **LOOKUP_ENV},
        timeout=600,
    )


def boot() -> None:
    try:
        write_config()
        if os.environ.get("WORKER_PULL_SNAPSHOT", "1") == "1":  # 0 for a local run on the local db
            refresh_snapshot()
        else:
            state.snapshot_at = time.time()
        warm_dbt()
        state.status = "ready"
    except Exception as e:  # health shows it; jobs wait
        state.status, state.error = "failed", f"{type(e).__name__}"
        print(f"boot failed: {e}", file=sys.stderr)


# -- jobs ------------------------------------------------------------------------------------------


def command(job: Job) -> list[str]:
    exe = shutil.which("tripwire") or "tripwire"
    cmd = [exe, "lookup", job.company, "--config", os.environ["TRIPWIRE_PRIVATE_CONFIG"], "--json",
           "--public", "--progress"]  # fmt: skip
    return cmd + (["--domain", job.domain] if job.domain else [])


def run_job(job: Job) -> None:
    t0 = time.monotonic()
    started = datetime.now(UTC).isoformat()
    steps: list[dict] = []
    update(job.id, status="running", started_at=started, progress=steps)
    proc = subprocess.Popen(command(job), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**os.environ, **LOOKUP_ENV})  # fmt: skip
    killer = threading.Timer(JOB_TIMEOUT_S, proc.kill)
    killer.start()
    try:
        assert proc.stderr is not None and proc.stdout is not None
        for line in proc.stderr:  # progress lines as they come
            try:
                step = json.loads(line).get("step")
            except (json.JSONDecodeError, AttributeError):
                continue
            if step:
                steps.append({"step": step, "at": datetime.now(UTC).isoformat()})
                update(job.id, progress=steps)
        out = proc.stdout.read()
        code = proc.wait()
    finally:
        killer.cancel()
    state.last_job = {
        "seconds": round(time.monotonic() - t0, 1),
        "exit": code,
        "memory": memory_mb(),
    }
    if code != 0:
        why = "timed out" if code < 0 else f"exit {code}"
        update(job.id, status="failed", error=why)
        return
    try:
        result = json.loads(out)
        check_result(result)
    except Exception as e:
        update(job.id, status="failed", error=f"result rejected: {type(e).__name__}")
        return
    if board_retry_worth_it(result):  # e.g. Workday refusing Render's cloud IP
        try:
            result["board_queued"] = queue_board(job.id)
        except Exception as e:
            print(f"couldn't queue the job board of {job.id}: {e}", file=sys.stderr)
    update(job.id, status="done", result=result, cost_usd=result.get("cost_usd"))


def worker_loop() -> None:
    while True:
        job = state.jobs.get()
        while state.status == "warming":
            time.sleep(1)
        state.busy = True
        try:
            if state.status != "ready":
                update(job.id, status="failed", error="worker not ready")
                continue
            if state.snapshot_at and time.time() - state.snapshot_at > SNAPSHOT_MAX_AGE_S:
                refresh_snapshot()
            run_job(job)
        except Exception as e:
            print(f"job {job.id} failed: {e}", file=sys.stderr)
            with suppress(Exception):
                update(job.id, status="failed", error=type(e).__name__)
        finally:
            state.busy = False


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.environ.get("WORKER_SKIP_BOOT") != "1":  # tests start nothing
        threading.Thread(target=boot, daemon=True).start()
        threading.Thread(target=worker_loop, daemon=True).start()
    yield


app = FastAPI(title="tripwire lookup worker", docs_url=None, redoc_url=None, lifespan=lifespan)


# -- API -------------------------------------------------------------------------------------------


def _authorized(header: str | None) -> bool:
    token = os.environ.get("WORKER_TOKEN", "")
    given = (header or "").removeprefix("Bearer ").strip()
    return len(token) >= 32 and hmac.compare_digest(given, token)


def memory_mb() -> dict:
    """The container's memory (cgroup) and the largest lookup subprocess so far, in MB: how close
    to the free instance's 512 MB the worker really runs. Numbers only."""
    import resource

    kb = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss  # KB on Linux
    out: dict = {"children_peak_mb": round(kb / 1024)}
    files = {
        "container_now_mb": "/sys/fs/cgroup/memory.current",
        "container_peak_mb": "/sys/fs/cgroup/memory.peak",
        "container_limit_mb": "/sys/fs/cgroup/memory.max",
    }
    for name, path in files.items():
        try:
            raw = Path(path).read_text().strip()
            out[name] = round(int(raw) / 1_048_576) if raw.isdigit() else raw
        except OSError:
            pass
    # the container total includes file cache the kernel drops under pressure; anon is what counts
    try:
        stat = dict(
            line.split() for line in Path("/sys/fs/cgroup/memory.stat").read_text().splitlines()
        )
        out["anon_mb"] = round(int(stat["anon"]) / 1_048_576)
        out["file_cache_mb"] = round(int(stat["file"]) / 1_048_576)
        events = dict(
            line.split() for line in Path("/sys/fs/cgroup/memory.events").read_text().splitlines()
        )
        out["oom_kills"] = int(events.get("oom_kill", 0))
    except (OSError, KeyError, ValueError):
        pass
    return out


@app.get("/health")
def health() -> dict:
    age = round(time.time() - state.snapshot_at) if state.snapshot_at else None
    return {
        "status": state.status,
        "busy": state.busy,
        "queued": state.jobs.qsize(),
        "snapshot_age_s": age,
        "memory": memory_mb(),
        "last_job": state.last_job,
    }


@app.post("/lookups", status_code=202)
def start(job: Job, authorization: str | None = Header(default=None)) -> dict:
    if not _authorized(authorization):
        raise HTTPException(status_code=401, detail="unauthorized")
    if job.id in state.seen:  # the site re-sends while the worker wakes up: run it once
        return {"id": job.id, "accepted": False, "reason": "already accepted"}
    try:
        state.jobs.put_nowait(job)
    except queue.Full:
        raise HTTPException(status_code=429, detail="busy") from None
    state.seen.add(job.id)
    return {"id": job.id, "accepted": True, "position": state.jobs.qsize()}
