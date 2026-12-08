"""Small text fixes for anything a person reads: clean UTF-8 (clean_text), locations as "City" or "City, ST", and job titles
that arrive in ALL CAPS in title case (acronyms kept)."""

from __future__ import annotations

import re

from tripwire.geo import STATES

_REGION = re.compile(
    r"^(united states( of america)?|usa|us|u\.s\.|northern america|north america|americas)$", re.I
)
_STATE_BY_NAME = {k.lower(): v for k, v in STATES.items()}
_CODES = set(STATES.values())
_SMALL = {"and", "of", "the", "for", "to", "in", "at", "on", "a", "an"}
ACRONYMS = {"ai", "it", "vp", "svp", "evp", "cfo", "coo", "cio", "cto", "ceo", "reo", "lihtc",
            "us", "hr", "fp&a", "ir", "ml", "bi", "gis", "hvac", "cmbs", "reit", "nyc", "ii", "iii"}  # fmt: skip


def short_location(loc: str | None) -> str:
    """'Tonawanda, New York, United States, Northern America' -> 'Tonawanda, NY';
    'Los Angeles, California' -> 'Los Angeles, CA'; 'NYC, Midtown' -> 'NYC'."""
    parts = [p.strip() for p in re.split(r",|\s+-+\s+", loc or "") if p.strip()]
    parts = [p for p in parts if not _REGION.match(p)]
    if not parts:
        return ""
    # the part just before the state is the city ("..., Beverly Hills, CA 90212, USA")
    for k, p in enumerate(parts):
        m = re.fullmatch(r"([A-Za-z]{2})(?:\s+\d{5}(?:-\d{4})?)?", p)
        code = _STATE_BY_NAME.get(p.lower()) or (
            m.group(1).upper() if m and m.group(1).upper() in _CODES else None
        )
        if code:
            return f"{parts[k - 1]}, {code}" if k > 0 else code
    return parts[0]


def nice_title(title: str) -> str:
    """'ACQUISITIONS & DEVELOPMENT MANAGER, MULTIFAMILY' -> 'Acquisitions & Development Manager,
    Multifamily'. Titles that are not all caps are left alone."""
    letters = [c for c in title if c.isalpha()]
    if not letters or not all(c.isupper() for c in letters):
        return title

    def word(w: str, first: bool) -> str:
        core = w.strip(",.;:()").lower()
        if core in ACRONYMS:
            return w.upper()
        if core in _SMALL and not first:
            return w.lower()
        return w[:1].upper() + w[1:].lower()

    return " ".join(word(w, i == 0) for i, w in enumerate(title.split()))


_STATE_NAMES = "|".join(sorted((re.escape(k) for k in STATES), key=len, reverse=True))
# "Cypress, Texas" -> "Cypress, TX"; a list of states ("Florida, Georgia") is left alone
_CITY_STATE = re.compile(
    rf"\b((?:[A-Z][\w.'-]*\s)*[A-Z][\w.'-]*), ({_STATE_NAMES})\b(?:,? (?:US|USA|United States)\b)?"
)
_CITY_CODE_US = re.compile(r"\b([A-Z][\w.'-]*, [A-Z]{2}), (?:US|USA|United States)\b")


def short_states(text: str) -> str:
    """Write places in running text as "City, ST"."""

    def fix(m: re.Match) -> str:
        city, state = m.group(1), m.group(2)
        if (city in STATES or city.split()[-1] in STATES) and city != state:
            return m.group(0)  # a list of states, not a city
        return f"{city}, {STATES[state]}"

    return _CITY_CODE_US.sub(r"\1", _CITY_STATE.sub(fix, text or ""))


def long_place(text: str) -> str | None:
    """The first "City, State name" (or "City, ST, US") in a draft, if any."""
    fixed = short_states(text)
    if fixed == text:
        return None
    for a, b in zip(text.split(), fixed.split(), strict=False):
        if a != b:
            return a
    return "place"


# UTF-8 read as Mac Roman ("¬£" for "£", "¬†" for a non-breaking space) or Windows-1252
# ("Â£", "â€™"): what Excel does with a CSV that has no byte-order mark.
_MOJIBAKE = re.compile("[\u00ac\u00c2\u00c3\u00e2][\u0080-\u2122]")
_ODD_SPACES = re.compile("[\u00a0\u2007\u202f\u2009]")
_INVISIBLE = re.compile("[\u200b\u200c\u200d\ufeff]")


def clean_text(s: str) -> str:
    """Undo mojibake, turn non-breaking and thin spaces into plain spaces, drop invisible ones."""
    if not s:
        return s
    if _MOJIBAKE.search(s):
        for enc in ("mac_roman", "cp1252"):
            try:
                fixed = s.encode(enc).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            if not _MOJIBAKE.search(fixed):
                s = fixed
                break
    return _INVISIBLE.sub("", _ODD_SPACES.sub(" ", s))
