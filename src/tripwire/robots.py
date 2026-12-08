"""robots.txt checks. Every non-SEC request goes through `Robots.allowed(url)` first.

Python's built-in `urllib.robotparser` ignores `*` wildcards and applies the FIRST matching
rule, so it gets real files wrong. For example UKG's file says `Disallow: /` then
`Allow: */JobBoard/`; the stdlib parser blocks the job board the file explicitly allows.
This follows RFC 9309 instead: `*` and `$` wildcards, the longest matching rule wins,
and Allow wins a tie.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from urllib.parse import unquote, urlparse

from tripwire.http import HttpClient

AGENT = "tripwire"


@dataclass
class RuleSet:
    rules: list[tuple[bool, str, re.Pattern]] = field(default_factory=list)  # (allow, raw, regex)

    def allowed(self, path: str) -> bool:
        if path.endswith("/robots.txt"):
            return True
        best: tuple[int, bool] | None = None  # (length of matching rule, allow?)
        for allow, raw, rx in self.rules:
            if rx.match(path):
                cand = (len(raw), allow)
                if best is None or cand[0] > best[0] or (cand[0] == best[0] and allow):
                    best = cand
        return True if best is None else best[1]


def _rule_regex(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.compile(rx + ("$" if anchored else ""))


def parse_robots(text: str, agent: str = AGENT) -> tuple[RuleSet, list[str]]:
    """Returns (rules that apply to `agent`, sitemap URLs)."""
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    sitemaps: list[str] = []
    current: tuple[list[str], list[tuple[bool, str]]] | None = None
    last_was_agent = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if current is None or not last_was_agent:
                current = ([], [])
                groups.append(current)
            current[0].append(value.lower())
            last_was_agent = True
            continue
        last_was_agent = False
        if key == "sitemap":
            sitemaps.append(value)
        elif key in ("allow", "disallow") and current is not None and value:
            current[1].append((key == "allow", value))
    # The most specific group wins: one naming our agent, else the "*" group.
    ours = [g for g in groups if any(a != "*" and a in agent.lower() for a in g[0])]
    chosen = ours or [g for g in groups if "*" in g[0]]
    rules = RuleSet()
    for _, group_rules in chosen:
        for allow, pattern in group_rules:
            rules.rules.append((allow, pattern, _rule_regex(pattern)))
    return rules, sitemaps


class Robots:
    def __init__(self, http: HttpClient) -> None:
        self.http = http
        self._rules: dict[str, RuleSet] = {}
        self._sitemaps: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def _load(self, base: str) -> RuleSet:
        with self._lock:
            if base in self._rules:
                return self._rules[base]
        text = ""
        try:
            r = self.http.get(base + "/robots.txt", source="robots", ttl_hours=24 * 7)
            # A missing robots.txt (404) means everything is allowed.
            if r.status == 200 and "<html" not in r.text[:500].lower():
                text = r.text
        except Exception:
            text = ""
        rules, sitemaps = parse_robots(text)
        with self._lock:
            self._rules[base] = rules
            self._sitemaps[base] = sitemaps
        return rules

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        path = unquote(p.path or "/") + (f"?{p.query}" if p.query else "")
        return self._load(f"{p.scheme}://{p.netloc}").allowed(path)

    def sitemaps(self, base: str) -> list[str]:
        self._load(base)
        return self._sitemaps.get(base, [])
