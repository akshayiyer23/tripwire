"""Turn HTML into compact readable text that keeps links, using only the standard library."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

# ix:header = the hidden machine-readable block at the top of inline-XBRL SEC filings
SKIP_TAGS = {"script", "style", "noscript", "svg", "head", "template", "iframe", "ix:header"}
BLOCK_TAGS = {
    "p",
    "div",
    "li",
    "tr",
    "br",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "section",
    "article",
    "ul",
    "ol",
    "table",
    "header",
    "footer",
    "nav",
}


class _Extractor(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []  # (absolute url, anchor text)
        self._skip = 0
        self._href: str | None = None
        self._anchor: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                self._href = urljoin(self.base_url, href.strip())
                self._anchor = []
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href:
            text = " ".join("".join(self._anchor).split())
            self.links.append((self._href, text))
            self.parts.append(f" <{self._href}>")
            self._href = None
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._skip:
            return
        self.parts.append(data)
        if self._href is not None:
            self._anchor.append(data)


def html_to_text(html: str, base_url: str) -> tuple[str, list[tuple[str, str]]]:
    """Returns (text with each link written as `anchor text <url>`, [(url, anchor text)])."""
    p = _Extractor(base_url)
    try:
        p.feed(html)
        p.close()
    except Exception:  # malformed HTML: keep whatever was parsed
        pass
    text = "".join(p.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip(), p.links


def norm(s: str) -> str:
    """Loose comparison form: lowercase, letters/digits only, single spaces."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s.lower()).split())
