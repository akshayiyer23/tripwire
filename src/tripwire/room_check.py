"""Checks on the private room's 25 cards, run before the room is published (publish refuses on any
problem). Each card's drafts may only name roles, deals and officers that are in that firm's own
signals, and no question may appear on two cards."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from tripwire.hooks import leader_role
from tripwire.llm.copy import _norm, numbers_in_source, questions_in
from tripwire.textfmt import nice_title

_HIRING_A = re.compile(
    r"\bis hiring (?:an?|two|three|several)\s+(.+?)(?:\s+(?:in|to work|across|for \d)\b|[.,?]|$)"
)

_GLUE = {"for", "of", "the", "and", "a", "an"}


@dataclass
class Card:
    firm: str
    texts: list[str]  # opener, follow-up
    roles: list[str] = field(default_factory=list)  # hiring signal titles
    leaders: list[str] = field(default_factory=list)  # leader signal headlines ("New Interim CFO")
    source: str = ""  # every fact the drafts may use (signal text, research facts, 10-K facts)


def repeated_questions(cards: list[Card]) -> list[str]:
    seen: dict[str, list[str]] = defaultdict(list)
    for c in cards:
        for q in {_norm(q): q for t in c.texts for q in questions_in(t)}.values():
            seen[_norm(q)].append(c.firm)
    return [
        f"question on {len(f)} cards ({', '.join(f)}): '{k}'" for k, f in seen.items() if len(f) > 1
    ]


def card_problems(c: Card) -> list[str]:
    out = []
    # the same words in any order: "Machine Learning engineer" is "Senior Engineer - Machine Learning"
    roles = [set(_norm(nice_title(r)).split()) - _GLUE for r in c.roles]
    text = " ".join(t for t in c.texts if t)
    for m in _HIRING_A.finditer(text):
        named = set(_norm(m.group(1)).split()) - _GLUE
        if not any(named <= r for r in roles):
            out.append(f"names a role that is not in its hiring signals: '{m.group(1)}'")
    missing = numbers_in_source(text, c.source)
    if missing:
        out.append(f"numbers not in its signals: {', '.join(missing)}")
    for h in c.leaders:
        role = leader_role(h)
        interim = role and re.search(r"\binterim\b", h, re.I) and role.lower() in text.lower()
        if interim and not re.search(rf"\binterim\s+{re.escape(role)}", text, re.I):
            out.append(f"the {role} is interim: say so")
    if (
        re.search(r"\buntil (?:that|the) (?:seat|role|position) is filled\b", text, re.I)
        and c.leaders
    ):
        out.append("'until that seat is filled' next to a leader who holds the seat")
    return [f"{c.firm}: {p}" for p in out]


def room_problems(cards: list[Card]) -> list[str]:
    return repeated_questions(cards) + [p for c in cards for p in card_problems(c)]
