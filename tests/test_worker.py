"""The lookup worker's API and job runner, with the subprocess and Supabase faked."""

import base64
import io
import json
import os
import queue

import pytest

pytest.importorskip(
    "fastapi"
)  # the worker extra (uv sync --extra worker); CI's plain sync skips these
os.environ["WORKER_SKIP_BOOT"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from tripwire import worker as w  # noqa: E402

TOKEN = "t" * 40


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setenv("WORKER_TOKEN", TOKEN)
    monkeypatch.setenv("TRIPWIRE_PRIVATE_CONFIG", "privcfg")
    w.state.seen = set()
    w.state.jobs = queue.Queue(maxsize=w.QUEUE_MAX)
    w.state.status = "ready"
    calls = []
    monkeypatch.setattr(
        w, "update", lambda job_id, **f: calls.append((job_id, json.loads(json.dumps(f))))
    )
    return calls


client = TestClient(w.app)
auth = {"Authorization": f"Bearer {TOKEN}"}


def test_health_needs_no_token_and_shows_no_secrets():
    r = client.get("/health")
    body = r.json()
    assert r.status_code == 200
    assert set(body) == {"status", "busy", "queued", "snapshot_age_s", "memory", "last_job"}
    assert "children_peak_mb" in body["memory"]


def test_lookups_need_the_token():
    body = {"id": "abc123", "company": "Acme Realty"}
    assert client.post("/lookups", json=body).status_code == 401
    assert (
        client.post("/lookups", json=body, headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )
    assert client.post("/lookups", json=body, headers=auth).status_code == 202


def test_a_resent_job_runs_once_and_a_full_queue_says_busy():
    body = {"id": "abc123", "company": "Acme Realty"}
    assert client.post("/lookups", json=body, headers=auth).json()["accepted"] is True
    assert client.post("/lookups", json=body, headers=auth).json()["accepted"] is False
    for i in range(w.QUEUE_MAX - 1):
        client.post("/lookups", json={"id": f"job{i:04d}", "company": "X Co"}, headers=auth)
    assert (
        client.post("/lookups", json={"id": "onemore", "company": "X Co"}, headers=auth).status_code
        == 429
    )


def test_bad_input_is_refused():
    for body in ({"id": "a b c d", "company": "Acme"}, {"id": "abc123", "company": "A"},
                 {"id": "abc123", "company": "Acme", "domain": "acme.com/../x"}):  # fmt: skip
        assert client.post("/lookups", json=body, headers=auth).status_code == 422


class FakeProc:
    def __init__(self, out: dict | None, code: int = 0):
        steps = "".join(json.dumps({"step": s}) + "\n" for s in ("Checking SEC filings", "Scoring"))
        self.stderr = io.StringIO("some log line\n" + steps)
        self.stdout = io.StringIO(json.dumps(out) if out is not None else "")
        self.code = code

    def wait(self):
        return self.code

    def kill(self):
        pass


def run(monkeypatch, out, code=0):
    seen = {}

    def popen(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return FakeProc(out, code)

    monkeypatch.setattr(w.subprocess, "Popen", popen)
    w.run_job(w.Job(id="abc123", company="Acme Realty", domain="acme.com"))
    return seen


def test_a_job_streams_its_steps_and_stores_the_checked_result(monkeypatch, fresh):
    result = {
        "query": "Acme Realty",
        "verdict": "WATCH",
        "score": 20,
        "signals": [],
        "cost_usd": 0.0003,
    }
    seen = run(monkeypatch, result)
    assert seen["cmd"][1:3] == ["lookup", "Acme Realty"]
    assert {"--public", "--progress", "--json"} <= set(seen["cmd"]) and "apollo" not in " ".join(
        seen["cmd"]
    ).lower()
    assert seen["env"]["TRIPWIRE_DUCKDB_MEMORY"] == "256MB"
    statuses = [f.get("status") for _, f in fresh if f.get("status")]
    assert statuses == ["running", "done"]
    assert [s["step"] for s in fresh[-2][1]["progress"]] == ["Checking SEC filings", "Scoring"]
    assert fresh[-1][1]["result"]["verdict"] == "WATCH"


def test_a_result_with_people_or_the_config_name_is_never_stored(monkeypatch, fresh):
    run(monkeypatch, {"verdict": "WATCH", "buyer_name": "Jane Doe"})
    assert fresh[-1][1] == {"status": "failed", "error": "result rejected: PublishPrivacyError"}
    run(monkeypatch, {"verdict": "WATCH", "reasons": ["matched privcfg"]})
    assert fresh[-1][1]["status"] == "failed"


def test_a_failed_or_killed_lookup_is_marked_failed(monkeypatch, fresh):
    run(monkeypatch, None, code=1)
    assert fresh[-1][1] == {"status": "failed", "error": "exit 1"}
    run(monkeypatch, None, code=-9)
    assert fresh[-1][1] == {"status": "failed", "error": "timed out"}


def test_config_comes_from_env_into_gitignored_paths(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TRIPWIRE_CONFIG_B64", base64.b64encode(b"name: privcfg\n").decode())
    monkeypatch.setenv("TRIPWIRE_SEED_B64", base64.b64encode(b"name\nAcme\n").decode())
    w.write_config()
    cfg = tmp_path / "config" / "privcfg.yaml"
    assert cfg.read_text() == "name: privcfg\n" and oct(cfg.stat().st_mode)[-3:] == "600"
    assert (tmp_path / "data/seeds/companies_privcfg.csv").exists()


def test_a_lookup_whose_board_failed_is_queued_and_says_so(monkeypatch, fresh):
    queued = []
    monkeypatch.setattr(w, "queue_board", lambda job_id: queued.append(job_id) or True)
    run(monkeypatch, {"verdict": "WATCH", "could_not_check": ["hiring: ats_feed_failed:workday"]})
    assert queued == ["abc123"] and fresh[-1][1]["result"]["board_queued"] is True
    queued.clear()
    run(monkeypatch, {"verdict": "WATCH", "could_not_check": []})
    assert queued == [] and "board_queued" not in fresh[-1][1]["result"]
