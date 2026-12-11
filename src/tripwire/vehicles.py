"""Single-asset vehicles: a Form D filed for one property is a deal, not a firm or a fund.

  * a DST (Delaware Statutory Trust, the 1031-exchange wrapper for one property or a small set),
    and the manager / depositor / trustee entities that run one
  * a partnership or LLC named after one property: "Glenville Apartments, L.P."

Discovery rejects them as firms (or maps a DST to its sponsor when the brand is clearly a known
sponsor's 1031 program), and the Form D source words their raise as a single-property offering,
never "a new fund", at half weight.
"""

from __future__ import annotations

import re

# 1031 / DST programs whose sponsor is clear from the brand. Maps the brand to the sponsor's name;
# discovery then treats the vehicle as that sponsor (and drops it if the sponsor is already known).
DST_SPONSORS = {
    "jllx": "LaSalle Investment Management",  # JLL Exchange, LaSalle's DST program
    "cs1031": "Capital Square",
    "bxrex": "Blackstone",  # Blackstone Real Estate Exchange, Blackstone's DST program
}

_DST = re.compile(r"\bD\.?S\.?T\.?\b|\bdelaware statutory trust\b|\bST,?\s+(?:LLC|L\.L\.C\.)", re.I)
_DST_ROLE = re.compile(
    r"\b(?:manager|depositor|trustee|master tenant|leaseco)\b,?\s*(?:LLC|L\.L\.C\.|LP|L\.P\.)?\.?$",
    re.I,
)
_PROPERTY_NOUN = re.compile(
    r"\b(?:apartments?|apartment homes|lofts|flats|residences|plaza|commons|village|towers?|center|"
    r"centre|crossing|station|place|square|landing|ridge|pointe|building|hotel|inn|suites|mall|"
    r"marketplace|shopping center|business park|industrial park|townhomes|cottages|villas|manor)$",
    re.I,
)
_FIRM_WORDS = re.compile(
    r"\b(?:fund|funds|partners|capital|investors|investments?|income|opportunit\w+|holdings|reit|"
    r"properties|portfolio|ventures|group|management|advisors|trust,? inc)\b",
    re.I,
)
_LEGAL_TAIL = re.compile(r"[,\s]+(?:L\.?L\.?C\.?|L\.?P\.?|LTD\.?|INC\.?|CORP\.?)\s*$", re.I)


# "2601 Elliott Ave REIT, LLC": a building, whatever the legal wrapper says
_STREET_ADDRESS = re.compile(
    r"^\d+[a-z]?\s+(?:[NSEW]\.?\s+)?\S+(?:\s+\S+)?\s+"
    r"(?:ave|avenue|st|street|rd|road|blvd|boulevard|dr|drive|ln|lane|way|pkwy|parkway|ct|court|pl|place|hwy|highway|sq|square)\b",
    re.I,
)


def single_asset_reason(name: str) -> str | None:
    """Why a Form D issuer is one property rather than a firm or fund, or None."""
    n = (name or "").strip()
    if _DST.search(n):
        return "a DST (a single-property 1031 vehicle)"
    if _STREET_ADDRESS.match(n):
        return "named after a street address (one property)"
    core = n
    while _LEGAL_TAIL.search(core):
        core = _LEGAL_TAIL.sub("", core).strip()
    if _DST_ROLE.search(core) and not _FIRM_WORDS.search(core):
        return "the manager entity of one property's offering"
    if _PROPERTY_NOUN.search(core) and not _FIRM_WORDS.search(core):
        return "a partnership named after one property"
    return None
