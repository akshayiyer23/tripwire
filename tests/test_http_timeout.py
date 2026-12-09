"""A server that dribbles its answer (a byte every 0.3s) must not hold a run: the request gives up
at the total time limit, the host is skipped for the rest of the run, and lookups report it."""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tripwire.http import HostTimedOut, HttpClient


class Dribble(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        try:
            for _ in range(1000):  # 300 seconds in all, each byte well inside a read timeout
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.3)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass


class Quick(Dribble):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_a_dribbling_server_hits_the_total_limit_and_its_host_is_skipped(tmp_path):
    srv, base = serve(Dribble)
    http = HttpClient(tmp_path, "test", total_timeout=1.5, max_retries=0)
    t0 = time.monotonic()
    with pytest.raises(HostTimedOut):
        http.get(f"{base}/slow", source="pages", cache=False)
    assert time.monotonic() - t0 < 4  # a hard total, not per read (it would run 300s)
    assert "127.0.0.1" in http.timed_out
    t1 = time.monotonic()
    with pytest.raises(HostTimedOut):  # skipped at once for the rest of the run
        http.get(f"{base}/other", source="pages", cache=False)
    assert time.monotonic() - t1 < 0.5
    srv.shutdown()


def test_a_normal_server_is_unaffected(tmp_path):
    srv, base = serve(Quick)
    http = HttpClient(tmp_path, "test", total_timeout=1.5)
    assert http.get(f"{base}/", source="pages", cache=False).text == "ok"
    assert http.timed_out == {}
    srv.shutdown()


def test_lookups_list_timed_out_hosts_as_could_not_check(tmp_path):
    from tripwire.lookup import timed_out_notes

    http = HttpClient(tmp_path, "test", total_timeout=15)
    http.timed_out["slow.example"] = "https://slow.example/careers"
    note = timed_out_notes(http)[0]
    assert (
        note.startswith("timed out or unreachable: slow.example")
        and "15s" in note
        and "skipped" in note
    )


def test_server_errors_are_remembered_for_hours_not_forever(tmp_path):
    import httpx

    from tripwire import http as h

    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(504, text="Gateway Time-out")

    c = HttpClient(tmp_path, "test", transport=httpx.MockTransport(handler), max_retries=0)
    assert c.get("https://www.sec.gov/x", source="edgar", ttl_hours=None).status == 504
    assert c.get(
        "https://www.sec.gov/x", source="edgar", ttl_hours=None
    ).from_cache  # no second try
    assert len(calls) == 1
    # after ERROR_TTL_HOURS it is fetched again, even for "cache forever" documents
    path = next(tmp_path.rglob("*.json"))
    import json
    from datetime import UTC, datetime, timedelta

    entry = json.loads(path.read_text())
    entry["fetched_at"] = (datetime.now(UTC) - timedelta(hours=h.ERROR_TTL_HOURS + 1)).isoformat()
    path.write_text(json.dumps(entry))
    c.get("https://www.sec.gov/x", source="edgar", ttl_hours=None)
    assert len(calls) == 2
