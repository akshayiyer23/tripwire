"""Secrets and paths.

Secrets come only from environment variables / the gitignored .env file.
They are stored as `SecretStr`, so printing them shows `**********`, never the real key.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
EXPORTS_DIR = DATA_DIR / "exports"
DB_PATH = DATA_DIR / "tripwire.duckdb"
DBT_DIR = ROOT / "dbt"
CONFIG_DIR = ROOT / "config"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    sec_user_agent_email: str | None = None
    anthropic_api_key: SecretStr | None = None
    apollo_api_key: SecretStr | None = None
    slack_webhook_url: SecretStr | None = None
    hubspot_token: SecretStr | None = None
    # Optional: the digest as an email to your own address only (see delivery/email_digest.py)
    smtp_user: str | None = None
    smtp_app_password: SecretStr | None = None
    smtp_host: str = "smtp.gmail.com"
    digest_email_to: str | None = None
    # Stage 10: the site's database. The service role key writes (publish, snapshots); it never
    # goes in the browser. The browser's publishable key (sb_publishable_...) is only in Vercel.
    supabase_url: str | None = None
    # the browser's key (sb_publishable_...): public by design; here only for publish:verify
    supabase_publishable_key: str | None = None
    # the new "secret key" (sb_secret_...); SUPABASE_SECRET_KEY is accepted as well. A legacy
    # service_role JWT still works until Supabase retires those keys.
    supabase_service_role_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SECRET_KEY"),
    )

    def sec_user_agent(self) -> str:
        """SEC fair-access policy: identify yourself with a real contact email."""
        email = (self.sec_user_agent_email or "").strip()
        if not email or "@" not in email or email.endswith("example.com"):
            raise RuntimeError(
                "SEC_USER_AGENT_EMAIL is missing. Add your real email to .env "
                "(SEC requires it in the User-Agent). See .env.example."
            )
        return f"tripwire/0.1 ({email})"


@lru_cache
def get_settings() -> Settings:
    return Settings()
