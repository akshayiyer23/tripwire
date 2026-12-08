"""Fit = does this company match the ICP? Type and size only; it never decays.

fit_score = type_match x size_match
  type_match: 0 if overridden 'poor' or its 10-K business focus is excluded (e.g. residential
              mortgage REITs), 1 if overridden 'good' or company_type is in the config, else 0
  size_match: 1 if employees is inside the range, 0 if outside, 0.5 if unknown (never guessed)
dbt computes the same rule in gold.account_fit; tests/test_scoring.py checks they agree.
"""

from __future__ import annotations

from tripwire.config import Config, normalize_name
from tripwire.models import Company


def resolve_override(c: Company, overrides: dict[str, str]) -> str | None:
    """Overrides are keyed by ticker or by company name (matched loosely)."""
    for key, value in overrides.items():
        if c.ticker and key.upper() == c.ticker.upper():
            return value
        if normalize_name(key) == normalize_name(c.name):
            return value
    return None


def type_match(c: Company, cfg: Config) -> float:
    if c.fit_override == "poor":
        return 0.0
    if c.fit_override == "good":
        return 1.0
    if c.business_focus and c.business_focus in cfg.fit.exclude_business_focus:
        return 0.0
    return 1.0 if c.company_type in cfg.fit.company_types else 0.0


def size_match(c: Company, cfg: Config) -> float:
    if c.employees is None:
        return 0.5
    return 1.0 if cfg.fit.employees.min <= c.employees <= cfg.fit.employees.max else 0.0


def fit_score(c: Company, cfg: Config) -> float:
    return type_match(c, cfg) * size_match(c, cfg)


def fit_reason(c: Company, cfg: Config) -> str:
    if c.fit_override:
        return f"manual override: {c.fit_override}"
    if c.business_focus and c.business_focus in cfg.fit.exclude_business_focus:
        return f"excluded focus: {c.business_focus}"
    if c.company_type not in cfg.fit.company_types:
        return f"type not in ICP: {c.company_type}"
    if c.employees is None:
        return "size unknown"
    lo, hi = cfg.fit.employees.min, cfg.fit.employees.max
    return f"{c.employees} employees" + ("" if lo <= c.employees <= hi else f" (outside {lo}-{hi})")


def rank_by_fit(companies: list[Company], cfg: Config) -> list[Company]:
    """Best fit first; ties: your seed list before EDGAR, then larger known headcount."""
    return sorted(
        companies,
        key=lambda c: (-fit_score(c, cfg), c.source != "seed", -(c.employees or 0), c.name),
    )
