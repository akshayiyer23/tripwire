"""The lookup's source fixes, on made-up firms and fake HTTP (no network):
Workday URLs of every shape and its rate limits, SEC matching beyond exact legal names, newsroom
notes that only report real failures, and "low confidence" when most sources can't be checked."""

import json

import pytest

from tripwire import http as http_mod
from tripwire import lookup as lk
from tripwire.events import EventCollector
from tripwire.http import Response
from tripwire.sources import job_boards as jb
from tripwire.sources.careers import detect_ats

# -- Workday ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "want"),
    [
        (
            "https://acme.wd1.myworkdayjobs.com/External",
            ("acme.wd1.myworkdayjobs.com", "acme", "External"),
        ),
        (
            "https://acme.wd5.myworkdayjobs.com/en-US/External/login",
            ("acme.wd5.myworkdayjobs.com", "acme", "External"),
        ),
        (
            "https://acme.wd503.myworkdayjobs.com/fr-CA/Acme_Careers/job/Austin-TX/Analyst_R1",
            ("acme.wd503.myworkdayjobs.com", "acme", "Acme_Careers"),
        ),
        (
            "https://acme.wd1.myworkdayjobs.com/en/External/assets/logo",
            ("acme.wd1.myworkdayjobs.com", "acme", "External"),
        ),
        (
            "https://wd1.myworkdaysite.com/en-US/recruiting/acmeco/AcmeCareers/login",
            ("wd1.myworkdaysite.com", "acmeco", "AcmeCareers"),
        ),
        (
            "https:\\/\\/acme.wd1.myworkdayjobs.com\\/en-US\\/External\\/",
            ("acme.wd1.myworkdayjobs.com", "acme", "External"),
        ),
        ("https://acme.wd1.myworkdayjobs.com/en-US/", None),  # no site name
        ("https://acme.wd1.myworkdayjobs.com/assets/logo", None),
        ("https://wd1.myworkdaysite.com/en-US/acmeco", None),
        ("https://example.com/careers", None),
    ],
)
def test_workday_board_reads_every_url_shape(url, want):
    assert jb.workday_board(url) == want


def test_detector_finds_escaped_links_and_skips_logo_links():
    page = '<img src="https://acme.wd1.myworkdayjobs.com/assets/logo"><script>u="https:\\/\\/acme.wd1.myworkdayjobs.com\\/en-US\\/Acme_Jobs\\/login"</script>'
    assert detect_ats(page) == [("workday", "https://acme.wd1.myworkdayjobs.com/Acme_Jobs")]
    site = '<a href="https://wd5.myworkdaysite.com/en-US/recruiting/acmeco/AcmeCareers">Jobs</a>'
    assert detect_ats(site) == [
        ("workday", "https://wd5.myworkdaysite.com/recruiting/acmeco/AcmeCareers")
    ]


class FakeHttp:
    def __init__(self, pages):
        self.pages, self.posts = pages, []

    def post(self, url, **kw):
        self.posts.append((url, kw["json_body"]))
        return Response(200, json.dumps(self.pages.pop(0)), url, False)


class AllowAll:
    def allowed(self, url):
        return True


def test_workday_feed_works_for_a_tenant_in_the_path(monkeypatch):
    http = FakeHttp(
        [
            {
                "total": 1,
                "jobPostings": [
                    {
                        "title": "Acquisitions Analyst",
                        "externalPath": "/job/Austin-TX/Analyst_R1",
                        "postedOn": "Posted Today",
                    }
                ],
            }
        ]
    )
    reader = jb.BoardReader(http, AllowAll())
    jobs, url = reader.read(
        "workday", "https://wd1.myworkdaysite.com/recruiting/acmeco/AcmeCareers"
    )
    assert url == "https://wd1.myworkdaysite.com/wday/cxs/acmeco/AcmeCareers/jobs"
    assert (
        jobs[0].url
        == "https://wd1.myworkdaysite.com/recruiting/acmeco/AcmeCareers/job/Austin-TX/Analyst_R1"
    )


def test_workday_is_never_hit_faster_than_its_floor_even_when_a_run_asks():
    assert http_mod._host_group("https://acme.wd1.myworkdayjobs.com/x") == "myworkdayjobs.com"
    assert (
        http_mod._host_group("https://other.wd5.myworkdayjobs.com/x") == "myworkdayjobs.com"
    )  # one budget for all tenants
    slept = []
    limiter = http_mod._RateLimiter({})  # {} = "1 per second everywhere"
    real_sleep, http_mod.time.sleep = http_mod.time.sleep, slept.append
    try:
        limiter.wait("myworkdayjobs.com")
        limiter.wait("myworkdayjobs.com")
    finally:
        http_mod.time.sleep = real_sleep
    assert slept and slept[-1] > 1.5  # 0.5 requests a second: ~2 s apart


def test_a_429_backs_off_for_seconds_not_a_moment(monkeypatch, tmp_path):
    import httpx

    client = http_mod.HttpClient(tmp_path, "test agent")
    statuses = iter([429, 429, 200])
    monkeypatch.setattr(client, "_fetch", lambda *a: httpx.Response(next(statuses), text="{}"))
    slept = []
    monkeypatch.setattr(http_mod.time, "sleep", slept.append)
    monkeypatch.setattr(client._limiter, "wait", lambda g: None)
    assert (
        client._send_with_retries(
            "POST", "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/X/jobs", None, {}, {}
        ).status_code
        == 200
    )
    assert slept == [5.0, 10.0]


# -- SEC matching ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "entity", "rank"),
    [
        ("acme residential", "acme residential holdings", 0),  # the firm itself
        ("acme", "acme advisers", 1),  # its adviser entity
        ("acme", "acme real estate partners", 1),
        ("acme", "acme capital management", 1),
        ("acme", "acme 2021 investors", 2),  # a fund vehicle
        ("acme", "acme value add fund iii", 2),
        ("notion", "notion capital iii", 2),  # a different firm's fund: never the firm
        ("acme", "acmeco properties", None),  # a different name
        ("acme", "acme widgets", None),  # shares the word, not a sponsor
    ],
)
def test_match_rank(query, entity, rank):
    assert lk.match_rank(query, entity) == rank


def test_edgar_tags_come_off_before_matching():
    assert lk.edgar_name("ACME ADVISERS LLC                       /ADV") == "ACME ADVISERS LLC"
    assert lk.edgar_name("ACME HOLDINGS, INC. (ACMH)") == "ACME HOLDINGS, INC."
    assert lk.edgar_name("ACME REALTY CORP /MD/") == "ACME REALTY CORP"


def test_names_lose_only_legal_forms_and_never_get_down_to_one_word():
    assert lk.name_variants("Acme Property Company") == ["Acme Property Company", "Acme Property"]
    assert lk.name_variants("Harbor Group International") == [
        "Harbor Group International"
    ]  # brand words stay
    assert lk.name_variants("Related Companies") == ["Related Companies"]  # never "Related"


class FakeEdgar:
    """EDGAR company search + submissions, from a dict of {cik: (name, state, recent filing date)}."""

    def __init__(self, entities, search=None):
        self.entities, self.search = entities, search or {}

    def get(self, url, params=None, **kw):
        if "search-index" in url:
            hits = [
                {"_id": cik, "_source": {"entity": self.entities[cik][0]}}
                for cik in self.search.get(params["keysTyped"], [])
            ]
            return Response(200, json.dumps({"hits": {"hits": hits}}), url, False)
        cik = url.split("CIK")[1].split(".")[0].lstrip("0")
        name, state, recent = self.entities[cik]
        body = {
            "name": name,
            "addresses": {"business": {"stateOrCountry": state}},
            "filings": {"recent": {"filingDate": [recent]}},
        }
        return Response(200, json.dumps(body), url, False)


RECENT = "2026-10-01"


def test_a_sponsor_entity_is_matched_when_the_firm_files_under_a_longer_name():
    edgar = FakeEdgar(
        {
            "1": ("Acme 2021 Investors, LLC", "SC", RECENT),
            "2": ("ACME ADVISERS LLC /ADV", "SC", RECENT),
        },
        {"Acme": ["1", "2"]},
    )
    e = lk.sec_entity(edgar, "Acme")
    assert (e["match"], e["cik"], e["state"]) == ("sponsor", "0000000002", "SC")


def test_two_different_firms_answering_to_the_name_is_no_match():
    edgar = FakeEdgar(
        {"1": ("Acme Capital Management", "TX", RECENT), "2": ("Acme Partners LLC", "NY", RECENT)},
        {"Acme": ["1", "2"]},
    )
    assert lk.sec_entity(edgar, "Acme") is None


def test_only_funds_file_gives_the_state_most_of_them_share_and_no_cik():
    edgar = FakeEdgar(
        {
            "1": ("Acme Value Fund I, L.P.", "VA", RECENT),
            "2": ("Acme Value Fund II, L.P.", "VA", RECENT),
            "3": ("Acme Value Offshore Fund Ltd", "E9", RECENT),
        },
        {"Acme Value": ["1", "2", "3"]},
    )
    e = lk.sec_entity(edgar, "Acme Value")
    assert (e["match"], e["cik"], e["state"]) == ("family", None, "VA")


def test_a_shorter_name_never_matches_a_different_firm():
    # "Acme Group International" must not become "Acme Group, Inc." (another firm)
    edgar = FakeEdgar({"1": ("Acme Group, Inc.", "NH", RECENT)}, {"Acme Group": ["1"]})
    assert lk.sec_entity(edgar, "Acme Group International") is None


# -- newsroom notes --------------------------------------------------------------------------------


def test_dropped_newsroom_items_are_never_reported_as_failures(monkeypatch):
    from tripwire.config import Config, Seller
    from tripwire.models import Company

    col = EventCollector(Config(name="t", seller=Seller(pitch="x")), http=None, llm=object())
    monkeypatch.setattr(lk, "PROGRESS", False)
    import tripwire.events as ev

    monkeypatch.setattr(
        ev.newsroom, "find_newsroom", lambda *a: ("https://acme.com/news", "<html>")
    )
    monkeypatch.setattr(
        ev.newsroom,
        "read_newsroom",
        lambda *a: ([], {"older_than_window": 0, "no_date_on_page": 3}),
    )
    c = Company(name="Acme", source="seed", domain="acme.com")
    col._newsroom(c)
    assert dict(col.errors) == {}  # nothing broke
    assert dict(col.dropped) == {"newsroom_no_date_on_page": 3}  # zero counts never recorded
    assert col.newsroom[c.key] == "read"


def test_news_notes_say_only_what_really_failed():
    assert lk.news_notes({"newsroom_older_than_window": 0}, "read", "acme.com") == []
    assert lk.news_notes({"error:ReadTimeout": 2}, "read", "acme.com") == [
        "news / filings: error:ReadTimeout (2)"
    ]
    assert lk.news_notes({}, "not_found", "acme.com") == [
        "newsroom: no news page found on acme.com"
    ]


# -- low confidence --------------------------------------------------------------------------------


def _res():
    return lk.LookupResult(
        "Acme", "Acme", "acme.com", None, "TX", "reit", False, "WATCH", ["Fits the profile."]
    )


def test_most_checks_failing_means_low_confidence_not_a_verdict():
    r = _res()
    lk.apply_confidence(r, {"sec": False, "website": True, "hiring": False, "news": False})
    assert r.verdict == "LOW CONFIDENCE"
    assert (
        r.reasons[0]
        == "Low confidence: most sources couldn't be checked (SEC filings, job board, news)."
    )


def test_half_or_more_checked_keeps_the_normal_verdict():
    r = _res()
    lk.apply_confidence(r, {"sec": False, "website": True, "hiring": False, "news": True})
    assert r.verdict == "WATCH" and r.checks["website"] is True
    r2 = _res()
    lk.apply_confidence(r2, {})  # a tracked firm: no live checks to judge
    assert r2.verdict == "WATCH"


def test_a_public_firms_news_counts_as_covered_by_its_8ks():
    from tripwire.config import Config, Seller
    from tripwire.models import Company

    col = EventCollector(Config(name="t", seller=Seller(pitch="x")), http=None, llm=None)
    col.cfg.sources.form_d = False
    col.cfg.sources.wire_rss = False
    public = Company(name="Acme REIT", source="edgar", cik="0000000001", domain="acme.com")
    col.run([public])
    assert col.newsroom[public.key] == "covered_by_8k"  # not "failed": its press releases are 8-Ks


# -- website finder ---------------------------------------------------------------------------------


def test_name_guesses_never_use_one_word_alone():
    assert lk.name_domains("Acme Property Company") == ["acmeproperty.com", "apc.com"]
    assert lk.name_domains("Greystar") == []  # "lincoln.com"-style single words are never guessed


def test_a_guessed_site_counts_only_if_its_title_names_the_firm_and_reads_like_real_estate():
    assert lk.site_names_firm("Acme Property Company", "Commercial Real Estate Services | Acme")
    assert not lk.site_names_firm(
        "Acme Property Company", "Acme: luxury SUVs and sedans"
    )  # same word, cars
    assert not lk.site_names_firm("Acme Property Company", "")  # a parked domain
    assert not lk.site_names_firm("Acme Property Company", "Industrial real estate | Bolt Partners")


class FakePages:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url, **kw):
        body = self.pages.get(url.rstrip("/").removeprefix("https://"))
        return Response(200 if body is not None else 404, body or "", url, False)


def test_finder_uses_the_firms_own_8ks_only_for_its_exact_sec_entity(monkeypatch):
    import tripwire.sources.domains as dm

    monkeypatch.setattr(
        dm, "domains_from_8ks", lambda http, cik: [("acme.com", "https://www.sec.gov/x")]
    )
    pages = FakePages({"acme.com": "<title>Acme Realty</title>"})
    exact = {"match": "exact", "cik": "0000000001", "name": "Acme Realty Corp", "tickers": ["ACME"]}
    assert lk.find_domain(pages, AllowAll(), "Acme Realty Corp", exact)[0] == "acme.com"
    sponsor = {**exact, "match": "sponsor"}  # an adviser's 8-Ks (if any) aren't the firm's site
    assert lk.find_domain(pages, AllowAll(), "Acme Realty Corp", sponsor)[0] is None


def test_finder_accepts_initials_when_the_title_confirms_them():
    pages = FakePages(
        {
            "apc.com": "<title>Global Commercial Real Estate | Acme</title>",
            "acmeproperty.com": "<title></title>",
        }
    )
    assert lk.find_domain(pages, AllowAll(), "Acme Property Company")[0] == "apc.com"


def test_a_big_workday_board_is_bounded_and_searched_for_scoring_roles(monkeypatch):
    monkeypatch.setenv("TRIPWIRE_WORKDAY_MAX_PAGES", "2")
    full = {
        "total": 1343,
        "jobPostings": [
            {"title": f"Leasing Agent {i}", "externalPath": f"/job/x/{i}"} for i in range(20)
        ],
    }

    class Http:
        def __init__(self):
            self.bodies = []

        def post(self, url, **kw):
            self.bodies.append(kw["json_body"])
            q = kw["json_body"]["searchText"]
            if q:
                body = {
                    "total": 3,
                    "jobPostings": [{"title": f"Analyst, {q}", "externalPath": f"/job/{q}"}],
                }
            else:
                off = kw["json_body"]["offset"]
                body = {
                    **full,
                    "jobPostings": [
                        {**j, "externalPath": j["externalPath"] + f"-{off}"}
                        for j in full["jobPostings"]
                    ],
                }
            return Response(200, json.dumps(body), url, False)

    http = Http()
    jobs, _ = jb.BoardReader(http, AllowAll()).read(
        "workday", "https://acme.wd1.myworkdayjobs.com/External"
    )
    assert [b["offset"] for b in http.bodies if not b["searchText"]] == [0, 20]  # 2 pages, not 50
    assert [b["searchText"] for b in http.bodies if b["searchText"]] == list(
        jb.WORKDAY_SEARCH_WORDS
    )
    assert "Analyst, acquisitions" in {j.title for j in jobs} and len(jobs) == 40 + len(
        jb.WORKDAY_SEARCH_WORDS
    )


def test_the_worker_bounds_workday_for_lookups():
    from tripwire import worker

    assert worker.LOOKUP_ENV["TRIPWIRE_WORKDAY_MAX_PAGES"] == "12"


def test_a_lookup_confirms_only_the_newest_filings_at_an_office(monkeypatch):
    from datetime import date

    from tripwire.sources import form_d

    monkeypatch.setenv("TRIPWIRE_FORM_D_MAX_FILINGS", "3")
    hits = [
        {
            "_id": f"000{i}:x",
            "_source": {"ciks": ["1"], "file_date": f"2026-0{i % 9 + 1}-01", "form": "D"},
        }
        for i in range(40)
    ]
    monkeypatch.setattr(form_d, "_search", lambda http, q, today, days: hits)
    fetched = []

    class Http:
        def get(self, url, **kw):
            fetched.append(url)
            return Response(404, "", url, False)

    form_d.filings_at_address(Http(), ("465 Meeting Street", "29403"), date(2026, 12, 1))
    assert len(fetched) == 3  # not 40 document fetches


def test_the_worker_caps_form_d_for_lookups():
    from tripwire import worker

    assert worker.LOOKUP_ENV["TRIPWIRE_FORM_D_MAX_FILINGS"] == "25"
