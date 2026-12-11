"""Lookup: any company in, a verdict out.

  tripwire lookup "<company>" [--domain x.com] [--json] [--fresh]

In the universe -> the stored score and signals. Otherwise it is resolved live: SEC (CIK, SIC,
state, recent 8-K and Form D), its domain, the careers board (detection, then board discovery,
then the ATS readers) and its newsroom; then scored with the same dbt model in a scratch config
("<config>__lookup") and placed against today's distribution.

Verdicts:
  PURSUE NOW  fits the ICP and scores in tier A or B, with a US signal
  WATCH       fits the ICP but its signals are weak or missing
  NOT A FIT   not a US commercial real estate investor (type, country), or the fit gate fails
No Apollo, ever. Claude capped at LOOKUP_USD per lookup. 1 request / second per host. Results
are cached for CACHE_DAYS (--fresh skips the cache). Companies only: no people in the output.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta

from tripwire import db
from tripwire.config import Caps, Config, normalize_name
from tripwire.geo import STATES
from tripwire.settings import CACHE_DIR, DB_PATH

LOOKUP_USD = 0.02
PROGRESS = False  # --progress: one JSON line per step on stderr (the lookup worker shows them)


def step(label: str) -> None:
    if PROGRESS:
        import sys

        print(json.dumps({"step": label}), file=sys.stderr, flush=True)


CACHE_DAYS = 7
CACHE = CACHE_DIR / "lookups"
TYPE_WORDS = {
    "reit": "a REIT",
    "re_private_equity": "a real estate private equity firm",
    "re_investment_manager": "a real estate investment manager",
    "cre_lender": "a commercial real estate lender",
    "cre_broker": "a real estate broker or advisor",
    "title_or_insurance": "a title or insurance company",
    "non_cre": "not a real estate company",
    "unclear": "hard to classify from public data",
}


@dataclass
class SignalOut:
    type: str
    text: str
    amount: str
    date: str
    url: str
    points: float


@dataclass
class LookupResult:
    query: str
    name: str
    domain: str | None
    cik: str | None
    hq_state: str | None
    firm_type: str | None
    in_universe: bool
    verdict: str  # PURSUE NOW | WATCH | NOT A FIT | LOW CONFIDENCE
    reasons: list[str]
    score: float | None = None
    display_score: int | None = None
    tier: str | None = None
    rank_today: int | None = None  # where this score would rank in today's list
    out_of: int | None = None
    signals: list[SignalOut] = field(default_factory=list)
    hiring_roles: list[str] = field(default_factory=list)
    could_not_check: list[str] = field(default_factory=list)
    as_of: str = ""
    seconds: float = 0.0
    cost_usd: float = 0.0
    cached: bool = False
    # live lookups only: which sources were checked (sec, website, hiring, news)
    checks: dict[str, bool] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


# -- verdicts (pure, tested) ---------------------------------------------------------------------


def verdict(*, fit_gate: bool, fit_reason: str, firm_type: str | None, us: bool | None, tier: str | None,
            has_us_signal: bool, score: float | None, b_cutoff: float) -> tuple[str, list[str]]:  # fmt: skip
    """(verdict, 1-2 plain reasons)."""
    if us is False:
        return "NOT A FIT", ["Based outside the US."]
    if firm_type in ("cre_broker", "title_or_insurance", "non_cre", "cre_lender") or not fit_gate:
        # blame the type only when the type is what doesn't fit (a REIT that's too small is a REIT)
        wrong_type = (
            firm_type in ("cre_broker", "title_or_insurance", "non_cre", "cre_lender")
            or not firm_type
        )
        kind = TYPE_WORDS.get(firm_type or "", "") if wrong_type else ""
        first = f"It looks like {kind}, not a US real estate owner or investor." if kind else ""
        return "NOT A FIT", [r for r in (first, _plain_fit(fit_reason)) if r][:2]
    if tier in ("A", "B") and has_us_signal:
        return "PURSUE NOW", [
            f"Fits the ICP and scores {round(min(score or 0, 100))} (tier {tier})."
        ]
    if not has_us_signal:
        return "WATCH", ["Fits the ICP, but no recent hiring, deal, fund or leadership signal."]
    return "WATCH", [
        f"Fits the ICP, but its signals are weak: {round(score or 0)} vs {b_cutoff:g} for tier B."
    ]


def _plain_fit(reason: str) -> str:
    if not reason or reason.startswith("type not in ICP"):
        return ""
    return {"size unknown": ""}.get(reason, f"Fit check: {reason}.")


# -- resolve -------------------------------------------------------------------------------------


def _cache_path(cfg: Config, query: str, domain: str | None, public: bool = False):
    # public lookups have their own cache: a private run's answer is never served to the public
    mode = "|public" if public else ""
    key = hashlib.sha256(
        f"{cfg.name}|{normalize_name(query)}|{(domain or '').lower()}{mode}".encode()
    ).hexdigest()[:24]
    return CACHE / cfg.name / f"{key}.json"


def from_cache(
    cfg: Config, query: str, domain: str | None, today: date, public: bool = False
) -> LookupResult | None:
    path = _cache_path(cfg, query, domain, public)
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    if date.fromisoformat(data["as_of"]) < today - timedelta(days=CACHE_DAYS):
        return None
    data["signals"] = [SignalOut(**s) for s in data["signals"]]
    res = LookupResult(**data)
    res.cached = True
    return res


def to_cache(cfg: Config, res: LookupResult, domain: str | None, public: bool = False) -> None:
    """Keyed by what was asked (name + the --domain given), not by what was resolved."""
    path = _cache_path(cfg, res.query, domain, public)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(res.to_json())


def in_universe(cfg: Config, query: str, domain: str | None) -> tuple[str, str] | None:
    """(company_id, name) of a universe firm matching the name, ticker or domain."""
    q = normalize_name(query)
    con = db.connect(DB_PATH)
    try:
        rows = con.execute(
            """select company_id, name, ticker, lower(domain) from silver.stg_companies
               where config_name = ?""",
            [cfg.name],
        ).fetchall()
    finally:
        con.close()
    for cid, name, ticker, dom in rows:
        if (
            (domain and dom and dom == domain.lower())
            or normalize_name(name) == q
            or (ticker and ticker.lower() == query.strip().lower())
        ):
            return cid, name
    return None


_ENTITY_EXTRA = {"inc", "corp", "corporation", "co", "company", "holdings", "holding", "group", "llc",
                 "lp", "ltd", "plc", "labs", "the", "trust", "reit", "realty", "properties"}  # fmt: skip


def same_entity(query: str, entity: str) -> bool:
    """'bridge investment group' ~ 'bridge investment group holdings inc'; 'notion' is NOT
    'notion capital iii lp' (another firm that shares a word). Both already normalized."""
    q, e = query.split(), entity.split()
    return e[: len(q)] == q and all(w in _ENTITY_EXTRA for w in e[len(q) :])


# Words a sponsor's own entity may add after its name ("Greystar Advisers", "X Real Estate Partners",
# "X Capital Management"); a fund vehicle's name has one of the _VEHICLE words instead.
_SPONSOR_WORDS = {"advisers", "advisors", "adviser", "advisor", "management", "managers", "manager",
                  "partners", "capital", "investments", "investment", "real", "estate", "property",
                  "residential", "asset", "assets", "companies", "international", "us", "usa", "america",
                  "americas", "global", "national", "development", "communities"}  # fmt: skip
_VEHICLE = re.compile(
    r"\b(fund|funds|investors|coinvest|co|feeder|parallel|offshore|onshore|reit|trust|portfolio|"
    r"venture|ventures|opportunity|opportunities|credit|income|securities|series|spv|aiv|"
    r"\d{4}|i{1,3}|iv|v|vi{0,3}|ix|x|xi{0,3})\b"
)
# Only legal forms come off a name: "Group", "International" or "Partners" are part of the brand
# ("Harbor Group International" is not "Harbor Group, Inc.", a different firm).
_GENERIC_TAIL = {"company", "companies", "co", "inc", "llc", "corp", "corporation", "ltd"}


def edgar_name(name: str) -> str:
    """EDGAR's conformed name without its tags: '... /ADV' (adviser), '/DE/' (state), '(FRPH)' (ticker)."""
    name = re.sub(r"\s*\([A-Z0-9.\-]{1,8}\)\s*$", "", name.strip())
    return re.sub(r"(\s*/[A-Z]{2,4}/?)+\s*$", "", name).strip()


def match_rank(query: str, entity: str) -> int | None:
    """How an SEC entity relates to the firm asked about (both normalized):
    0  the firm itself ('bridge investment group holdings inc')
    1  the firm's own sponsor / adviser entity ('greystar advisers', 'x real estate partners')
    2  one of its fund vehicles ('greystar 2021 investors', 'harbor ... securities fund ii')
    None  not this firm ('notion capital iii' for 'notion': a different firm sharing a word)."""
    if same_entity(query, entity):
        return 0
    q, e = query.split(), entity.split()
    if not q or e[: len(q)] != q:
        return None
    rest = e[len(q) :]
    if _VEHICLE.search(" ".join(rest)):
        return 2
    if rest and all(w in _ENTITY_EXTRA or w in _SPONSOR_WORDS for w in rest):
        return 1
    return None


def name_variants(query: str) -> list[str]:
    """The name as given, then without a generic tail ('Lincoln Property Company' -> 'Lincoln
    Property'), but never down to one word: 'Related Companies' must not become 'Related'."""
    out = [query]
    words = query.split()
    while len(words) > 2 and words[-1].lower().strip(",.") in _GENERIC_TAIL:
        words = words[:-1]
        out.append(" ".join(words))
    return list(dict.fromkeys(out))


def _submissions(http, cik: str) -> dict | None:
    s = http.get(
        f"https://data.sec.gov/submissions/CIK{cik}.json", source="edgar", ttl_hours=24 * 7
    )
    return s.json() if s.ok else None


def _entity(j: dict, cik: str, name: str, match: str) -> dict:
    biz = (j.get("addresses") or {}).get("business") or {}
    return {"cik": cik, "name": edgar_name(j.get("name") or name), "sic": j.get("sic"),
            "sic_text": j.get("sicDescription"), "state": biz.get("stateOrCountry"),
            "website": (j.get("website") or "").replace("https://", "").replace("http://", "").strip("/") or None,
            "tickers": j.get("tickers") or [], "match": match,
            "street_zip": (biz.get("street1") or "", (biz.get("zipCode") or "")[:5],
                           biz.get("street2") or "")}  # fmt: skip


def sec_entity(http, query: str) -> dict | None:
    """{cik, name, sic, sic_text, state, website, match} from EDGAR's own company search, if any.
    match = "exact" (the firm), "sponsor" (its adviser / management entity) or "family" (only its
    funds file: two or more agree on the state; no CIK). Candidates that disagree -> no match."""
    stale = (datetime.now(UTC).date() - timedelta(days=730)).isoformat()
    for variant in name_variants(query):
        r = http.get("https://efts.sec.gov/LATEST/search-index", source="edgar", ttl_hours=24 * 7,
                     params={"keysTyped": variant})  # fmt: skip
        if not r.ok:
            return None
        q = normalize_name(variant)
        ranked: dict[int, list[tuple[str, str]]] = {0: [], 1: [], 2: []}
        for h in r.json().get("hits", {}).get("hits", [])[:10]:
            name = edgar_name(h["_source"]["entity"])
            rank = match_rank(q, normalize_name(name))
            if rank is not None:
                ranked[rank].append((str(h["_id"]).zfill(10), name))
        for rank, kind in ((0, "exact"), (1, "sponsor")):
            found = []
            for cik, name in ranked[rank][:3]:
                j = _submissions(http, cik)
                if not j:
                    continue
                recent = (j.get("filings", {}).get("recent", {}).get("filingDate") or [""])[0]
                if recent and recent < stale:
                    continue  # an old shell with the same name
                found.append(_entity(j, cik, name, kind))
            if rank == 0 and found:
                return found[0]
            if rank == 1 and found:
                if len({f["state"] for f in found}) > 1:
                    continue  # two different firms answer to this name: don't guess
                return found[0]
        # only fund vehicles file: their filings still show where the sponsor sits. The state most of
        # them give (an offshore feeder's Cayman address is outvoted), if two or more agree.
        if len(ranked[2]) >= 2:
            us = set(STATES.values()) | {"DC"}
            fam = [
                _entity(j, cik, name, "family")
                for cik, name in ranked[2][:5]
                if (j := _submissions(http, cik))
            ]
            votes = Counter(f["state"] for f in fam if f["state"] in us)
            if votes:
                state, n = votes.most_common(1)[0]
                if n >= 2 and n * 2 > len(fam):
                    first = next(f for f in fam if f["state"] == state)
                    return {
                        **first,
                        "cik": None,
                        "name": variant,
                        "sic": None,
                        "sic_text": None,
                        "tickers": [],
                    }
    return None


_RE_WORDS = re.compile(
    r"real estate|realty|propert|apartment|residential|commercial|industrial|multifamily|"
    r"investment|investor|development|land|homes|communities|reit",
    re.I,
)


def _title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.S | re.I)
    return " ".join(m.group(1).split()) if m else ""


def name_domains(name: str) -> list[str]:
    """Free guesses from the name itself: all its words joined ('Acme Realty Partners' ->
    acmerealtypartners.com) and, for 3+ words, its initials (lpc.com). Never one word alone:
    'lincoln.com' is a car maker."""
    words = [w for w in normalize_name(name).split() if w not in ("the", "st")] or normalize_name(
        name
    ).split()
    raw = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", name) if w.lower() not in ("the",)]
    out = []
    if len(words) >= 2:
        out.append("".join(words) + ".com")
    if len(raw) >= 3:
        out.append("".join(w[0] for w in raw) + ".com")
    return list(dict.fromkeys(out))


def site_names_firm(name: str, title: str) -> bool:
    """A guessed site is the firm's only if its page title has the firm's distinctive words (every
    word that isn't generic) and reads like real estate."""
    from tripwire.sources.domains import GENERIC_WORDS

    words = [w for w in normalize_name(name).split() if w not in GENERIC_WORDS and len(w) > 2]
    t = title.lower()
    return bool(words) and all(w in t for w in words) and bool(_RE_WORDS.search(title))


def find_domain(http, robots, name: str, sec: dict | None = None) -> tuple[str | None, str]:
    """The firm's website from free sources, in order: (1) its own 8-K filings (only for the
    firm's own SEC entity); (2) its name as a .com, kept only if the page title names the firm and
    reads like real estate; (3) a free company autocomplete, kept only if the site names the firm.
    (domain, what its homepage says)."""
    from tripwire.discovery import AUTOCOMPLETE
    from tripwire.html_text import html_to_text
    from tripwire.sources.domains import choose_domain, domains_from_8ks

    if sec and sec.get("match") == "exact" and sec.get("cik"):
        try:
            hit = choose_domain(sec.get("name") or name, (sec.get("tickers") or [None])[0],
                                domains_from_8ks(http, sec["cik"]), [])  # fmt: skip
        except Exception:
            hit = None
        if hit:
            return hit.domain, homepage(http, robots, hit.domain)

    for d in name_domains(name):
        if not robots.allowed(f"https://{d}/"):
            continue
        try:
            page = http.get(f"https://{d}/", source="pages", ttl_hours=24 * 30)
        except Exception:
            continue
        if page.ok and site_names_firm(name, _title(page.text)):
            host = (re.sub(r"^https?://", "", page.url or "").split("/")[0] or d).removeprefix(
                "www."
            )
            return host, " ".join(html_to_text(page.text, f"https://{d}/")[0].split())[:300]

    try:
        r = http.get(AUTOCOMPLETE, source="pages", ttl_hours=24 * 30, params={"query": name})
        sugg = r.json()[:3] if r.ok else []
    except Exception:
        sugg = []
    words = [w for w in normalize_name(name).split() if len(w) > 2][:2]
    for s in sugg:
        d = s.get("domain")
        if not d or not robots.allowed(f"https://{d}/"):
            continue
        try:
            page = http.get(f"https://{d}/", source="pages", ttl_hours=24 * 30)
        except Exception:
            continue
        if page.ok:
            text = " ".join(html_to_text(page.text, f"https://{d}/")[0].split())
            if all(w in text.lower() for w in words) or normalize_name(
                s.get("name", "")
            ) == normalize_name(name):
                return d, text[:300]
    return None, ""


def homepage(http, robots, domain: str) -> str:
    from tripwire.html_text import html_to_text

    url = f"https://{domain}/"
    if not robots.allowed(url):
        return ""
    try:
        r = http.get(url, source="pages", ttl_hours=24 * 30)
    except Exception:
        return ""
    return " ".join(html_to_text(r.text, url)[0].split())[:300] if r.ok else ""


# -- score ---------------------------------------------------------------------------------------


def _scored(
    con, config_name: str, company_id: str | None = None, name: str | None = None
) -> dict | None:
    row = con.execute(
        f"""select s.company_id, s.name, s.score, s.display_score, s.tier, s.fit_gate, s.fit_reason,
                   c.domain, c.cik, c.hq_state, c.company_type
            from gold.account_scores s join silver.stg_companies c using (config_name, company_id)
            where s.config_name = ? and {"s.company_id = ?" if company_id else "true"} limit 1""",
        [config_name, company_id] if company_id else [config_name],
    ).fetchone()
    if not row:
        return None
    keys = ("company_id", "name", "score", "display_score", "tier", "fit_gate", "fit_reason", "domain",
            "cik", "hq_state", "company_type")  # fmt: skip
    return dict(zip(keys, row, strict=True))


def _signals(con, config_name: str, company_id: str) -> tuple[list[SignalOut], list[str], bool]:
    from tripwire.geo import NON_US
    from tripwire.money import first_amount, fmt

    rows = con.execute(
        """select signal_type, headline, effective_date, source_url, points, geography, detail
           from gold.account_signal_points where config_name = ? and company_id = ?
           order by points desc""",
        [config_name, company_id],
    ).fetchall()
    kind = {
        "hiring": "Hiring",
        "acquisition_or_fund_close": "Deal / fund",
        "new_leader": "New leader",
    }
    sigs, roles, us = [], [], False
    for t, head, d, url, pts, geo, detail in rows:
        if t == "hiring":
            roles.append(head)
        us = us or geo != NON_US
        amt = first_amount(head, detail)
        sigs.append(
            SignalOut(
                kind.get(t, t), head, fmt(amt) if amt else "", str(d or ""), url, round(pts, 1)
            )
        )
    return sigs[:6], list(dict.fromkeys(roles))[:8], us


def _rank_today(con, cfg: Config, score: float) -> tuple[int, int]:
    n, above = con.execute(
        "select count(*), count(*) filter (where score > ?) from gold.account_scores where config_name = ?",
        [score, cfg.name],
    ).fetchone()
    return above + 1, n


def _b_cutoff(con) -> float:
    return float(con.execute("select min_score from seeds.tiers where tier = 'B'").fetchone()[0])


def _finish(cfg: Config, res: LookupResult, sc: dict, config_name: str, firm_type: str | None,
            us: bool | None) -> None:  # fmt: skip
    con = db.connect(DB_PATH)
    try:
        sigs, roles, has_us = _signals(con, config_name, sc["company_id"])
        cutoff = _b_cutoff(con)
        res.rank_today, res.out_of = _rank_today(con, cfg, sc["score"])
    finally:
        con.close()
    res.score, res.display_score, res.tier = round(sc["score"], 1), sc["display_score"], sc["tier"]
    res.signals, res.hiring_roles = sigs, roles
    res.verdict, res.reasons = verdict(fit_gate=bool(sc["fit_gate"]), fit_reason=sc["fit_reason"] or "",
                                       firm_type=firm_type, us=us, tier=sc["tier"], has_us_signal=has_us,
                                       score=sc["score"], b_cutoff=cutoff)  # fmt: skip
    if res.signals and res.verdict != "NOT A FIT":
        top = res.signals[0]
        res.reasons.append(f"Strongest signal: {top.type.lower()}, {top.text[:120]} ({top.date}).")


def lookup(
    cfg: Config, query: str, domain: str | None = None, fresh: bool = False, public: bool = False
) -> LookupResult:
    """public=True is the website's lookup: the config's exclude list is not applied (an excluded
    firm is scored like any other, and nothing says why it might be special)."""
    t0 = time.monotonic()
    today = datetime.now(UTC).date()
    if not fresh:
        hit = from_cache(cfg, query, domain, today, public)
        if hit:
            return hit
    step("Checking the tracked list")
    found = in_universe(cfg, query, domain)
    if found:
        con = db.connect(DB_PATH)
        try:
            sc = _scored(con, cfg.name, found[0])
        finally:
            con.close()
        from tripwire.prospects import display_name

        res = LookupResult(query, display_name(found[1]), sc["domain"], sc["cik"], sc["hq_state"], sc["company_type"],
                           True, "", [], as_of=today.isoformat())  # fmt: skip
        from tripwire.geo import STATES

        us = None if not sc["hq_state"] else sc["hq_state"] in set(STATES.values()) | {"DC"}
        _finish(cfg, res, sc, cfg.name, sc["company_type"], us)
    else:
        res = live(cfg, query, domain, today, public)
    res.seconds = round(time.monotonic() - t0, 1)
    to_cache(cfg, res, domain, public)
    step("Done")
    return res


def live(
    cfg: Config, query: str, domain: str | None, today: date, public: bool = False
) -> LookupResult:
    from tripwire.dbt_runner import run_dbt
    from tripwire.geo import STATES
    from tripwire.llm.classify_firms import classify
    from tripwire.models import Company
    from tripwire.pipeline import RunContext, company_rows, step_enrich, step_events, step_hiring
    from tripwire.robots import Robots
    from tripwire.spend import SpendCapExceeded

    scratch = cfg.model_copy(deep=True)
    scratch.name = f"{cfg.name}__lookup"
    scratch.caps = Caps(claude_usd=LOOKUP_USD, careers_haiku_usd=LOOKUP_USD, events_haiku_usd=LOOKUP_USD,
                        research_haiku_usd=0, copy_haiku_usd=0, apollo_people_calls=0, apollo_jobs_calls=0,
                        discovery_haiku_usd=LOOKUP_USD)  # fmt: skip
    ctx = RunContext(scratch, pilot=False, dry_run=False, offline=False, rate_limits={},
                     run_id=f"lookup-{datetime.now(UTC):%Y%m%dT%H%M%SZ}")  # fmt: skip
    robots = Robots(ctx.http)
    missing: list[str] = []

    step("Checking SEC filings")
    sec = sec_entity(ctx.http, query)
    # the firm's own SEC entity names it; a sponsor or fund-family match only lends its CIK / state
    name = sec["name"] if sec and sec.get("match") == "exact" else query
    from tripwire.sources.edgar_universe import is_excluded

    tickers = (sec or {}).get("tickers") or [None]
    probes = [Company(name=n, source="edgar", cik=(sec or {}).get("cik"), ticker=t)
              for n in {query, name} for t in tickers]  # fmt: skip
    if not public and any(is_excluded(p, cfg.universe.exclude) for p in probes):
        return LookupResult(query, name, domain, (sec or {}).get("cik"), (sec or {}).get("state"), None,
                            False, "NOT A FIT",
                            ["On this config's exclude list (an existing customer or do-not-contact)."],
                            as_of=today.isoformat())  # fmt: skip
    if not sec:
        missing.append("SEC: no filer by this name, so no 8-K or Form D history by CIK")
    step("Finding the website")
    domain = (domain or (sec or {}).get("website") or "").lower() or None
    said = homepage(ctx.http, robots, domain) if domain else ""
    if not domain:
        domain, said = find_domain(ctx.http, robots, query, sec)
    if not domain:
        missing.append("domain: not found for free, so no careers page or newsroom")
    state = (sec or {}).get("state")
    us = None if not state else state in set(STATES.values()) | {"DC"}

    facts = [f"Name: {name}"]
    if sec:
        facts.append(f"SEC filer, SIC code {sec['sic']} ({sec['sic_text']}), state {state or '?'}")
    if said:
        facts.append(f"Own website says: {said}")
    firm_type, label = None, None
    step("Classifying the firm")
    try:
        label = (
            classify(ctx.llm, ["\n".join(facts)], bucket="discovery_haiku")[0] if ctx.llm else None
        )
    except SpendCapExceeded:
        missing.append("firm type: the per-lookup Claude cap was reached")
    if label:
        firm_type = label.firm_type
        us = label.us_hq if us is None else us
    res = LookupResult(query, name, domain, sec["cik"] if sec else None, state, firm_type, False, "", [],
                       as_of=today.isoformat())  # fmt: skip
    if firm_type in ("cre_broker", "title_or_insurance", "non_cre") or us is False:
        # no need to look for signals at a company that can't fit
        res.verdict, res.reasons = verdict(fit_gate=False, fit_reason="", firm_type=firm_type, us=us,
                                           tier=None, has_us_signal=False, score=None, b_cutoff=0)  # fmt: skip
        if label:
            res.reasons.append(f"Why: {label.reason}.")
        res.could_not_check = missing + timed_out_notes(ctx.http)
        res.cost_usd = round(ctx.spend.claude_usd, 4)
        return res

    own_cik = (
        sec["cik"] if sec and sec.get("match") == "exact" else None
    )  # an adviser files no 8-Ks
    c = Company(name=name, source="seed", cik=own_cik, domain=domain,
                domain_via="given" if domain else None, hq_state=state if us else state,
                company_type=firm_type if firm_type in cfg.fit.company_types else None,
                sic=(sec or {}).get("sic"), street_zip=(sec or {}).get("street_zip"))  # fmt: skip
    step_enrich(ctx, [c])
    con = db.connect(DB_PATH)
    try:
        db.replace_companies(con, scratch.name, company_rows(ctx, [c]))
        db.upsert_config(con, scratch)
        for t in ("raw_events", "raw_hiring_checks", "raw_job_postings"):
            con.execute(f"delete from bronze.{t} where config_name = ?", [scratch.name])
    finally:
        con.close()
    step("Reading the careers board")
    hiring_ok = False
    try:
        hr = step_hiring(ctx, [c])[0]
        hiring_ok = hr.status == "checked"
        if not hiring_ok:
            missing.append(f"hiring: {hr.reason or hr.status}")
    except SpendCapExceeded:
        missing.append("hiring: the per-lookup Claude cap was reached")
    step("Reading filings and news")
    try:
        step_events(ctx, [c])
        missing += news_notes(ctx.event_errors, ctx.newsroom_status.get(c.key), domain)
    except SpendCapExceeded:
        missing.append("news / filings: the per-lookup Claude cap was reached")
    news = ctx.newsroom_status.get(c.key)  # a public firm's news arrives as 8-K filings instead
    checks = {"sec": sec is not None, "website": bool(domain), "hiring": hiring_ok,
              "news": news == "read" or (news == "covered_by_8k" and not ctx.event_errors)}  # fmt: skip
    step("Scoring")
    run_dbt("run", scratch.name, select="stg_companies stg_events stg_event_signals stg_job_postings "
            "stg_hiring_checks account_fit account_signals account_signal_points account_timing "
            "account_scores account_explanations")  # fmt: skip
    con = db.connect(DB_PATH)
    try:
        sc = _scored(con, scratch.name)
    finally:
        con.close()
    _finish(cfg, res, sc, scratch.name, firm_type, us)
    if label and res.verdict != "PURSUE NOW":
        res.reasons.append(f"Type: {TYPE_WORDS.get(firm_type, firm_type)} ({label.reason}).")
    res.could_not_check = missing + timed_out_notes(ctx.http)
    res.cost_usd = round(ctx.spend.claude_usd, 4)
    apply_confidence(res, checks)
    return res


LOW_CONFIDENCE = "LOW CONFIDENCE"
CHECK_WORDS = {
    "sec": "SEC filings",
    "website": "website",
    "hiring": "job board",
    "news": "news",
}


def news_notes(
    errors: dict[str, int], newsroom_status: str | None, domain: str | None
) -> list[str]:
    """What couldn't be checked in filings and news: real failures only (count > 0), and a missing
    newsroom said plainly. Items the newsroom reader dropped (too old, no date on the page) are
    filters working, not failures, and never show here."""
    notes = [f"news / filings: {k} ({n})" for k, n in errors.items() if n > 0]
    if newsroom_status == "not_found":
        notes.append(f"newsroom: no news page found on {domain}")
    elif newsroom_status == "error":
        notes.append("newsroom: the news page couldn't be read")
    return notes


def apply_confidence(res: LookupResult, checks: dict[str, bool]) -> None:
    """When most sources couldn't be checked, no normal verdict: "LOW CONFIDENCE", saying which.
    The score stays visible, but a WATCH built on one source of four isn't a WATCH."""
    res.checks = checks
    failed = [k for k, ok in checks.items() if not ok]
    if checks and len(failed) * 2 > len(checks):
        missing = ", ".join(CHECK_WORDS.get(k, k) for k in failed)
        res.reasons = [
            f"Low confidence: most sources couldn't be checked ({missing})."
        ] + res.reasons
        res.verdict = LOW_CONFIDENCE


def timed_out_notes(http) -> list[str]:
    """One "couldn't check" line per host that ran past the total time limit."""
    return [f"timed out or unreachable: {host} gave no full answer within {http.total_timeout:g}s, so it was skipped ({url})"
            for host, url in http.timed_out.items()]  # fmt: skip


def render(r: LookupResult) -> str:
    lines = [f"{r.name}: {r.verdict}" + (" (cached)" if r.cached else "")]
    lines += [f"  - {x}" for x in r.reasons[:3]]
    where = "in the universe" if r.in_universe else "not in the universe (looked up live)"
    lines.append(
        f"  {where}; domain {r.domain or '?'}; SEC CIK {r.cik or '-'}; HQ {r.hq_state or '?'}"
    )
    if r.score is not None:
        lines.append(
            f"  Score {r.display_score} (tier {r.tier}); would rank #{r.rank_today} of {r.out_of} today"
        )
    for s in r.signals:
        lines.append(
            f"  {s.type}: {s.text[:110]} ({', '.join(x for x in (s.amount, s.date) if x)}) {s.url} +{s.points}"
        )
    if r.hiring_roles:
        lines.append("  Hiring: " + "; ".join(r.hiring_roles))
    if r.could_not_check:
        lines.append("  What I couldn't check:")
        lines += [f"    - {x}" for x in r.could_not_check]
    lines.append(f"  {r.seconds}s, Claude ${r.cost_usd:.4f}, Apollo 0")
    return "\n".join(lines)
