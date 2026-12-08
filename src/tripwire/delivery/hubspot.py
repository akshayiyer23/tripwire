"""HubSpot free CRM: for each card, find-or-create the company, add a note (why now, signals,
sources) and a follow-up task (the draft opener in the body). Never contacts anyone: companies,
notes and tasks only; no contacts, no emails, no sequences.

Dry run by default: the planned API calls are returned for printing. `--hubspot-live` sends them
with HUBSPOT_TOKEN (a private-app token with crm.objects.companies.read / .write).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from html import escape

import httpx

from tripwire.delivery.payload import Card

API = "https://api.hubapi.com/crm/v3/objects"
NOTE_TO_COMPANY = 190  # HubSpot-defined association type ids
TASK_TO_COMPANY = 192


def plan(c: Card, now: datetime | None = None) -> list[tuple[str, str, dict]]:
    """[(method, path, body)] for one firm. '{company_id}' is filled in after the upsert."""
    now = now or datetime.now(UTC)
    note = "<br>".join(
        [
            f"<b>tripwire: {escape(c.firm)} scored {c.display_score} ({c.tier})</b>",
            escape(c.why_now),
        ]
        + [
            f"{escape(s.kind)}: {escape(s.what)} ({escape(s.date)}) {escape(s.url)}"
            for s in c.signals
        ]
        + [escape(c.breakdown)]
    )
    assoc = lambda t: [{"to": {"id": "{company_id}"}, "types": [  # noqa: E731
        {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": t}]}]  # fmt: skip
    return [
        (
            "POST",
            "companies/search",
            {
                "filterGroups": [
                    {
                        "filters": [
                            {"propertyName": "domain", "operator": "EQ", "value": c.domain or ""}
                        ]
                    }
                ]
            },
        ),  # fmt: skip
        ("POST", "companies", {"properties": {"name": c.firm, "domain": c.domain or ""}}),
        (
            "POST",
            "notes",
            {
                "properties": {"hs_timestamp": now.isoformat(), "hs_note_body": note},
                "associations": assoc(NOTE_TO_COMPANY),
            },
        ),  # fmt: skip
        (
            "POST",
            "tasks",
            {
                "properties": {
                    "hs_timestamp": (now + timedelta(days=1)).isoformat(),
                    "hs_task_subject": f"Review {c.firm} ({c.change})",
                    "hs_task_body": f"Buyer: {c.buyer_title or 'not found yet'}. Draft opener: {c.opener}",
                    "hs_task_status": "NOT_STARTED",
                    "hs_task_priority": "MEDIUM",
                },
                "associations": assoc(TASK_TO_COMPANY),
            },
        ),  # fmt: skip
    ]


def push(c: Card, token: str) -> str:
    """Live: search by domain, create the company if missing, then the note and the task."""
    h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    calls = plan(c)
    with httpx.Client(timeout=20, headers=h) as client:
        found = client.post(f"{API}/{calls[0][1]}", json=calls[0][2]).raise_for_status().json()
        if found.get("results"):
            cid = found["results"][0]["id"]
        else:
            cid = (
                client.post(f"{API}/{calls[1][1]}", json=calls[1][2])
                .raise_for_status()
                .json()["id"]
            )
        for _, path, body in calls[2:]:
            for a in body["associations"]:
                a["to"]["id"] = cid
            client.post(f"{API}/{path}", json=body).raise_for_status()
    return cid
