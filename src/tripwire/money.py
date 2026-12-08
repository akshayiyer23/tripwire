"""Dollar amounts in plain text: '$1.03 billion', '$205.3MM', '$48,000,000', '$95M', '$2.34B'."""

from __future__ import annotations

import re

_AMOUNT = re.compile(r"[$£€]\s?([\d][\d,]*(?:\.\d+)?)\s*(billion|million|bn|mm|m|b|k)?\b", re.I)
_SCALE = {"billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "mm": 1e6, "m": 1e6, "k": 1e3}

REDEPLOY_MIN_USD = 100_000_000  # sales / financings at least this big count as capital to redeploy


def largest_amount(*texts: str | None) -> float:
    """The largest amount named in the texts (0 if none). Pounds and euros count at face value."""
    best = 0.0
    for t in texts:
        for num, unit in _AMOUNT.findall(t or ""):
            try:
                n = float(num.replace(",", ""))
            except ValueError:
                continue
            best = max(best, n * _SCALE.get((unit or "").lower(), 1.0))
    return best


def first_amount(*texts: str | None) -> float:
    """The first amount named ("raised another $168.1M ... ($417.0M so far)" -> 168.1M)."""
    for t in texts:
        for num, unit in _AMOUNT.findall(t or ""):
            try:
                return float(num.replace(",", "")) * _SCALE.get((unit or "").lower(), 1.0)
            except ValueError:
                continue
    return 0.0


def fmt(n: float) -> str:
    return f"${n / 1e9:.2f}B" if n >= 1e9 else f"${n / 1e6:.0f}M"
