"""One HTTP client for every source: disk cache, per-host rate limits, retries.

Every response is saved under data/cache/<source>/<hash>.json. A rerun inside the TTL
reads from disk, so it costs nothing and doesn't hit anyone's servers.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

# Max requests per second, per host group. SEC allows 10/s; we stay under it.
# Everyone else (company sites, job boards): 1 request per second per host.
RATE_LIMITS = {"sec.gov": 8.0}
DEFAULT_RATE = 1.0
# Hosts that rate-limit hard (HTTP 429 on a second request within a second or two). This is a
# ceiling every run respects, whatever rates it asks for; all of a vendor's tenants share it.
SLOW_HOSTS = {"myworkdayjobs.com": 0.5, "myworkdaysite.com": 0.5}
# A 429 without Retry-After waits this long before retry n (n = 0, 1, 2): 5, 10, 20 s.
RATE_LIMITED_BACKOFF_S = 5.0
# Statuses worth caching: success, and "not found" (e.g. "this company has no Greenhouse board").
CACHEABLE = {200, 404}
# A server error that survived the retries is remembered for ERROR_TTL_HOURS, so a rerun doesn't
# spend ~20s of retries on every document SEC is failing to serve that day.
ERROR_STATUSES = {500, 502, 503, 504}
ERROR_TTL_HOURS = 6
RETRY_STATUSES = {429, 500, 502, 503, 504}


# A page that takes longer than this in total (connect + headers + body) is abandoned, and its
# host is skipped for the rest of the run. httpx's own timeout restarts on every chunk, so a server
# that dribbles a byte every few seconds would otherwise hold a run forever.
TOTAL_TIMEOUT_S = 15.0


class HostTimedOut(httpx.TimeoutException):
    """A request ran past TOTAL_TIMEOUT_S, or its host already did once this run."""


class OfflineCacheMiss(RuntimeError):
    """Raised in --offline mode when a response isn't in the cache yet."""


@dataclass
class Response:
    status: int
    text: str
    url: str
    from_cache: bool

    def json(self) -> Any:
        return json.loads(self.text)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


def _host_group(url: str) -> str:
    host = httpx.URL(url).host
    for group in (*RATE_LIMITS, *SLOW_HOSTS):
        if host == group or host.endswith("." + group):
            return group
    return host


class _RateLimiter:
    """One lock per host, so waiting on a slow host never blocks requests to other hosts."""

    def __init__(self, limits: dict[str, float] | None = None) -> None:
        self._limits = RATE_LIMITS if limits is None else limits
        self._last: dict[str, float] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def wait(self, group: str) -> None:
        rate = self._limits.get(group, DEFAULT_RATE)
        if group in SLOW_HOSTS:
            rate = min(rate, SLOW_HOSTS[group])
        interval = 1.0 / rate
        with self._guard:
            lock = self._locks.setdefault(group, threading.Lock())
        with lock:
            next_ok = self._last.get(group, 0.0) + interval
            delay = next_ok - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._last[group] = time.monotonic()


class HttpClient:
    def __init__(
        self,
        cache_dir: Path,
        user_agent: str,
        *,
        offline: bool = False,
        transport: httpx.BaseTransport | None = None,
        max_retries: int = 3,
        rate_limits: dict[str, float] | None = None,
        total_timeout: float = TOTAL_TIMEOUT_S,
    ) -> None:
        """`rate_limits`: requests / second per host group; {} = 1 per second everywhere,
        SEC included (discovery and lookup)."""
        self.cache_dir = cache_dir
        self.offline = offline
        self.max_retries = max_retries
        self._limiter = _RateLimiter(rate_limits)
        self.total_timeout = total_timeout
        self.timed_out: dict[str, str] = {}  # host -> the URL that timed out (for "couldn't check")
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=min(20.0, total_timeout),
            follow_redirects=True,
            transport=transport,
        )
        # Counters for the end-of-run summary: {"edgar": 12, ...}
        self.network_calls: Counter[str] = Counter()
        self.cache_hits: Counter[str] = Counter()

    def close(self) -> None:
        self._client.close()

    # -- cache -------------------------------------------------------------

    @staticmethod
    def cache_key(method: str, url: str, params: dict | None, body: Any) -> str:
        # Headers are deliberately NOT part of the key, so API keys never end up in it.
        raw = json.dumps([method.upper(), url, params or {}, body], sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _cache_path(self, source: str, key: str) -> Path:
        return self.cache_dir / source / f"{key}.json"

    def _read_cache(self, path: Path, ttl_hours: float | None) -> dict | None:
        if not path.exists():
            return None
        entry = json.loads(path.read_text())
        if entry["status"] in ERROR_STATUSES:
            ttl_hours = ERROR_TTL_HOURS if ttl_hours is None else min(ttl_hours, ERROR_TTL_HOURS)
        if ttl_hours is not None:
            age_h = (
                datetime.now(UTC) - datetime.fromisoformat(entry["fetched_at"])
            ).total_seconds()
            if age_h / 3600 > ttl_hours and not self.offline:
                return None
        return entry

    # -- requests ----------------------------------------------------------

    def request(
        self,
        method: str,
        url: str,
        *,
        source: str,
        params: dict | None = None,
        json_body: Any = None,
        headers: dict | None = None,
        ttl_hours: float | None = 24,
        cache: bool = True,
    ) -> Response:
        """`ttl_hours=None` means cache forever (good for immutable things like old filings).
        `cache=False` skips the disk cache (for big documents whose extracted facts we cache)."""
        key = self.cache_key(method, url, params, json_body)
        path = self._cache_path(source, key)
        cached = self._read_cache(path, ttl_hours) if cache else None
        if cached is not None:
            self.cache_hits[source] += 1
            return Response(cached["status"], cached["text"], cached["url"], from_cache=True)
        if self.offline:
            raise OfflineCacheMiss(f"[offline] not cached: {method} {url}")

        resp = self._send_with_retries(method, url, params, json_body, headers)
        self.network_calls[source] += 1
        result = Response(resp.status_code, resp.text, str(resp.url), from_cache=False)
        if cache and (resp.status_code in CACHEABLE or resp.status_code in ERROR_STATUSES):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {
                        "url": result.url,
                        "status": result.status,
                        "fetched_at": datetime.now(UTC).isoformat(),
                        "text": result.text,
                    }
                )
            )
        return result

    def get(self, url: str, *, source: str, **kwargs: Any) -> Response:
        return self.request("GET", url, source=source, **kwargs)

    def post(self, url: str, *, source: str, **kwargs: Any) -> Response:
        return self.request("POST", url, source=source, **kwargs)

    def get_prefix(self, url: str, *, source: str, max_bytes: int) -> Response:
        """Download only the first `max_bytes` of a large document (never cached here)."""
        if self.offline:
            raise OfflineCacheMiss(f"[offline] not cached: GET {url}")
        self._limiter.wait(_host_group(url))
        chunks, size = [], 0
        with self._client.stream("GET", url) as resp:
            for chunk in resp.iter_bytes():
                chunks.append(chunk)
                size += len(chunk)
                if size >= max_bytes:
                    break
            status, final_url = resp.status_code, str(resp.url)
        self.network_calls[source] += 1
        text = b"".join(chunks)[:max_bytes].decode("utf-8", errors="ignore")
        return Response(status, text, final_url, from_cache=False)

    def _fetch(self, method, url, params, json_body, headers) -> httpx.Response:
        """One request with a hard total deadline. It runs on a daemon thread that also stops
        itself between chunks once the deadline passes; the caller waits at most the deadline."""
        host = httpx.URL(url).host
        if host in self.timed_out:
            raise HostTimedOut(f"{host} timed out earlier in this run")
        deadline = time.monotonic() + self.total_timeout
        box: dict[str, Any] = {}

        def work() -> None:
            try:
                req = self._client.build_request(
                    method, url, params=params, json=json_body, headers=headers
                )
                resp = self._client.send(req, stream=True)
                try:
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body += chunk
                        if time.monotonic() > deadline:
                            raise HostTimedOut(f"{host}: over {self.total_timeout:g}s")
                    resp._content = bytes(body)  # so .text works after the stream closes
                finally:
                    resp.close()
                box["resp"] = resp
            except BaseException as exc:  # handed to the caller below
                box["exc"] = exc

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(max(0.0, deadline - time.monotonic()) + 0.5)
        if t.is_alive() or isinstance(box.get("exc"), HostTimedOut):
            self.timed_out[host] = url
            raise HostTimedOut(f"{host}: no full response in {self.total_timeout:g}s")
        if "exc" in box:
            raise box["exc"]
        return box["resp"]

    def _send_with_retries(self, method, url, params, json_body, headers) -> httpx.Response:
        group = _host_group(url)
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._limiter.wait(group)
            try:
                resp = self._fetch(method, url, params, json_body, headers)
            except HostTimedOut:
                raise  # never retried: the host is skipped for the rest of the run
            except httpx.ConnectError:
                # DNS failure or refused connection: retrying won't help (a guessed domain that
                # doesn't exist). The host is skipped for the rest of the run.
                self.timed_out.setdefault(httpx.URL(url).host, url)
                raise
            except httpx.TransportError as exc:
                last_exc = exc
            else:
                if resp.status_code not in RETRY_STATUSES or attempt == self.max_retries:
                    return resp
                retry_after = resp.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    time.sleep(min(int(retry_after), 30))
                    continue
                if resp.status_code == 429:  # rate-limited: a short pause just gets another 429
                    time.sleep(RATE_LIMITED_BACKOFF_S * 2**attempt)
                    continue
            time.sleep(2**attempt)
        raise RuntimeError(f"Request failed after retries: {method} {url}") from last_exc
