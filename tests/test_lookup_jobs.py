"""The job-board fallback: a live lookup whose board failed is queued for the daily run, which reads
it in full and stores that as the firm's newest result. Supabase faked in memory."""

import json

import pytest

from tripwire import lookup_jobs as lj


class FakeRest:
    """Just enough of PostgREST for public.lookups: eq / in filters, insert, patch."""

    def __init__(self, rows):
        self.rows = rows

    def _match(self, row, params):
        for k, v in params.items():
            if k in ("select", "order", "limit"):
                continue
            op, _, val = v.partition(".")
            if op == "eq" and str(row.get(k)) != val:
                return False
            if op == "in" and row.get(k) not in val.strip("()").split(","):
                return False
        return True

    def get(self, url, params=None, **kw):
        return Resp(
            [dict(r) for r in self.rows if self._match(r, params or {})]
        )  # copies, like HTTP

    def post(self, url, json=None, **kw):
        self.rows.append(dict(json))
        return Resp([])

    def patch(self, url, params=None, json=None, **kw):
        for r in self.rows:
            if self._match(r, params):
                r.update(json)
        return Resp([])


class Resp:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data

    def raise_for_status(self):
        pass


@pytest.fixture
def rest(monkeypatch):
    fake = FakeRest(
        [
            {
                "id": "abc123",
                "query": "Acme Realty",
                "domain": "acme.com",
                "query_hash": "h1",
                "status": "done",
            }
        ]
    )
    monkeypatch.setattr(lj, "_rest", lambda: ("https://x/rest/v1", {}))
    for verb in ("get", "post", "patch"):
        monkeypatch.setattr(lj.httpx, verb, getattr(fake, verb))
    return fake


def test_only_failures_a_later_run_can_fix_are_queued():
    assert lj.board_retry_worth_it({"could_not_check": ["hiring: ats_feed_failed:workday"]})
    assert lj.board_retry_worth_it({"could_not_check": ["hiring: homepage_http_403"]})
    assert not lj.board_retry_worth_it(
        {"could_not_check": ["hiring: jobs_on_dayforce_no_public_feed"]}
    )  # no feed exists
    assert not lj.board_retry_worth_it({"could_not_check": ["hiring: no_domain"]})
    assert not lj.board_retry_worth_it({"could_not_check": []})


def test_a_failed_board_is_queued_once_and_todays_result_stays(rest):
    assert lj.queue_board("abc123") is True
    assert lj.queue_board("abc123") is True  # already waiting: not queued twice
    queued = [r for r in rest.rows if r["status"] == "board_daily"]
    assert len(queued) == 1 and queued[0]["query_hash"] == "h1"
    assert rest.rows[0]["status"] == "done"  # the visible result is untouched


def test_the_daily_run_reads_the_board_in_full_and_stores_it_as_the_newest_result(
    rest, monkeypatch
):
    from tripwire import lookup as lk

    lj.queue_board("abc123")
    seen = {}

    class Res:
        def to_json(self):
            return json.dumps(
                {"verdict": "WATCH", "score": 30, "could_not_check": [], "cost_usd": 0.001}
            )

    def fake_lookup(cfg, query, domain, fresh=False, public=False):
        seen.update(query=query, fresh=fresh, public=public)
        return Res()

    monkeypatch.setattr(lk, "lookup", fake_lookup)
    monkeypatch.setattr("tripwire.config.load_config", lambda name: object())
    monkeypatch.setenv("TRIPWIRE_PRIVATE_CONFIG", "privcfg")
    assert lj.run_daily_queue() == (1, 0)
    assert seen == {"query": "Acme Realty", "fresh": True, "public": True}
    full = [r for r in rest.rows if r["id"].endswith("-full")]
    assert (
        full
        and full[0]["status"] == "done"
        and full[0]["query_hash"] == "h1"
        and full[0]["result"]["score"] == 30
    )
    assert [r["status"] for r in rest.rows if r["id"] == "abc123-board"] == ["consumed"]
