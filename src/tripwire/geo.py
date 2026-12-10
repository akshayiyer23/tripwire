"""Where a signal happened (US / non-US / unknown) and when to send, from text we already have.

A word list, not a model: the answer has to be explainable ("Amsterdam" -> non-US). The first
text that names a place decides; if it names a US place at all, the signal counts as US
("North American platform", "New York and London"). Nothing named -> unknown.
"""

from __future__ import annotations

import re

US = "US"
NON_US = "non-US"
UNKNOWN = "unknown"

STATES = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA",
    "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE", "Florida": "FL", "Georgia": "GA",
    "Hawaii": "HI", "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA",
    "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD",
    "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN", "Mississippi": "MS",
    "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV", "New Hampshire": "NH",
    "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
    "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
    "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN",
    "Texas": "TX", "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA",
    "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY", "District of Columbia": "DC",
}  # fmt: skip

US_PLACES = [
    "United States", "USA", "U.S.", "US-based", "nationwide", "North America", "North American",
    "NYC", "Manhattan", "Brooklyn", "Midtown", "Los Angeles", "San Francisco", "Bay Area",
    "Silicon Valley", "Chicago", "Houston", "Dallas", "Austin", "San Antonio", "Atlanta", "Miami",
    "Boston", "Seattle", "Denver", "Phoenix", "Philadelphia", "Conshohocken", "Charlotte",
    "Nashville", "Orlando", "Tampa", "San Diego", "Las Vegas", "Minneapolis", "Detroit",
    "Baltimore", "Bethesda", "Pittsburgh", "Salt Lake City", "Raleigh", "Portland", "St. Louis",
    "Kansas City", "Indianapolis", "Columbus", "Cincinnati", "Cleveland", "Newport Beach",
    "Irvine", "Santa Monica", "Greenwich", "Stamford", "Scottsdale", "Sun Belt", "Midwest",
    "DC", "Washington, D.C.",
]  # fmt: skip

NON_US_PLACES = [
    "Canada", "Canadian", "Ontario", "British Columbia", "Quebec", "Alberta", "Toronto", "Vancouver", "Montreal", "Calgary", "Mexico", "Brazil",
    "São Paulo", "Sao Paulo", "Europe", "European", "EMEA", "United Kingdom", "UK", "U.K.",
    "Britain", "British", "England", "London", "Manchester", "Ireland", "Dublin", "France",
    "Paris", "Germany", "German", "Berlin", "Frankfurt", "Munich", "Hamburg", "Netherlands",
    "Dutch", "Amsterdam", "Rotterdam", "Belgium", "Brussels", "Spain", "Madrid", "Barcelona",
    "Italy", "Milan", "Rome", "Poland", "Warsaw", "Sweden", "Stockholm", "Denmark", "Copenhagen",
    "Norway", "Oslo", "Finland", "Helsinki", "Switzerland", "Zurich", "Geneva", "Luxembourg",
    "Austria", "Vienna", "Portugal", "Lisbon", "Czech", "Prague", "Asia", "APAC", "Asia Pacific",
    "Japan", "Tokyo", "China", "Shanghai", "Beijing", "Hong Kong", "Singapore", "Korea",
    "Seoul", "India", "Mumbai", "Australia", "Sydney", "Melbourne", "New Zealand", "Dubai",
    "Saudi", "Israel", "Tel Aviv", "Latin America", "Nordic", "Nordics", "Scandinavia",
    "Scandinavian",
]  # fmt: skip


def _pattern(words: list[str]) -> re.Pattern:
    alts = sorted((re.escape(w) for w in words), key=len, reverse=True)
    return re.compile(r"(?<![\w.])(" + "|".join(alts) + r")(?![\w])")


_US = _pattern(US_PLACES + list(STATES))
_NON_US = _pattern(NON_US_PLACES)
# State codes only where they can't be ordinary words: "Conshohocken-PA", "Austin, TX", "NY 10001".
_STATE_CODE = re.compile(
    r"(?:,\s*|-)(" + "|".join(STATES.values()) + r")(?=\b(?:\s+\d{5})?(?:$|[\s,;)/_-]))"
)
# "New York" is a US place but "New York Life" or "New York Stock Exchange" is not a location.
_NOT_PLACES = re.compile(r"New York (Life|Stock Exchange|Mellon)|Washington (Prime|REIT)", re.I)


def find_place(text: str | None) -> tuple[str, str]:
    """(US | non-US | unknown, the words that decided it)."""
    if not text:
        return UNKNOWN, ""
    t = _NOT_PLACES.sub(" ", re.sub(r"-{2,}", " - ", text))  # Workday: "Remote---USA"
    us = _US.search(t) or _STATE_CODE.search(t)
    if us:
        return US, us.group(1)
    non = _NON_US.search(t)
    if non:
        return NON_US, non.group(1)
    return UNKNOWN, ""


def all_places(text: str) -> list[str]:
    """Every place named in the text, US and non-US."""
    return [m.group(1) for m in _US.finditer(text)] + [m.group(1) for m in _NON_US.finditer(text)]


def geography(*texts: str | None, default: str = UNKNOWN) -> tuple[str, str]:
    """The first text that names a place decides."""
    for t in texts:
        geo, place = find_place(t)
        if geo != UNKNOWN:
            return geo, place
    return default, ""


# -- send time -----------------------------------------------------------------------------

_TZ = {
    "ET": "CT DE FL GA IN KY ME MD MA MI NH NJ NY NC OH PA RI SC VT VA WV DC",
    "CT": "AL AR IL IA KS LA MN MS MO NE ND OK SD TN TX WI",
    "MT": "AZ CO ID MT NM UT WY",
    "PT": "CA NV OR WA",
    "AKT": "AK",
    "HT": "HI",
}
STATE_TZ = {st: tz for tz, states in _TZ.items() for st in states.split()}


def send_window(hq_state: str | None) -> str:
    """Informational only: nothing is ever sent."""
    tz = STATE_TZ.get((hq_state or "").upper())
    if not tz:
        return "Tue-Thu 8-10am local (HQ state not on file)"
    return f"Tue-Thu 8-10am {tz} (HQ {hq_state.upper()})"
