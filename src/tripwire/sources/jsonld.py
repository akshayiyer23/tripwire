"""Waterfall layer 3: schema.org JobPosting markup embedded in a page."""

from __future__ import annotations

import json
import re

from tripwire.models import Posting

_LD = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)


def jobpostings_from_html(html: str, page_url: str) -> list[Posting]:
    out: list[Posting] = []
    for blob in _LD.findall(html):
        try:
            data = json.loads(blob.strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            x = stack.pop()
            if isinstance(x, list):
                stack += x
            elif isinstance(x, dict):
                types = x.get("@type")
                types = types if isinstance(types, list) else [types]
                if "JobPosting" in types and x.get("title"):
                    posted = str(x.get("datePosted") or "")[:10] or None
                    out.append(
                        Posting(str(x["title"]).strip(), x.get("url") or page_url, page_url, posted)
                    )
                stack += [v for v in x.values() if isinstance(v, (list, dict))]
    return out
