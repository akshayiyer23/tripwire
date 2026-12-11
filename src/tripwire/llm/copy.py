"""Opener and follow-up drafts: Haiku writes, code checks, a Haiku judge grades. Drafts only.

Per buyer:
  1. Up to 3 versions: A leads with the deal / fund fact, B with the buyer's own new role or start
     date, C with the hiring post. A version whose fact doesn't exist for this buyer is skipped.
  2. Code checks every version (rules below). A version that fails a check is out.
  3. The judge scores the rest 1-5 on four criteria and must quote the phrase behind each score.
  4. Best version wins if it averages 4+ with nothing below 3 ("first_pass"). Otherwise one rewrite with the
     judge's notes ("rewrite"); if that also falls short, a plain template built from the hook
     and the pain ("template"). The path is logged.
  5. A day-5 follow-up that adds one fact the opener didn't use.

Code checks (an opener fails on any of them):
  * exactly 2 sentences, 25-45 words; sentence 1 starts with the firm or the reader, never "I"/"We"
  * sentence 1 has a concrete detail from the source: a number, a place, an asset type or a date
  * portability: with the firm's name removed, sentence 1 still holds something only this firm
    has (a number, place, date or named thing from its sources). If not, it could be about anyone.
  * every number and every capitalized name is in the source facts
  * banned words and phrases, "not X, it's Y" contrasts, rhetorical setups, colon reveals,
    flattery, feature lists, exclamation marks, em dashes, emoji, links and attachments
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel

from tripwire.config import normalize_name
from tripwire.geo import all_places
from tripwire.llm.client import LLM, LLMError
from tripwire.textfmt import long_place

# -- shared fact checks -------------------------------------------------------------------

_NUM = re.compile(r"\d[\d,.]*")


def _words(text: str) -> list[str]:
    return text.split()


_CAPS = re.compile(r"\b[A-Z][a-zA-Z0-9&'./-]*(?:\s+[A-Z][a-zA-Z0-9&'./-]*)*")
MONTHS = _words(
    "January February March April May June July August September October November December "
    "Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec"
)
# Capitalized words that are fine anywhere: sentence starters, role words, common acronyms.
_ALLOWED_CAPS = {
    *_words(
        "The A An It Its This That These With After Following New In On Since As And Recent "
        "Recently Form SEC Item Is Are Does Do Did Would Worth Has Have How When What Which Your "
        "You Any Most More Each Every If Or But So For To Of At By From Who IC US U.S. USA "
        "Head Chief Officer Financial Operating Investment Investments Information Technology Data "
        "Acquisitions Acquisition Asset Management Portfolio Investor Relations Director Managing "
        "Senior Vice President Executive Analyst Associate Engineer Lead Principal Partner "
        "CFO COO CIO CTO EVP SVP MD Real Estate REIT Fund "
        # ordinary words that start a sentence
        "Saw Also Plus Separately Meanwhile One Another Two Three Curious Looks Seems Sounds "
        "Running Closing Adding Hiring Taking Stepping Bringing Growing Usually Often "
        "Deal Deals Manual Reporting Underwriting Capital Work Teams Then There Still Just Now "
        "Fresh Deploying Early Settling Opening Roles Every Hiring"
    ),
    *MONTHS,
}


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s.lower()).split())


def numbers_in_source(text: str, source: str) -> list[str]:
    """Numbers in `text` that are NOT in `source` (empty list = fine)."""
    src = source.replace(",", "")
    return [n for n in _NUM.findall(text) if n.replace(",", "").rstrip(".") not in src]


def _cap_words(phrase: str) -> list[str]:
    """Capitalized words of a phrase that need a source: 'Hines-backed Relog's' -> ['Hines', 'Relog']."""
    words = [re.sub(r"['\u2019]s$", "", w.strip(".,;")) for w in re.split(r"[\s/-]+", phrase)]
    return [w for w in words if w and w[0].isupper() and w not in _ALLOWED_CAPS]


def facts_supported(sentence: str, source: str, company: str) -> tuple[bool, list[str]]:
    """Every number and capitalized name must be in the source (or the company name)."""
    problems = []
    if numbers_in_source(sentence, source):
        problems.append("number not in source")
    src = _norm(source + " " + company)
    src_words = set(src.split())
    # A sentence's first word is capitalized by grammar, not because it's a name ("Pulling
    # numbers by hand..."): drop it from the check. The rest of the phrase is still checked.
    phrases = []
    for sent in sentences(sentence):
        for m in _CAPS.finditer(sent):
            phrase = m.group(0)
            if m.start() == 0:
                first, _, rest = phrase.partition(" ")
                # ...unless that first word is a place: "Kentucky land" still needs a source.
                phrase = phrase if all_places(first) else rest
            phrases.append(phrase)
    for phrase in phrases:
        words = _cap_words(phrase)
        if not words or _norm(" ".join(words)) in src:
            continue
        missing = [w for w in words if not set(_norm(w).split()) <= src_words]
        if missing:
            problems.append(f"'{' '.join(missing)}' not in source")
    if "\u2014" in sentence:
        problems.append("em dash")
    return not problems, problems


def sentences(text: str) -> list[str]:
    protected = re.sub(
        r"\b(U\.S\.|L\.P\.|L\.L\.C\.|St\.|Inc\.|Corp\.|Co\.|Ltd\.|No\.|vs\.|[A-Z]\.(?= [A-Z]))"
        r"(?= [a-z$])?",
        lambda m: m.group().replace(".", "\x00"),
        text,
    )
    parts = [p.replace("\x00", ".") for p in re.split(r"(?<=[.?!])\s+", protected.strip()) if p]
    return parts


def sentence_count(text: str) -> int:
    return len(sentences(text))


def word_count(text: str) -> int:
    return len(re.findall(r"[\w$][\w$.,%'/&-]*", text))


# -- style rules -----------------------------------------------------------------------------

BANNED = [
    "delve", "leverage", "utilize", "streamline", "robust", "cutting-edge", "game changer",
    "game-changer", "game-changing", "transformative", "elevate", "empower", "supercharge",
    "harness", "seamless", "revolutionize", "unlock", "synergy", "AI platform", "solution",
    "help your team", "keep pace", "excited", "reach out", "touch base", "quick call", "hop on",
    "would love to", "I noticed", "I came across", "hope this finds you", "just following up",
    "circling back",
]  # fmt: skip
# A follow-up states facts; it doesn't explain them ("meant to ease underwriting").
_GUESSES_WHY = re.compile(
    r"\b(meant to|aimed at|designed to|intended to|in order to|to ease|suggests?|signals?"
    r"|probably|likely|must be|a sign|points? to|hints?|indicat\w*|shows that|ties? (?:in|back )?to|tied to)\b",
    re.I,
)
# Openers state the fact, then ask: no reading of motives into it.
_OPENER_GUESS = re.compile(
    r"\b(points? to|tends? to|tended to|often means?|usually means?|suggests?|signals? that"
    r"|indicat\w*|hints?|hinting)\b",
    re.I,
)
_PRESUMES_REPLY = re.compile(
    r"\b(you mentioned|as you said|you said|per your|you told|our (last )?(chat|call|conversation))\b",
    re.I,
)
BANNED_STARTS = ["just following up", "circling back", "bumping this", "any thoughts"]
_FLATTERY = re.compile(
    r"\b(impressive|congrats|congratulations|kudos|amazing|incredible|great work|love what)\b", re.I
)
_RHETORICAL = re.compile(r"\b(what if|think about it|imagine|ever wonder|picture this)\b", re.I)
_CONTRAST = re.compile(
    r"\b(not|isn't|wasn't|aren't)\b[^.?!]{0,80}?[,;]\s*(it's|it is|but|they're|it was)\b", re.I
)
_EMOJI = re.compile("[\U0001f000-\U0001faff☀-➿️]")
_LIST3 = re.compile(r"\b\w+(?:[ -]\w+){0,3}, \w+(?:[ -]\w+){0,3},? (?:and|or) \w+", re.I)
# Filing names mean nothing to a reader: say what happened instead ("raised another $168.1M").
_JARGON = re.compile(r"\bForm D\b|\b8-K\b|\b10-K\b|\bSEC filing", re.I)
_LINKS = re.compile(r"https?://|www\.|@|\b(attached|attachment|deck|link)\b", re.I)
_BAD_FIRST = {"i", "i'm", "i've", "i'd", "we", "we're", "we've", "our", "my", "just", "hope"}
ASSET_WORDS = re.compile(
    r"\b(logistics|industrial|warehouse|multifamily|apartments?|office|retail|shopping|storage|"
    r"self storage|data centers?|life science|lab|hotels?|hospitality|healthcare|senior housing|"
    r"medical|net lease|student housing|single-family|housing|land|credit|debt|loans?|cmbs|"
    r"towers?|billboards?|outdoor advertising|infrastructure)\b",
    re.I,
)


def banned_hits(text: str) -> list[str]:
    low = text.lower()
    return [
        b for b in BANNED if re.search(r"(?<![\w-])" + re.escape(b.lower()) + r"(?![\w-])", low)
    ]


def style_problems(text: str, *, sentence2: str | None = None) -> list[str]:
    p = [f"banned: '{b}'" for b in banned_hits(text)]
    if "\u2014" in text or re.search(r"\s[\u2013-]\s", text):
        p.append("em dash")
    if "!" in text:
        p.append("exclamation mark")
    if _EMOJI.search(text):
        p.append("emoji")
    if re.search(r"(?<!\d):(?!\d)", text):
        p.append("colon reveal")
    if _FLATTERY.search(text):
        p.append("flattery")
    if _RHETORICAL.search(text):
        p.append("rhetorical setup")
    if _CONTRAST.search(text):
        p.append("'not X, it's Y' contrast")
    if _LINKS.search(text):
        p.append("link or attachment")
    if _JARGON.search(text):
        p.append("filing jargon")
    if sentence2 is not None and _LIST3.search(sentence2):
        p.append("feature list")
    return p


# -- firm-specific checks ---------------------------------------------------------------------

_LEGAL = re.compile(r",?\s+\b(inc|incorporated|corp|corporation|co|llc|l\.?p|ltd|plc)\b\.?$", re.I)


def display_name(company: str) -> str:
    """'SIMON PROPERTY GROUP INC.' -> 'Simon Property Group'."""
    name = company.strip()
    while _LEGAL.search(name):
        name = _LEGAL.sub("", name).strip().rstrip(",")
    if name.upper() in _FULL_NAMES:
        return _FULL_NAMES[name.upper()]
    if name.isupper():
        name = " ".join(_word_case(w) for w in name.split())
    return name


# Names whose punctuation an SEC name drops ("ALEXANDERS INC", "MID AMERICA ..."): no casing rule
# can put a hyphen or an apostrophe back.
_FULL_NAMES = {
    "MID AMERICA APARTMENT COMMUNITIES": "Mid-America Apartment Communities (MAA)",
    "ALEXANDERS": "Alexander's",
}


# Acronyms an all-caps SEC name may hold that the no-vowel rule can't spot (it has a vowel).
_NAME_ACRONYMS = {"AMH", "EPR", "CBRE", "REIT", "REITS", "DPEG", "BSR", "IIP", "ESRT", "GEO", "ACRE",
                  "USA", "US", "LLC", "LP", "II", "III", "IV", "VI", "VII", "VIII", "IX", "JBG", "SL", "NNN"}  # fmt: skip


_SHORT_WORDS = {"the", "and", "of", "for", "sun", "one", "two", "new", "oak", "bay", "sky", "red", "air",
                "sea", "far", "big", "top", "key", "ark", "elm", "ivy", "gem", "ace", "all", "art", "go",
                "us", "at", "by", "in", "on", "to", "co", "inc", "net", "lab", "pac", "via", "mid"}  # fmt: skip


# Brands with a capital inside the word; an all-caps SEC name can't show it.
_INNER_CAPS = {"NEXPOINT": "NexPoint", "INVENTRUST": "InvenTrust", "CUBESMART": "CubeSmart",
               "EASTGROUP": "EastGroup", "LXP": "LXP", "BRIGHTSPIRE": "BrightSpire",
               "MACERICH": "Macerich", "REXFORD": "Rexford", "PROLOGIS": "Prologis",
               "NETSTREIT": "NETSTREIT", "SMARTSTOP": "SmartStop", "INPOINT": "InPoint"}  # fmt: skip


def _word_case(w: str) -> str:
    """One word of an all-caps name: 'JLLX' and 'BXP' stay (no vowels: an acronym), 'S2' stays,
    'SIMON' -> 'Simon', "MACERICH'S" -> "Macerich's"."""
    core = re.sub(r"[^A-Za-z0-9]", "", w)
    if core.upper() in _INNER_CAPS:  # "NEXPOINT" -> "NexPoint"
        return w.upper().replace(core.upper(), _INNER_CAPS[core.upper()])
    if core.upper() in _NAME_ACRONYMS or any(ch.isdigit() for ch in core):
        return w
    if len(core) >= 2 and not re.search(r"[AEIOUY]", core):
        return w
    if 2 <= len(core) <= 3 and core.lower() not in _SHORT_WORDS:  # "UDR", "AMH", "IRT"
        return w
    return w.title().replace("'S", "'s")


def firm_variants(company: str) -> list[str]:
    """Ways a draft may name the firm: 'Crown Castle Inc.', 'Crown Castle', 'Crown'."""
    disp = display_name(company)
    out = {disp, company, normalize_name(company).title()}
    first = disp.split()[0] if disp.split() else ""
    if len(first) >= 3 and first.lower() not in {
        "the",
        "american",
        "national",
        "first",
        "global",
        "one",
    }:
        out.add(first)
    return sorted((v for v in out if v), key=len, reverse=True)


def strip_firm(text: str, company: str) -> str:
    """The text with the firm's name gone, including partial names ('Acme Harbor')."""
    for v in firm_variants(company):
        text = re.sub(r"\b" + re.escape(v) + r"(?:'s)?\b", " ", text, flags=re.I)
    for word in display_name(company).split():
        if len(word) >= 3:
            text = re.sub(r"\b" + re.escape(word) + r"(?:'s)?\b", " ", text)
    return text


def mentions_firm(text: str, company: str) -> bool:
    return any(re.search(r"\b" + re.escape(v) + r"\b", text, re.I) for v in firm_variants(company))


def specific_tokens(text: str, source: str) -> list[str]:
    """Things only this firm's sources have: numbers, places, dates and named things that appear
    in the source. Role words ('Senior Analyst') and asset types alone don't count."""
    src = _norm(source)
    toks = [
        n for n in _NUM.findall(text) if n.replace(",", "").rstrip(".") in source.replace(",", "")
    ]
    toks += [p for p in all_places(text) if _norm(p) in src]
    toks += [m for m in MONTHS if re.search(rf"\b{m}\b", text) and m.lower() in src]
    src_words = set(src.split())
    for phrase in _CAPS.findall(text):
        words = _cap_words(phrase)
        if words and all(set(_norm(w).split()) <= src_words for w in words):
            toks.append(" ".join(words))
    return toks


def has_concrete_detail(sentence: str, source: str) -> bool:
    return bool(specific_tokens(sentence, source) or ASSET_WORDS.search(sentence))


def _words_norm(text: str) -> list[str]:
    return _norm(text).split()


_FILLER = set(
    _words(
        "a an the and or so is are was be to of for on in at by as with that this it its your you "
        "they their we our same yet already right now still just very really"
    )
)


def shared_phrase(a: str, b: str, n: int = 5, min_content: int = 0) -> str | None:
    """The first run of n words that appears in both texts, if any. With `min_content`, a run
    counts only if at least that many of its words aren't filler ("the same people so is")."""
    wb = _words_norm(b)
    grams = {tuple(wb[i : i + n]) for i in range(len(wb) - n + 1)}
    wa = _words_norm(a)
    for i in range(len(wa) - n + 1):
        gram = tuple(wa[i : i + n])
        if gram in grams and sum(w not in _FILLER for w in gram) >= min_content:
            return " ".join(gram)
    return None


_USUALLY = re.compile(r"\busually means?\b", re.I)


# "IC memos" is fine for a firm with an investment committee, but it reads as a template when
# every opener says it: at most MAX_IC_PER_RUN openers a run, and never for a small sponsor.
_IC = re.compile(r"\bIC\b|investment committee|investment memos?", re.I)
MAX_IC_PER_RUN = 2


@dataclass
class Ledger:
    """Sentence 2s already used in this run. No two openers may share a 5-word run in sentence 2,
    and "usually means" may appear only once."""

    second_sentences: list[str] = field(default_factory=list)
    questions: set[str] = field(default_factory=set)  # every question asked so far, normalized

    def problems(self, s2: str) -> list[str]:
        out = []
        if _norm(s2) in self.questions:
            out.append("this question is already used for another firm")
        if (
            _IC.search(s2)
            and sum(bool(_IC.search(x)) for x in self.second_sentences) >= MAX_IC_PER_RUN
        ):
            out.append(f"'IC memos' already used in {MAX_IC_PER_RUN} openers this run")
        if _USUALLY.search(s2) and any(_USUALLY.search(x) for x in self.second_sentences):
            out.append("'usually means' already used")
        for prev in self.second_sentences:
            hit = shared_phrase(s2, prev, min_content=3)
            if hit:
                out.append(f"sentence 2 repeats another opener: '{hit}'")
                break
        return out

    def add(self, opener: str) -> None:
        s = sentences(opener)
        if len(s) > 1:
            self.second_sentences.append(s[1])
        self.add_questions(opener)

    def add_questions(self, text: str) -> None:
        self.questions |= {_norm(q) for q in questions_in(text)}


def questions_in(text: str) -> list[str]:
    return [q for q in sentences(text) if q.rstrip().endswith("?")]


@dataclass
class CopyContext:
    company: str  # as in the database
    source: str  # all facts this draft may use (hook facts, signal text, start date)
    ledger: Ledger = field(default_factory=Ledger)  # sentence 2s used by earlier openers
    has_ic: bool = True  # False for a small sponsor: no investment committee to write memos for

    @property
    def display(self) -> str:
        return display_name(self.company)


# Sentence 2 is one neutral question about the pain: it starts as a question. A claim about the
# reader's team first ("Reporting by hand is slowing your ops crew, so is it...") presumes their
# pain; so does a tacked-on "..., and is that stretching you?".
_QUESTION_START = re.compile(
    r"^(?:is|are|was|were|how|what|which|who|where|when|does|do|did|has|have|had|can|could|"
    r"would|will|should|with)\b",
    re.I,
)
_TACKED_ON = re.compile(r",\s+(?:so|and|which)\s+(?:is|are|does|do|has|have|means)\b", re.I)
# "Kennedy Wilson affiliate acquired ..." -> "A Kennedy Wilson affiliate"
_BARE_UNIT = re.compile(
    r"^(?!(?:A|An|The|Its|Their)\s)(?:[A-Z][\w.&'-]*\s){1,5}(?:affiliate|subsidiary|joint venture|partnership|fund|unit|venture)\b"
)


# A yes/no question that names a strain ("Is your team already stretched thin?") leads the
# reader; it stays neutral when it also offers the other answer ("..., or is it under control?").
_YES_NO = re.compile(
    r"^(?:is|are|was|were|does|do|did|has|have|had|can|could|would|will|should)\b", re.I
)
_STRAIN = re.compile(
    r"\b(?:already|stretch\w*|thin|outpac\w*|outrun\w*|pil(?:e|es|ing)\b|heav(?:y|ier)|overwhelm\w*|"
    r"swamp\w*|buried|drown\w*|scrambl\w*|tight|backlog\w*|slow\w*|drain\w*|behind|getting bigger)",
    re.I,
)


def question_problems(s2: str) -> list[str]:
    s2 = s2.strip()
    out = []
    if not s2.endswith("?"):
        out.append("sentence 2 is not a question")
    elif not _QUESTION_START.match(s2) or _TACKED_ON.search(s2):
        out.append("sentence 2 states the pain as fact: ask one neutral question instead")
    elif _YES_NO.match(s2) and _STRAIN.search(s2) and not re.search(r",?\s+or\b", s2):
        out.append("sentence 2 is a leading question: offer the other answer too (', or ...?')")
    return out


def check_opener(text: str, ctx: CopyContext) -> list[str]:
    s = sentences(text)
    problems = []
    if len(s) != 2:
        problems.append(f"{len(s)} sentences, need 2")
    n = word_count(text)
    if not 25 <= n <= 45:
        problems.append(f"{n} words, need 25-45")
    problems += style_problems(text, sentence2=s[1] if len(s) > 1 else None)
    place = long_place(text)
    if place:
        problems.append(f"write places as City, ST: '{place}'")
    guess = _OPENER_GUESS.search(text)
    if guess:
        problems.append(f"guesses a motive: '{guess.group(0)}'")
    if not ctx.has_ic and _IC.search(text):
        problems.append(
            "mentions IC memos / a committee, but this sponsor has no investment committee"
        )
    if len(s) > 1:
        problems += ctx.ledger.problems(s[1])
        problems += question_problems(s[1])
    first = s[0] if s else ""
    bare = _BARE_UNIT.match(first)
    if bare:
        problems.append(f"needs an article: 'A {bare.group(0)}'")
    first_word = (first.split() or [""])[0].lower().strip(",")
    if first_word in _BAD_FIRST:
        problems.append("starts with I/We")
    elif not (mentions_firm(first, ctx.company) or first_word in ("you", "your")):
        problems.append("sentence 1 is not about the firm or the reader")
    if first and not has_concrete_detail(first, ctx.source):
        problems.append("sentence 1 has no concrete detail")
    if first and not specific_tokens(strip_firm(first, ctx.company), ctx.source):
        problems.append("portability: sentence 1 works for any firm")
    ok, fact_problems = facts_supported(text, ctx.source, ctx.company + " " + ctx.display)
    problems += [p for p in fact_problems if p != "em dash"]
    return problems


# A follow-up stays on the opener's pain; a question about recruiting changes the subject.
_RECRUITING = re.compile(
    r"\b(?:filling (?:a|the|that) (?:role|seat|position)|look for (?:first )?(?:in|when)|"
    r"candidates?|interview\w*|recruit\w*|when (?:hiring|you hire))\b",
    re.I,
)
# "until that seat is filled" is about an open seat; a named or interim officer holds it
_OPEN_SEAT = re.compile(
    r"\b(?:until|while) (?:that|the) (?:seat|role|position) (?:is|stays)\b", re.I
)


def check_followup(text: str, opener: str, new_fact: str, ctx: CopyContext) -> list[str]:
    problems = []
    if len(sentences(text)) != 2:
        problems.append("needs exactly 2 sentences: the new fact, then one question")
    if _RECRUITING.search(text):
        problems.append("asks about recruiting: stay on the opener's pain")
    if _OPEN_SEAT.search(text) and re.search(
        r"\b(?:announced|named|appointed|interim)\b", text, re.I
    ):
        problems.append("talks about an open seat that someone holds")
    last_q = questions_in(text)
    if last_q and _norm(last_q[-1]) in ctx.ledger.questions:
        problems.append("this question is already used for another firm")
    n = word_count(text)
    if n >= 40:
        problems.append(f"{n} words, need under 40")
    low = text.lower().lstrip()
    problems += [f"banned start: '{b}'" for b in BANNED_STARTS if low.startswith(b)]
    problems += style_problems(text)
    if not text.rstrip().endswith("?"):
        problems.append("does not end with a question")
    if _PRESUMES_REPLY.search(text):
        problems.append("presumes a reply that never happened")
    if re.search(
        r",\s+which\b|\byour (?:ops|deal|finance|investment)? ?team (?:supports|handles|runs)\b",
        text,
        re.I,
    ):
        problems.append("adds commentary to the fact (', which ...'): state the fact, then ask")
    if _GUESSES_WHY.search(text):
        problems.append("guesses why something happened")
    if re.search(r"\byes or no\b", text, re.I):
        problems.append("asks for yes or no")
    last = sentences(text)[-1] if text.strip() else ""
    if last and not re.match(r"(?:so\s+)?(how|what|which|where|when|who)\b", last, re.I):
        problems.append("not an open question (How / What ...)")
    ok, fact_problems = facts_supported(
        text, ctx.source + " " + new_fact, ctx.company + " " + ctx.display
    )
    problems += [p for p in fact_problems if p != "em dash"]
    if not adds_new_fact(text, opener, new_fact):
        problems.append("adds no new fact")
    rep_ = shared_phrase(text, opener)
    if rep_:
        problems.append(f"repeats the opener: '{rep_}'")
    return problems


_STOP = set(
    _words("the and for with from that this into over their they have has was were will about")
)


def _content_words(text: str) -> set[str]:
    return {w for w in _norm(text).split() if len(w) >= 4 and w not in _STOP}


def adds_new_fact(followup: str, opener: str, new_fact: str) -> bool:
    """The follow-up repeats something specific from the new fact that the opener didn't have."""
    fresh = _content_words(new_fact) - _content_words(opener)
    used = fresh & _content_words(followup)
    new_specific = [t for t in specific_tokens(followup, new_fact) if _norm(t) not in _norm(opener)]
    return bool(new_specific) or len(used) >= 2


# -- templates (the last resort, and what a rep can always fall back on) -----------------------

# Several plain sentence 2s per pain, each worded differently so templates don't repeat across the
# top 25. Each names the pain as a question and never guesses why something happened.
PAIN_QUESTIONS = {
    "deal_fund": [
        "Is underwriting volume stretching the deal team yet, or is it still under control for now?",
        "How is the team handling the extra screening and IC memos that come with new deals right now?",
        "Are more deals landing on the same few people right now, or is the load still manageable?",
        "Has the screening queue grown since then, or are deal reviews still moving at the usual speed?",
        "Who on your side carries the extra underwriting from a deal like that, and how much is it?",
        "Is the team writing more investment memos than it can comfortably handle this quarter, or is it fine?",
        "Are deal reviews backing up at all right now, or are they still moving through without delays?",
        "How full is the underwriting calendar this quarter compared with a normal quarter for the team?",
        "How many deals is the investment team reviewing each week now compared with earlier this year?",
        "Has the time from first look to investment committee changed for the team since that deal?",
    ],
    "new_leader": [
        "Is reviewing the reporting and tools you inherited on your list for this quarter, or later on?",
        "What is first on your list as you look at the reporting setup you took over this year?",
        "Are you planning to change any of the reporting or tools that came with the role this year?",
        "How much of the inherited reporting are you keeping, and how much is up for review right now?",
        "Is a review of the systems and reports you took over part of your plan for the first few months?",
        "Which reports from the previous setup are you keeping as they are, and which ones get a rethink?",
    ],
    "analyst_hiring": [
        "Is deal work coming in faster than the team can hire for it right now, or about even?",
        "How is the team covering the extra deal work while that seat stays open for the moment?",
        "Is the current team carrying more underwriting than usual until the role is filled, or about the same?",
        "Are deal reviews piling up on the existing team while you hire, or is the queue still fine?",
        "How stretched is the deal team while that opening is still unfilled, compared with a normal month?",
        "Is screening new deals taking longer while the team is a person short, or about the same as before?",
        "Who on the team picks up the extra screening and memo work until the new hire starts?",
        "Has the open seat slowed how fast new deals get a first look, or is timing about the same?",
        "Is the queue of deals waiting for review longer than usual while the search goes on, or about the same?",
        "How many deals is each person on the team reviewing right now versus the start of the year?",
    ],
    "ops_data_hiring": [
        "How much of the monthly reporting across your properties and systems is still put together by hand?",
        "Is pulling numbers from separate systems into one report still a manual job for the team each month?",
        "Is portfolio reporting across your properties built mostly by hand today, or is most of it automated?",
        "Are monthly property reports still assembled by hand from different systems, or is that already automated?",
        "Is combining data from separate property systems still a weekly chore for the team, or mostly solved?",
        "How many hours a month does the team spend building portfolio reports by hand at the moment?",
        "Which property reports still need someone to copy numbers between systems before they go out each month?",
        "When the portfolio report goes out each month, how long does it take the team to pull together?",
        "Does the team still rebuild the same property spreadsheets by hand every reporting cycle, or has that changed?",
        "Do numbers from the property systems flow into one report on their own today, or does someone move them by hand?",
        "Is getting clean data out of each property system still a sticking point for the reporting team?",
        "Are portfolio dashboards kept current automatically right now, or does someone refresh them by hand each week?",
    ],
    "fallback_deal": [
        "Is investor and lender reporting growing faster than the finance team right now, or keeping pace?",
        "How is finance handling the extra investor and lender reports that come with new deals this year?",
        "Are quarterly reports for investors and lenders taking longer as the portfolio grows, or about the same?",
        "Is the close process getting heavier with each new property you add, or holding steady so far?",
        "Does each new property add much to the monthly close for your team, or is it absorbed easily?",
        "How long does the quarterly investor report take your team to finish now compared with last year?",
        "Is lender reporting for the newer properties handled the same way as the rest of the portfolio today?",
        "Has pulling the numbers for investor updates become more work for your team this year, or held steady?",
    ],
    "deal_fund_sponsor": [
        "How many properties is your team underwriting right now compared with earlier this year?",
        "Is underwriting new properties and updating your investors keeping the team busy, or still manageable?",
        "Who on your small team handles the underwriting when a new property comes in, and how much is it?",
        "How long does it take your team to get a new property from first look to a decision right now?",
        "Are investor updates taking more of the team's week as the number of properties grows, or about the same?",
        "Does your team still track each property's numbers by hand, or is that already in one system?",
    ],
    "leader_change": [
        "With a new leader setting priorities, are the reports your team sends up changing this quarter?",
        "Has the leadership change brought new reporting requests to your team, or is it business as usual so far?",
        "How are the new leader's first priorities changing what your team is asked to report on right now?",
        "Is your team being asked for different numbers or reports since the leadership change, or about the same?",
        "Has your team been asked to report on anything new since the leadership change took effect?",
        "What, if anything, has the new leader asked your team to look at first since starting?",
    ],
    "capital_redeploy": [
        "How is the team sorting through new deals to put that money back to work over the next few months?",
        "Is the screening queue filling up as you look for places to redeploy that cash, or still quiet?",
        "Are you already reviewing new deals for the money from that sale, or is that later in the year?",
        "How busy is the deal team now that there is capital to put back to work after the sale?",
        "Where does the deal team expect to put that money first, and how many options are on the table?",
        "Has the number of new deals under review gone up since the sale closed, or about the same?",
    ],
}


def fix_article(sentence: str) -> str:
    """'Kennedy Wilson affiliate acquired ...' -> 'A Kennedy Wilson affiliate acquired ...'."""
    return ("A " + sentence) if _BARE_UNIT.match(sentence) else sentence


def template_opener(lead_fact: str, pain_key: str, ledger: Ledger | None = None) -> str:
    """Lead fact + the first sentence 2 for this pain that no earlier opener has used."""
    s1 = re.sub(r"\s*\([^)]*\)", "", lead_fact).strip().rstrip(".")  # asides make it long
    s1 = fix_article(re.split(r",? including |; ", s1)[0] + ".")  # so do "including ..." tails
    options = PAIN_QUESTIONS[pain_key]

    def fits(q: str) -> bool:  # 25-45 words in all, and the question passes the style checks
        text = f"{s1} {q}"
        return 25 <= len(text.split()) <= 45 and not style_problems(text, sentence2=q)

    fresh = [q for q in options if not (ledger and ledger.problems(q))]
    pick = next((q for q in fresh if fits(q)), None) or next((q for q in options if fits(q)), None)
    return f"{s1} {pick or (fresh or options)[0]}"


# Open, easy questions tied to the reader's job (one line to answer), per pain. Several each, so
# no two firms in one export get the same question.
FOLLOWUP_QUESTIONS = {
    "deal_fund": [
        "How is the team splitting the extra underwriting right now?",
        "What does a first pass on a new deal look like for your team today?",
        "How many deals does the team screen in a typical week right now?",
        "What slows a deal down most between first look and committee?",
        "Who builds the model when a new deal comes in, and how long does it take?",
    ],
    "deal_fund_sponsor": [
        "How does the team get a new property from first look to a decision today?",
        "Who on the team runs the numbers when a new property comes in?",
        "How do investor updates get put together as the property count grows?",
    ],
    "new_leader": [
        "What's first on your list for the reporting you inherited?",
        "Which of the reports you took over are you planning to change first?",
        "What does the reporting setup you inherited look like today?",
    ],
    "leader_change": [
        "What is the new leadership asking your team for that it didn't before?",
        "Which reports has your team been asked to change since the change at the top?",
        "What has your team been asked to look at first under the new leadership?",
    ],
    "analyst_hiring": [
        "How is the team splitting new deal work while the search goes on?",
        "How many deals is each person on the team looking at right now?",
        "Which part of the deal work takes the team the longest right now?",
        "How does a new deal get its first look on your team today?",
    ],
    "ops_data_hiring": [
        "How does reporting across the portfolio get put together today?",
        "Which monthly report takes your team the longest to pull together?",
        "How many systems does the team pull numbers from for the portfolio report?",
        "Who on the team owns getting the property data into one place each month?",
        "How long does the monthly portfolio report take from close to sent?",
        "Where do the numbers for the portfolio dashboard come from today?",
    ],
    "fallback_deal": [
        "How is investor reporting keeping up with the new assets?",
        "How long does the quarterly investor report take your team right now?",
        "What part of lender reporting takes your team the most time each quarter?",
        "How does each new property get added to the monthly close today?",
        "Who on the finance team pulls the numbers for investor updates?",
        "Which report for investors or lenders takes the longest to finish each quarter?",
    ],
    "capital_redeploy": [
        "How is the team sorting through new deals for that money?",
        "What kinds of deals is the team looking at first for that capital?",
        "How many new deals is the team reviewing since the sale closed?",
    ],
}


def template_followup(
    new_fact: str, pain_key: str = "deal_fund", ledger: Ledger | None = None
) -> str:
    """The new fact, then the first question for this pain not yet used in this export."""
    fact = re.sub(r"\s*\([^)]*\)", "", new_fact).strip().rstrip(".")
    options = FOLLOWUP_QUESTIONS.get(pain_key) or FOLLOWUP_QUESTIONS["deal_fund"]
    used = ledger.questions if ledger else set()
    pool = [q for q in options if _norm(q) not in used] or [
        q
        for k, qs in FOLLOWUP_QUESTIONS.items()
        if k != pain_key
        for q in qs
        if _norm(q) not in used
    ]  # every question for this pain is taken: borrow the nearest unused one
    return f"{fact}. {(pool or options)[0]}"


# -- Haiku: writer, judge, rewrite, follow-up ---------------------------------------------------

WRITER_SYSTEM = f"""You draft cold-email openers for a sales rep. They are drafts that a person
reviews; nothing is sent. Write each requested version as exactly two sentences, 25 to 45 words
in total (aim for 30 to 40).
Sentence 1 (at most 22 words) is about THEM: the version's lead fact retold the way you'd say it out
loud ("mostly in Florida", not "predominantly located across"; "sold part of", not "sold a
noncontrolling interest in"), keeping every number and name exactly, with at least one concrete detail
copied from the facts (a number, a city or market, an asset type, or a date). Start sentence 1
with the company's name or with "You"/"Your". Never start with "I" or "We".
Sentence 2: ONE neutral question about the pain (given as an idea: put it in your own words,
never copy its wording), answerable in one word or one line. Start it with the question itself
(Is / Are / How / What / Has / Does ...). Never state the pain as a fact first: no "X is slowing
your team, so is...", no "Each deal piles more onto your team, so...", no "..., and is that...".
You don't know their situation; the question lets them tell you. A yes/no question that names
a strain ("stretched", "piling up") must offer the other answer too ("..., or is it under control?"). State the fact, then ask: never guess why something happened or what it means
(no "points to", "tends to", "often means", "suggests", "signals that", "indicates", "hints").
Write places as the city alone or "City, ST" (Cypress, TX), never the full state name.
Rules:
- Use only the facts given. Never add numbers, names, places or claims. Never name a person.
- Do not describe the product or list features. No greeting, sign-off, links or attachments.
- No exclamation marks, em dashes, colons or emoji. No "not X, it's Y" contrasts. No "What if" or
  "Think about it". No flattery ("impressive", "congrats").
- Never use: {", ".join(BANNED)}.
- Never list three or more things in a row.
- Sound like a peer talking: short, common words you'd say out loud. Say "more deals to
  underwrite with the same team", never stiff written phrasing like "widens the pile your group
  must vet".
Question styles (vary them, don't copy them):
- "Is underwriting volume already stretching the team, or is it under control?"
- "Is the reporting you inherited something you're planning to change this quarter?"
- "Worth comparing notes, or not a priority right now?\""""

JUDGE_SYSTEM = """You grade cold-email openers strictly. For each version, score 1 to 5:
- specific: specific to this company (5 = could only be about them; 1 = fits any firm)
- tone: plain human tone (5 = a peer's short note; 1 = sales cliches or hype)
- pain_fit: the pain fits the reader's role
- easy_answer: easy to answer in one word or one line
- plain_talk: sounds like a real person talking out loud:
  5 = everyday words you'd say on a call: "More capital means more deals to underwrite with the
      same team, so is that stretching you yet?"
  4 = plain, maybe one slightly formal word: "More capital means a longer deal queue for the same
      few people."
  3 = noticeably written, not spoken: "predominantly located across", "noncontrolling interest"
  2 = stiff or showy: "widens the pile your group must vet"
  1 = jargon nobody would say out loud
For every score, quote the exact phrase from that opener behind the score, copied verbatim."""

PLAIN_SYSTEM = """Would a person say this out loud on a call? Score each text 1 to 5:
  5 = everyday words you'd say on a call: "More capital means more deals to underwrite with the
      same team, so is that stretching you yet?"
  4 = plain, maybe one slightly formal word: "More capital means a longer deal queue for the same
      few people."
  3 = noticeably written, not spoken: "predominantly located across", "noncontrolling interest",
      or a sentence that stacks loose nouns no one would say together: "rebuilding the numbers by
      hand for each new site and tool across the portfolio"
  2 = stiff or showy: "widens the pile your group must vet"
  1 = jargon nobody would say out loud
Quote the exact phrase that most drives each score, copied verbatim."""

REWRITE_SYSTEM = (
    WRITER_SYSTEM
    + """
You are rewriting one draft that fell short. Fix every problem listed and keep what worked.
Return one version."""
)

FOLLOWUP_SYSTEM = f"""You draft a day-5 follow-up to a cold-email opener. It is a draft; nothing
is sent. Under 40 words. Two sentences. First, state ONE new fact the opener did not use (given), in plain words, with
no comment on it. Never guess why something happened or what a hire or deal is meant to do. Then ask
one open, easy question about the same pain as the opener (given), starting with "How" or "What",
that they can answer in one line. Never ask about recruiting, candidates or what they look for in a
hire. If the fact names an interim officer, say "interim". Never ask for "yes or no". Do not reuse any phrase of 5
or more words from the opener, including its question.
They have not replied, so never refer to anything they said.
Rules: use only the new fact and the opener's facts; never add numbers, names or claims. Do not
start with "just following up", "circling back", "bumping this" or "any thoughts". No exclamation
marks, em dashes, colons, links or emoji. Never use: {", ".join(BANNED)}."""


class Version(BaseModel):
    version: Literal["A", "B", "C", "R"]
    text: str


class Versions(BaseModel):
    versions: list[Version]


class Score(BaseModel):
    score: int
    quote: str


class Grade(BaseModel):
    version: str
    specific: Score
    tone: Score
    pain_fit: Score
    easy_answer: Score
    plain_talk: Score


class Grades(BaseModel):
    grades: list[Grade]


class FollowUp(BaseModel):
    text: str


CRITERIA = ("specific", "tone", "pain_fit", "easy_answer", "plain_talk")
PLAIN_MIN = 4  # "sounds like a real person talking" must score 4+


@dataclass
class Lead:
    """One version's lead: what sentence 1 is built on."""

    version: str  # A deal / fund, B buyer's own role or start date, C hiring post
    fact: str  # a verified fact sentence (starts with the firm's name)
    signal_url: str
    signal_date: str
    pain_key: str
    pain: str


@dataclass
class Draft:
    version: str
    text: str
    problems: list[str] = field(default_factory=list)
    scores: dict[str, int] = field(default_factory=dict)
    quotes: dict[str, str] = field(default_factory=dict)

    @property
    def passes_judge(self) -> bool:
        """Average 4+ with no criterion below 3, and plain talk 4+."""
        vals = [self.scores.get(c, 0) for c in CRITERIA]
        return (
            bool(self.scores)
            and sum(vals) / len(vals) >= 4
            and min(vals) >= 3
            and self.scores.get("plain_talk", 0) >= PLAIN_MIN
        )

    @property
    def rank_key(self) -> tuple:
        vals = [self.scores.get(c, 0) for c in CRITERIA]
        return (not self.problems, min(vals), sum(vals))

    def score_text(self) -> str:
        return f"{self.version}: " + ", ".join(f"{c} {self.scores.get(c, '-')}" for c in CRITERIA)


@dataclass
class OpenerResult:
    best: Draft
    runner_up: Draft | None
    path: Literal["first_pass", "rewrite", "template"]
    lead: Lead
    drafts: list[Draft]


def _brief(ctx: CopyContext, role: str, leads: list[Lead], extra: str = "") -> str:
    lines = [f"Company: {ctx.display}", f"Reader's role: {role}"]
    if extra:
        lines.append(extra)
    for ld in leads:
        lines += [
            f"\nVersion {ld.version}: lead with this fact: {ld.fact}",
            f"Pain for this reader (an idea, say it in your own words): {ld.pain}",
        ]
    lines.append(f"\nAll facts you may use:\n{ctx.source}")
    used = ctx.ledger.second_sentences[-30:]
    if used:
        lines.append(
            "\nOther openers already use these second sentences. Word yours differently: share no "
            "run of 5 words with any of them"
            + (', and do not use "usually means"' if any(_USUALLY.search(u) for u in used) else "")
            + ".\n"
            + "\n".join(f"- {u}" for u in used)
        )
    return "\n".join(lines)


def grade(llm: LLM, ctx: CopyContext, role: str, drafts: list[Draft]) -> None:
    """Scores in place. A quote that isn't in the opener can't support a score: capped at 3."""
    if not drafts:
        return
    listing = "\n".join(f"Version {d.version}: {d.text}" for d in drafts)
    res = llm.parse(
        bucket="copy_haiku",
        system=JUDGE_SYSTEM,
        output_model=Grades,
        max_tokens=4000,
        user=f"Company: {ctx.display}\nReader's role: {role}\n\n{listing}",
    )
    by_v = {g.version.strip().removeprefix("Version ").strip(): g for g in res.grades}
    for d in drafts:
        g = by_v.get(d.version)
        if g is None:
            continue
        for c in CRITERIA:
            sc: Score = getattr(g, c)
            ok = sc.quote.strip() and _norm(sc.quote) in _norm(d.text)
            d.scores[c] = max(1, min(5, sc.score)) if ok else min(sc.score, 3)
            d.quotes[c] = sc.quote if ok else f"(quote not in opener) {sc.quote}"


def write_opener(
    llm: LLM, ctx: CopyContext, role: str, leads: list[Lead], extra: str = ""
) -> OpenerResult:
    res = llm.parse(
        bucket="copy_haiku",
        system=WRITER_SYSTEM,
        output_model=Versions,
        max_tokens=4000,
        user=_brief(ctx, role, leads, extra),
    )
    wanted = {ld.version for ld in leads}
    drafts = []
    for v in res.versions:
        if v.version in wanted and v.version not in {d.version for d in drafts}:
            text = " ".join(v.text.split())
            drafts.append(Draft(v.version, text, check_opener(text, ctx)))
    grade(llm, ctx, role, [d for d in drafts if not d.problems])
    ranked = sorted(drafts, key=lambda d: d.rank_key, reverse=True)
    lead_of = {ld.version: ld for ld in leads}
    if ranked and not ranked[0].problems and ranked[0].passes_judge:
        best = ranked[0]
        ru = next((d for d in ranked[1:] if not d.problems), None)
        return OpenerResult(best, ru, "first_pass", lead_of[best.version], drafts)

    # One rewrite of the best draft, with the judge's notes and the failed checks.
    base = ranked[0] if ranked else None
    base_lead = lead_of[base.version] if base else leads[0]
    notes = ""
    if base:
        low = [
            f"{c} scored {base.scores.get(c)}: '{base.quotes.get(c, '')}'"
            for c in CRITERIA
            if base.scores.get(c, 0) < 4
        ]
        notes = f"Draft: {base.text}\nProblems: {'; '.join(base.problems + low) or 'none'}"
    try:
        rw = llm.parse(
            bucket="copy_haiku",
            system=REWRITE_SYSTEM,
            output_model=Versions,
            max_tokens=4000,
            user=_brief(ctx, role, [base_lead], extra) + "\n\n" + notes,
        )
        text = " ".join(rw.versions[0].text.split()) if rw.versions else ""
    except LLMError:  # billed and counted; the template below still gives a draft
        text = ""
    rewrite = Draft("R", text, check_opener(text, ctx))
    if not rewrite.problems:
        grade(llm, ctx, role, [rewrite])
    drafts.append(rewrite)
    if not rewrite.problems and rewrite.passes_judge:
        ru = next((d for d in ranked if not d.problems), None)
        return OpenerResult(rewrite, ru, "rewrite", base_lead, drafts)

    # Plain template from hook + pain. Checked too; a failure is flagged, not hidden.
    lead = leads[0]
    t = template_opener(lead.fact, lead.pain_key, ctx.ledger)
    tmpl = Draft("T", t, check_opener(t, ctx))
    ru = next(
        (d for d in sorted(drafts, key=lambda d: d.rank_key, reverse=True) if not d.problems), None
    )
    drafts.append(tmpl)
    return OpenerResult(tmpl, ru, "template", lead, drafts)


PAINS_FOR_FOLLOWUP = {
    "deal_fund": "more deals to screen and underwrite with the same team",
    "deal_fund_sponsor": "more properties to underwrite and more investor updates with a small team",
    "new_leader": "reviewing the reporting and tools they inherited",
    "leader_change": "new reporting asks for the reader's team after a leadership change",
    "analyst_hiring": "deal work piling up faster than they can hire",
    "ops_data_hiring": "manual reporting across assets and systems",
    "fallback_deal": "more investor and lender reporting",
    "capital_redeploy": "putting money from a sale back to work",
}


class PlainScore(BaseModel):
    index: int
    score: int
    quote: str


class PlainScores(BaseModel):
    scores: list[PlainScore]


def plain_score(llm: LLM, texts: list[str]) -> list[tuple[int, str]]:
    """(1-5, quoted phrase) per text: does it sound like a person talking?"""
    res = llm.parse(
        bucket="copy_haiku",
        system=PLAIN_SYSTEM,
        output_model=PlainScores,
        max_tokens=2000,
        user="\n".join(f"[{i}] {t}" for i, t in enumerate(texts)),
    )
    by_i = {x.index: (max(1, min(5, x.score)), x.quote) for x in res.scores}
    return [by_i.get(i, (3, "(not scored)")) for i in range(len(texts))]


# Filing words people don't say on a call, swapped for the spoken version. Numbers, names and places
# are never touched, so a swapped draft still passes the fact checks.
_SPOKEN = [
    (
        r",? as of (?:January|February|March|April|May|June|July|August|September|October|November|"
        r"December) \d{1,2}, \d{4}",
        "",
    ),
    (r"\bowned or held interests in\b", "has stakes in"),
    (r"\bowns and operates\b", "owns"),
    (r"\bincome-producing\s+", ""),
    (r"\bnoncontrolling interest\b", "minority stake"),
    (r"\ban? approximately\b", "about a"),
    (r"\bapproximately\b", "about"),
    (r"\b(\w+ Apartments) multifamily community\b", r"\1"),
    (r"\bmultifamily community\b", "apartment community"),
    (r"\bpublicly traded\s+", ""),
    (r",? (?:and its|with its|with) target (?:size )?(?:is )?(?:undisclosed|not disclosed)", ""),
]


def spoken(text: str) -> str:
    for pat, rep in _SPOKEN:
        text = re.sub(pat, rep, text, flags=re.I)
    return " ".join(text.split())


MAKE_PLAIN_SYSTEM = """Rewrite one cold-email draft so it sounds like a person talking on a call.
A grader said the quoted phrase sounds written, not spoken. Say the same thing in everyday words.
Keep every number, name and place exactly as written, keep the same facts and the same question,
and keep the same number of sentences. Do not add facts, opinions or guesses. No exclamation marks,
em dashes, colons or emoji."""


def make_plain(
    llm: LLM, text: str, quote: str, check: Callable[[str], list[str]]
) -> tuple[str, int, list[str]]:
    """(rewrite, its plain score, its problems): one rewrite of a draft the plain-talk judge scored
    under PLAIN_MIN. The caller keeps the rewrite only with no problems and a score of PLAIN_MIN+."""
    swapped = spoken(text)  # free first: filing words swapped for spoken ones
    if swapped != text and not check(swapped):
        sc, q = plain_score(llm, [swapped])[0]
        if sc >= PLAIN_MIN:
            return swapped, sc, []
        text, quote = swapped, q
    new, score, problems = text, 0, ["no rewrite"]
    for _ in range(2):  # a rewrite that only reaches 3 gets one more pass on its new weak phrase
        try:
            res = llm.parse(
                bucket="copy_haiku",
                system=MAKE_PLAIN_SYSTEM,
                output_model=FollowUp,
                max_tokens=1500,
                user=f"Draft: {text}\nPhrase that sounds written: {quote}",
            )
        except LLMError:
            break
        new = " ".join(res.text.split())
        problems = check(new)
        if problems:
            break
        score, quote = plain_score(llm, [new])[0]
        if score >= PLAIN_MIN:
            break
        text = new
    return new, score, problems


def write_followup(
    llm: LLM, ctx: CopyContext, opener: str, new_fact: str, role: str = "", pain_key: str = ""
) -> tuple[str, str, list[str]]:
    """(text, path 'model' | 'template', problems of the text returned)."""
    pain = PAINS_FOR_FOLLOWUP.get(pain_key, "")
    try:
        res = llm.parse(
            bucket="copy_haiku",
            system=FOLLOWUP_SYSTEM,
            output_model=FollowUp,
            max_tokens=3000,
            user=(
                f"Company: {ctx.display}\nReader's role: {role}\nTheir likely pain: {pain}\n"
                f"Opener: {opener}\nNew fact: {new_fact}"
            ),
        )
        text = " ".join(res.text.split())
    except LLMError:
        text = ""
    problems = check_followup(text, opener, new_fact, ctx) if text else ["no draft"]
    if not problems:
        score, quote = plain_score(llm, [text])[0]
        if score >= PLAIN_MIN:
            return text, "model", []
        problems = [f"plain talk {score}: '{quote}'"]
    t = template_followup(new_fact, pain_key, ctx.ledger)
    return (
        t,
        f"template (model draft failed: {'; '.join(problems)})",
        check_followup(t, opener, new_fact, ctx),
    )
