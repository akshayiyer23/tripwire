import httpx
import pytest

from tripwire.http import HttpClient, OfflineCacheMiss


def _counting_transport(status=200, body="hello"):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(status, text=body)

    return httpx.MockTransport(handler), calls


def test_second_call_is_served_from_disk(tmp_path):
    transport, calls = _counting_transport()
    http = HttpClient(tmp_path, "test-agent", transport=transport)
    a = http.get("https://example.com/x", source="t")
    b = http.get("https://example.com/x", source="t")
    assert (a.from_cache, b.from_cache) == (False, True)
    assert b.text == "hello"
    assert calls["n"] == 1
    assert http.network_calls["t"] == 1 and http.cache_hits["t"] == 1


def test_404_is_cached_and_500_is_remembered_only_briefly(tmp_path):
    transport, calls = _counting_transport(status=404)
    http = HttpClient(tmp_path, "test-agent", transport=transport)
    http.get("https://example.com/missing", source="t")
    http.get("https://example.com/missing", source="t")
    assert calls["n"] == 1

    transport, calls = _counting_transport(status=500)
    http = HttpClient(tmp_path / "b", "test-agent", transport=transport, max_retries=0)
    http.get("https://example.com/boom", source="t")
    http.get("https://example.com/boom", source="t")
    assert (
        calls["n"] == 1
    )  # a server error is remembered (for ERROR_TTL_HOURS; see test_http_timeout)


def test_offline_mode_never_hits_network(tmp_path):
    transport, calls = _counting_transport()
    http = HttpClient(tmp_path, "test-agent", transport=transport, offline=True)
    with pytest.raises(OfflineCacheMiss):
        http.get("https://example.com/new", source="t")
    assert calls["n"] == 0


def test_cache_key_ignores_headers_so_keys_never_land_on_disk(tmp_path):
    transport, _ = _counting_transport()
    http = HttpClient(tmp_path, "test-agent", transport=transport)
    http.get("https://example.com/api", source="t", headers={"X-Api-Key": "sk-secret-123"})
    for f in tmp_path.rglob("*.json"):
        assert "sk-secret-123" not in f.read_text()
