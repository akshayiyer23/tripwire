from pathlib import Path

from tripwire.config import COMPANY_TYPES, load_config

ROOT = Path(__file__).resolve().parents[1]


def test_example_config_loads():
    cfg = load_config("example")
    assert cfg.name == "example"
    assert set(cfg.fit.company_types) <= set(COMPANY_TYPES)
    assert cfg.output.attention_budget == 5
    assert cfg.caps.claude_usd <= 0.50
    assert cfg.caps.apollo_people_calls <= 25
    assert cfg.sources.apollo_jobs_fallback is False  # off by default


def test_private_files_are_gitignored():
    ignore = (ROOT / ".gitignore").read_text()
    assert "config/*.yaml" in ignore and "!config/example.yaml" in ignore
    assert "data/exports/" in ignore and "data/labels/" in ignore
    assert ".env" in ignore
