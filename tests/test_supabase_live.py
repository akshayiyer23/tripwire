"""Live checks against the real Supabase project. Skipped unless SUPABASE_URL and
SUPABASE_PUBLISHABLE_KEY are set (they are in .env locally; CI doesn't set the publishable key)."""

import pytest

from tripwire.settings import get_settings

s = get_settings()
pytestmark = pytest.mark.skipif(
    not (s.supabase_url and s.supabase_publishable_key),
    reason="no Supabase publishable key in .env",
)


def test_publishable_key_reads_public_but_never_private_and_never_writes():
    from tripwire.publish import verify_access

    results = verify_access(s.supabase_url, s.supabase_publishable_key)
    assert results["read public.firms"] == "ok"
    assert all(v.startswith("refused") for k, v in results.items() if k.startswith("read private"))
    assert results["read public.answers"].startswith(
        "refused"
    )  # people's questions stay server-side
    assert results["read public.agent_log"].startswith("refused")
    assert results["write public.firms"].startswith("refused")
