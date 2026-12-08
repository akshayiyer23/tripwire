"""Slack: one digest message and one card per new or rising A / B firm (Block Kit, incoming webhook).

Dry run by default: the messages are rendered as text and printed. `--send-slack` posts them to
SLACK_WEBHOOK_URL. Buyer titles only, never names. Slack limits: 50 blocks a message, 3,000
characters a text field; both are enforced here.
"""

from __future__ import annotations

import httpx

from tripwire.delivery.payload import Card, Digest

MAX_BLOCKS = 50
MAX_TEXT = 3000


def _cut(text: str, n: int = MAX_TEXT) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": _cut(text)}}


def digest_lines(d: Digest) -> dict[str, list[str]]:
    """The digest as plain lines per part (shared by Slack and the email digest)."""
    parts: dict[str, list[str]] = {}
    parts["top"] = [f"{r}. {firm}: {score} ({tier}). {why}" for r, firm, score, tier, why in d.top]
    if d.first_run:
        parts["new"] = ["First run: nothing to compare with yet."]
    else:
        new = [f"New signal at {f}: {k}, {h}" for f, k, h in d.new_signals[:12]]
        new += [f"{f} entered the top 25 at #{now}" if was == 0 else f"{f} up from #{was} to #{now}"
                for f, was, now in d.moved_up]  # fmt: skip
        new += [f"{f} down from #{was} to #{now}" for f, was, now in d.moved_down]
        new += [f"{f} is new in tier A" for f in d.new_a]
        parts["new"] = new or ["No changes since yesterday."]
    parts["counts"] = [
        "Tiers: " + ", ".join(f"{t} {d.tier_counts.get(t, 0)}" for t in ("A", "B", "C")),
        "Firms with each signal: "
        + ", ".join(f"{k} {v}" for k, v in sorted(d.signal_counts.items())),
    ]
    if d.watchlist:
        parts["watchlist"] = [f"{f}: {s}. {why}" for f, s, why in d.watchlist]
    if d.discovered:
        parts["discovered"] = [
            f"{f}: {s} ({t}), first seen {seen}. {why or 'No signal yet.'}"
            + (f" {url}" if url else "")
            for f, s, t, why, seen, url in d.discovered
        ]
    return parts


def digest_blocks(d: Digest) -> list[dict]:
    p = digest_lines(d)
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"tripwire: {d.day:%a %b %d}"}},
        _section("*Top 10*\n" + "\n".join(p["top"])),
        _section("*New since yesterday*\n" + "\n".join(p["new"])),
        {"type": "context", "elements": [{"type": "mrkdwn", "text": " | ".join(p["counts"])}]},
    ]
    if "watchlist" in p:
        blocks.append(_section("*Non-US watchlist*\n" + "\n".join(p["watchlist"])))
    if "discovered" in p:
        blocks.append(_section("*New firms discovered*\n" + "\n".join(p["discovered"])))
    return blocks[:MAX_BLOCKS]


def card_lines(c: Card) -> list[str]:
    lines = [
        f"#{c.rank} {c.firm}: {c.display_score} ({c.tier}), {c.change}",
        f"Why it matters: {c.why_now}",
    ]
    for s in c.signals:
        bits = [b for b in (s.amount, s.place, s.date) if b]
        lines.append(f"  {s.kind}: {s.what} ({', '.join(bits)}) <{s.url}> +{s.points}")
    if c.more_signals:
        lines.append(f"  plus {c.more_signals} more")
    lines.append(f"Score: {c.breakdown}")
    if c.buyer_title:
        lines.append(
            f"Buyer: {c.buyer_title} (name in the private export). Send window: {c.send_window}"
        )
    if c.opener:
        lines.append(f"Draft opener: {c.opener}")
    return lines


def card_blocks(c: Card) -> list[dict]:
    lines = card_lines(c)
    blocks = [
        _section(f"*{lines[0]}*"),
        _section(lines[1]),
        _section("\n".join(line.strip() for line in lines[2:] if line.startswith("  "))),
        {"type": "context", "elements": [{"type": "mrkdwn", "text": _cut(c.breakdown, 300)}]},
    ]
    if c.buyer_title or c.opener:
        blocks.append(
            _section("\n".join(line for line in lines if line.startswith(("Buyer", "Draft"))))
        )
    blocks.append({"type": "divider"})
    return blocks[:MAX_BLOCKS]


def render(d: Digest) -> str:
    """The text a person would read, for the dry run."""
    p = digest_lines(d)
    out = [f"tripwire digest, {d.day:%A %B %d}", "", "TOP 10", *p["top"], "", "NEW SINCE YESTERDAY",
           *p["new"], "", *p["counts"]]  # fmt: skip
    if "watchlist" in p:
        out += ["", "NON-US WATCHLIST", *p["watchlist"]]
    if "discovered" in p:
        out += ["", "NEW FIRMS DISCOVERED", *p["discovered"]]
    return "\n".join(out)


def send(webhook: str, blocks: list[dict], fallback: str) -> int:
    r = httpx.post(webhook, json={"text": _cut(fallback, 300), "blocks": blocks}, timeout=20)
    r.raise_for_status()
    return r.status_code
