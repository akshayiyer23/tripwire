import pytest

from tripwire.config import Caps
from tripwire.settings import Settings
from tripwire.spend import SpendCapExceeded, SpendGuard


def test_claude_cap_blocks_before_overspending():
    g = SpendGuard(Caps(claude_usd=0.50))
    g.check_claude(0.30)
    g.record_claude(0.30)
    g.check_claude(0.20)  # exactly at the cap is allowed
    with pytest.raises(SpendCapExceeded):
        g.check_claude(0.21)


def test_apollo_people_cap():
    g = SpendGuard(Caps(apollo_people_calls=2))
    for _ in range(2):
        g.check_apollo_people()
        g.record_apollo_people()
    with pytest.raises(SpendCapExceeded):
        g.check_apollo_people()


def test_apollo_jobs_cap():
    g = SpendGuard(Caps(apollo_jobs_calls=0))
    with pytest.raises(SpendCapExceeded):
        g.check_apollo_jobs()


def test_secrets_never_print():
    s = Settings(anthropic_api_key="sk-ant-should-not-print", _env_file=None)
    assert "sk-ant-should-not-print" not in repr(s)
    assert "sk-ant-should-not-print" not in str(s.anthropic_api_key)


def test_sec_user_agent_requires_real_email():
    with pytest.raises(RuntimeError):
        Settings(sec_user_agent_email="you@example.com", _env_file=None).sec_user_agent()
    ua = Settings(sec_user_agent_email="me@firm.com", _env_file=None).sec_user_agent()
    assert "me@firm.com" in ua


def test_a_claude_timeout_becomes_an_llm_error_and_releases_the_reservation(tmp_path):
    import anthropic
    import httpx
    import pytest

    from tripwire.config import Caps
    from tripwire.llm.client import LLM, LLMError
    from tripwire.spend import SpendGuard

    guard = SpendGuard(Caps())
    llm = LLM(guard, tmp_path, None)

    class Messages:
        def create(self, **kw):
            raise anthropic.APITimeoutError(
                request=httpx.Request("POST", "https://api.anthropic.com")
            )

    llm._client = type("C", (), {"messages": Messages()})()
    from pydantic import BaseModel

    class Out(BaseModel):
        x: int

    with pytest.raises(LLMError, match="APITimeoutError"):
        llm.parse(bucket="discovery_haiku", system="s", user="u", output_model=Out, max_tokens=50)
    assert guard.claude_reserved == 0 and guard.claude_usd == 0
