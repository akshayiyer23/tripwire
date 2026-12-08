import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixture_text():
    def _read(name: str) -> str:
        return (FIXTURES / name).read_text()

    return _read


@pytest.fixture
def fixture_json(fixture_text):
    return lambda name: json.loads(fixture_text(name))


@pytest.fixture(autouse=True)
def no_rate_limit_in_tests(monkeypatch):
    """Tests use fake transports, so the polite 1 req/s limit only slows them down."""
    import tripwire.http

    monkeypatch.setattr(tripwire.http, "DEFAULT_RATE", 10_000.0)
    monkeypatch.setattr(tripwire.http, "RATE_LIMITS", {"sec.gov": 10_000.0})
