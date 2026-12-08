"""Stage 7 delivery: Slack limits, no names in shared payloads, email only to yourself,
HubSpot companies / notes / tasks only, Instantly CSV with no emails. No network."""

import csv
import dataclasses
from datetime import date

import pytest

from tripwire.backtest import wilson
from tripwire.delivery import email_digest, hubspot, instantly, slack
from tripwire.delivery.payload import Card, Digest, SignalLine


def card(**kw):
    base = dict(rank=3, firm="Acme Harbor", display_score=88, tier="A", change="up 4",
                why_now="Hiring 3 relevant roles, led by Data Engineer.", breakdown="88.0 = fit 10 + ...",
                signals=[SignalLine("Hiring", "Data Engineer", "", "Dallas", "2026-12-01", "https://e.com/1", 30.0)],
                more_signals=0, buyer_title="Chief Operating Officer", opener="Acme Harbor is hiring.",
                follow_up="", send_window="Tue-Thu 8-10am CT", domain="acme.example")  # fmt: skip
    base.update(kw)
    return Card(**base)


def digest(n_top=10, cards=1):
    top = [(i, f"Firm {i}", 90 - i, "A", "x" * 400) for i in range(1, n_top + 1)]
    return Digest("example", date(2026, 12, 8), top, {"A": 5, "B": 19, "C": 194}, {"Hiring": 31},
                  [("Firm 1", "Hiring", "Data Engineer")], [("Firm 2", 9, 4)], [], ["Firm 3"],
                  [("Abroad Co", 53, "All non-US.")], [card() for _ in range(cards)])  # fmt: skip


def test_slack_digest_stays_inside_block_kit_limits():
    blocks = slack.digest_blocks(digest(n_top=10))
    assert len(blocks) <= slack.MAX_BLOCKS
    for b in blocks:
        text = (b.get("text") or {}).get("text", "")
        assert len(text) <= slack.MAX_TEXT
    text = slack.render(digest())
    assert "NON-US WATCHLIST" in text and "Firm 2 up from #9 to #4" in text


def test_shared_payloads_never_carry_a_persons_name():
    fields = {f.name for f in dataclasses.fields(Card)}
    assert "buyer_name" not in fields and "name" not in fields
    lines = "\n".join(slack.card_lines(card()))
    assert "Buyer: Chief Operating Officer (name in the private export)" in lines


def test_email_digest_only_goes_to_your_own_address():
    assert email_digest.check_recipient("me@example.org", "Me@Example.org") == "me@example.org"
    for to in ("someone@else.com", "me@example.org, boss@example.org", ""):
        with pytest.raises(email_digest.NotOwnAddress):
            email_digest.check_recipient("me@example.org", to)
    with pytest.raises(email_digest.NotOwnAddress):
        email_digest.send(
            "s", "b", "me@example.org", "pw", "client@firm.com"
        )  # refused, no connect


def test_hubspot_plan_is_companies_notes_tasks_only():
    calls = hubspot.plan(card())
    assert [p for _, p, _ in calls] == ["companies/search", "companies", "notes", "tasks"]
    assert not any("contact" in p or "email" in p for _, p, _ in calls)
    task = calls[3][2]["properties"]
    assert (
        "Acme Harbor is hiring." in task["hs_task_body"] and task["hs_task_status"] == "NOT_STARTED"
    )


def test_instantly_csv_never_holds_an_email(tmp_path):
    src = tmp_path / "accounts.csv"
    cols = ["section", "company", "score", "hook", "hook_source_link", "buyer_name", "buyer_title",
            "verified_employer", "opener_best", "follow_up_day5", "send_window"]  # fmt: skip
    with src.open("w", newline="", encoding="utf-8-sig") as f:  # as the export writes it
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerow(
            dict(
                zip(
                    cols,
                    ["top", "Acme", "88", "h", "u", "Pat Doe", "COO", "Y", "Hi.", "", "w"],
                    strict=True,
                )
            )
        )
        w.writerow(
            dict(
                zip(
                    cols,
                    [
                        "non_us_watchlist",
                        "Abroad",
                        "53",
                        "",
                        "",
                        "Sam Roe",
                        "CIO",
                        "Y",
                        "Hi.",
                        "",
                        "",
                    ],
                    strict=True,
                )
            )
        )
        w.writerow(
            dict(zip(cols, ["top", "NoBuyer", "40", "", "", "", "", "N", "", "", ""], strict=True))
        )
    out, n = instantly.write("example", src, tmp_path)
    rows = list(csv.DictReader(out.open(encoding="utf-8-sig")))
    assert n == 1 and rows[0]["email"] == "" and rows[0]["first_name"] == "Pat"


def test_wilson_interval():
    lo, hi = wilson(12, 25)
    assert 0.29 < lo < 0.31 and 0.66 < hi < 0.68
    assert wilson(0, 0) == (0.0, 0.0)
