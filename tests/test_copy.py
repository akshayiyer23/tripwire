"""The copy layer's rules, with fictional firms. No network, no model: a fake LLM plays back answers."""

from tripwire.llm import copy as C
from tripwire.llm.copy import CopyContext, Lead

FIRM = "Acme Harbor Realty Trust, Inc."
SOURCE = (
    "Acme Harbor Realty Trust's 12-property industrial acquisition is located across Ohio and "
    "Indiana. Acme Harbor Realty Trust closed the deal for $240 million. "
    "more deals to screen and underwrite and more IC memos, with the same team"
)
CTX = CopyContext(FIRM, SOURCE)
GOOD = (
    "Acme Harbor's 12-property industrial acquisition across Ohio and Indiana just closed. "
    "With more deals to screen and more IC memos for the same team, is underwriting volume "
    "stretching things yet?"
)


def test_good_opener_passes_every_check():
    assert C.check_opener(GOOD, CTX) == []


def test_banned_words_and_phrases():
    assert C.banned_hits("We can streamline this and unlock value") == ["streamline", "unlock"]
    assert C.banned_hits("Our AI platform can help your team keep pace") == [
        "AI platform",
        "help your team",
        "keep pace",
    ]
    assert C.banned_hits("the leverage-neutral basis") == []  # a compound isn't the word
    bad = GOOD.replace("more deals to screen", "a game changer with more deals to screen")
    assert any("game changer" in p for p in C.check_opener(bad, CTX))


def test_em_dash_exclamation_emoji_colon_are_rejected():
    assert "em dash" in C.style_problems("Acme closed a fund \u2014 nice")
    assert "em dash" in C.style_problems("Acme closed a fund - nice")
    assert "exclamation mark" in C.style_problems("Acme closed a fund!")
    assert "emoji" in C.style_problems("Acme closed a fund \U0001f680")
    assert "colon reveal" in C.style_problems("Here is the thing: it works")
    assert "colon reveal" not in C.style_problems("Call at 9:30")


def test_patterns_contrast_rhetorical_flattery_feature_list():
    assert "'not X, it's Y' contrast" in C.style_problems("It's not more people, it's better tools")
    assert "rhetorical setup" in C.style_problems("What if underwriting took a day?")
    assert "flattery" in C.style_problems("Congrats on the close")
    s2 = "We do screening, IC memos, and asset reporting."
    assert "feature list" in C.style_problems(s2, sentence2=s2)


def test_word_count_range():
    short = "Acme Harbor closed a 12-property deal in Ohio. Stretching the team?"
    assert any("words, need 25-45" in p for p in C.check_opener(short, CTX))
    long = GOOD.replace(
        "team, is",
        "team, and most firms we talk to find that it gets a little harder every single quarter, is",
    )
    assert any("words, need 25-45" in p for p in C.check_opener(long, CTX))
    assert C.word_count("Acme's $240 million, 12-property deal") == 5


def test_exactly_two_sentences():
    three = GOOD.replace(" With more", " It closed. With more")
    assert "3 sentences, need 2" in C.check_opener(three, CTX)
    assert C.sentence_count("Acme bought U.S. warehouses in St. Louis. Is that a lot?") == 2


def test_starts_with_firm_or_reader_never_i():
    opener = "I saw that " + GOOD[0].lower() + GOOD[1:]
    assert "starts with I/We" in C.check_opener(opener, CTX)


def test_portability_fails_when_sentence_one_fits_any_firm():
    generic = (
        "Acme Harbor is growing its portfolio and adding new assets this year. That usually "
        "means more deals to screen and more IC memos for the same team, so is that stretching things?"
    )
    problems = C.check_opener(generic, CTX)
    assert "portability: sentence 1 works for any firm" in problems
    # Swapping the firm's name out of the good opener still leaves Ohio / Indiana / 12-property.
    assert C.specific_tokens(C.strip_firm(C.sentences(GOOD)[0], FIRM), SOURCE)


def test_numbers_must_be_in_source():
    made_up = GOOD.replace("12-property", "15-property")
    assert "number not in source" in C.check_opener(made_up, CTX)
    ok, problems = C.facts_supported("Acme bought in Kentucky", SOURCE, FIRM)
    assert not ok and "'Kentucky' not in source" in problems


def test_names_with_possessives_and_hyphens_are_checked_word_by_word():
    ok, _ = C.facts_supported("Acme Harbor's Ohio-based team", SOURCE, FIRM)
    assert ok


def test_display_name_and_variants():
    assert C.display_name("SIMON PROPERTY GROUP INC.") == "Simon Property Group"
    assert C.display_name("Empire State Realty Trust, Inc.") == "Empire State Realty Trust"
    assert "Acme" in C.firm_variants(FIRM)


def test_followup_must_add_a_new_fact():
    new_fact = "Acme Harbor Realty Trust closed the deal for $240 million."
    ctx = CopyContext(FIRM, SOURCE)
    good = "The deal closed at $240 million. How is the team splitting the extra underwriting?"
    assert C.check_followup(good, GOOD, new_fact, ctx) == []
    repeat = "Acme Harbor's industrial deal across Ohio is a lot to digest. Still on schedule?"
    assert "adds no new fact" in C.check_followup(repeat, GOOD, new_fact, ctx)
    banned = "Just following up: the deal closed at $240 million. Still on schedule?"
    problems = C.check_followup(banned, GOOD, new_fact, ctx)
    assert "banned start: 'just following up'" in problems and "colon reveal" in problems
    presumes = "The deal closed at $240 million, which fits what you mentioned. Still on schedule?"
    assert "presumes a reply that never happened" in C.check_followup(presumes, GOOD, new_fact, ctx)
    long = "The deal " + "really " * 40 + "closed at $240 million. Ok?"
    assert any("need under 40" in p for p in C.check_followup(long, GOOD, new_fact, ctx))


# -- the judge and the fallback paths, with a fake model --------------------------------------


class FakeLLM:
    """Answers by output type, in order: writer versions, judge grades, rewrite, follow-up."""

    def __init__(self, versions, grades, rewrite=None):
        self.versions, self.grades, self.rewrite = versions, grades, rewrite
        self.calls = []

    def parse(self, *, bucket, system, user, output_model, max_tokens, **_):
        self.calls.append(output_model.__name__)
        if output_model is C.Versions:
            if system == C.REWRITE_SYSTEM:
                return C.Versions(versions=[C.Version(version="R", text=self.rewrite or "")])
            return C.Versions(versions=[C.Version(version=v, text=t) for v, t in self.versions])
        if output_model is C.Grades:
            return C.Grades(grades=[self.grades.pop(0)])
        raise AssertionError(output_model)


def _grade(version, text, score):
    phrase = text.split(",")[0]
    sc = C.Score(score=score, quote=phrase)
    return C.Grade(
        version=version, specific=sc, tone=sc, pain_fit=sc, easy_answer=sc, plain_talk=sc
    )


LEAD = Lead("A", "Acme Harbor Realty Trust's 12-property industrial acquisition is located across "
            "Ohio and Indiana.", "https://example.com/a", "2026-11-01", "deal_fund",
            C.PAIN_QUESTIONS["deal_fund"])  # fmt: skip


def test_first_pass_when_judge_scores_4_plus():
    llm = FakeLLM([("A", GOOD)], [_grade("A", GOOD, 5)])
    res = C.write_opener(llm, CTX, "Head of Acquisitions", [LEAD])
    assert res.path == "first_pass" and res.best.text == GOOD


def test_rewrite_then_template_when_the_judge_keeps_failing():
    llm = FakeLLM([("A", GOOD)], [_grade("A", GOOD, 3), _grade("R", GOOD, 3)], rewrite=GOOD)
    res = C.write_opener(llm, CTX, "Head of Acquisitions", [LEAD])
    assert res.path == "template"
    assert res.best.text.startswith("Acme Harbor Realty Trust's 12-property")
    assert llm.calls == ["Versions", "Grades", "Versions", "Grades"]
    assert res.runner_up is not None  # the best scored draft is kept for comparison


def test_rewrite_path_when_rewrite_passes():
    llm = FakeLLM([("A", GOOD)], [_grade("A", GOOD, 3), _grade("R", GOOD, 5)], rewrite=GOOD)
    assert C.write_opener(llm, CTX, "Head of Acquisitions", [LEAD]).path == "rewrite"


def test_judge_quote_must_be_in_the_opener():
    bogus = C.Score(score=5, quote="a phrase the opener never says")
    g = C.Grade(
        version="A", specific=bogus, tone=bogus, pain_fit=bogus, easy_answer=bogus, plain_talk=bogus
    )
    d = C.Draft("A", GOOD)
    C.grade(FakeLLM([], [g]), CTX, "CIO", [d])
    assert d.scores["specific"] == 3 and not d.passes_judge


def test_version_failing_checks_is_never_graded_or_picked():
    bad = GOOD + " Thanks!"
    llm = FakeLLM([("A", bad)], [_grade("R", GOOD, 5)], rewrite=GOOD)
    res = C.write_opener(llm, CTX, "CIO", [LEAD])
    assert res.path == "rewrite" and "!" not in res.best.text


def test_template_drops_asides_so_it_fits():
    t = C.template_opener(
        "Acme Fund raised $168.1M since its prior Form D ($417.0M sold so far)", "deal_fund"
    )
    assert "(" not in t and C.word_count(t) <= 45


def test_judge_passes_on_average_4_with_nothing_below_3():
    d = C.Draft(
        "A",
        GOOD,
        scores={"specific": 5, "tone": 4, "pain_fit": 4, "easy_answer": 3, "plain_talk": 4},
    )
    assert d.passes_judge  # avg 4.0, min 3, plain talk 4
    d.scores["easy_answer"] = 2
    assert not d.passes_judge  # one score below 3
    d.scores.update(specific=4, easy_answer=3, pain_fit=3)
    assert not d.passes_judge  # avg 3.6
    d.scores.update(specific=5, tone=5, pain_fit=5, easy_answer=5, plain_talk=3)
    assert not d.passes_judge  # avg 4.6, but plain talk must be 4+


def test_no_two_openers_share_sentence_2_phrasing():
    ledger = C.Ledger()
    ledger.add(GOOD)
    ctx = CopyContext(FIRM, SOURCE, ledger)
    problems = C.check_opener(GOOD, ctx)
    assert any(p.startswith("sentence 2 repeats another opener") for p in problems)


def test_usually_means_allowed_once():
    ledger = C.Ledger()
    assert ledger.problems("That usually means more work, so is it a squeeze?") == []
    ledger.add("Acme closed a deal. That usually means more work, so is it a squeeze?")
    assert "'usually means' already used" in ledger.problems("This usually means a backlog, right?")


def test_template_variants_never_repeat_each_other():
    for key, options in C.PAIN_QUESTIONS.items():
        assert sum(bool(C._USUALLY.search(o)) for o in options) <= 1, key
        for i, a in enumerate(options):
            for b in options[i + 1 :]:
                assert C.shared_phrase(a, b) is None, (key, a, b)
    ledger = C.Ledger()
    first = C.template_opener(LEAD.fact, "deal_fund", ledger)
    ledger.add(first)
    second = C.template_opener(LEAD.fact, "deal_fund", ledger)
    assert C.sentences(first)[1] != C.sentences(second)[1]
    assert ledger.problems(C.sentences(second)[1]) == []


def test_filing_jargon_is_rejected():
    assert "filing jargon" in C.style_problems("Acme raised $168.1M since its prior Form D.")
    assert "filing jargon" in C.style_problems("Acme's 8-K says it bought a portfolio.")
    assert "filing jargon" not in C.style_problems("Acme raised another $168.1M for its fund.")


def test_followup_may_not_repeat_a_5_word_phrase_from_the_opener():
    new_fact = "Acme Harbor Realty Trust closed the deal for $240 million."
    copycat = "The deal closed at $240 million, so is underwriting volume stretching things yet?"
    problems = C.check_followup(copycat, GOOD, new_fact, CopyContext(FIRM, SOURCE))
    assert any(p.startswith("repeats the opener") for p in problems)


def test_followup_states_facts_and_asks_an_open_question():
    new_fact = "Acme Harbor Realty Trust closed the deal for $240 million."
    ctx = CopyContext(FIRM, SOURCE)
    guess = "The $240 million deal is meant to ease underwriting. How is the team doing?"
    assert "guesses why something happened" in C.check_followup(guess, GOOD, new_fact, ctx)
    closed = "The deal closed at $240 million. Is the team stretched, yes or no?"
    problems = C.check_followup(closed, GOOD, new_fact, ctx)
    assert "asks for yes or no" in problems and "not an open question (How / What ...)" in problems
    t = C.template_followup(new_fact, "deal_fund")
    assert C.check_followup(t, GOOD, new_fact, ctx) == []


def test_sentence_start_words_are_not_names_but_places_still_need_a_source():
    src = "Acme bought land in Ohio"
    assert C.facts_supported(
        "Acme bought land in Ohio. Pulling numbers by hand is slow.", src, "Acme"
    )[0]
    assert not C.facts_supported("Kentucky land was bought.", src, "Acme")[0]
    assert not C.facts_supported(
        "Acme bought land. Pulling Kentucky numbers is slow.", src, "Acme"
    )[0]


def test_repeats_need_three_content_words():
    assert (
        C.shared_phrase(
            "piles on the same people so is that fine",
            "hands on the same people so is it",
            min_content=3,
        )
        is None
    )
    assert C.shared_phrase(
        "more deals to screen and more", "see more deals to screen and less", min_content=3
    )


def test_plain_talk_must_be_4_or_more():
    good = {"specific": 5, "tone": 5, "pain_fit": 5, "easy_answer": 5}
    assert C.Draft("A", GOOD, scores={**good, "plain_talk": 4}).passes_judge
    assert not C.Draft("A", GOOD, scores={**good, "plain_talk": 3}).passes_judge
    assert "plain_talk" in C.CRITERIA and "widens the pile" in C.JUDGE_SYSTEM


def test_openers_never_guess_a_motive():
    for guess in (
        "That often points to a backlog",
        "Hiring like that tends to follow growth",
        "It suggests the pipeline is full",
        "That often means more work",
        "This signals that deals are up",
        "It indicates growth",
        "It hints at more deals",
    ):
        text = f"Acme Harbor closed a 12-property deal in Ohio. {guess}, so is the team stretched?"
        assert any(p.startswith("guesses a motive") for p in C.check_opener(text, CTX)), guess


def test_template_questions_ask_without_guessing_and_fit_the_length():
    for pain, options in C.PAIN_QUESTIONS.items():
        for q in options:
            assert not C._OPENER_GUESS.search(q), q
        text = C.template_opener("Acme Harbor is hiring an Asset Manager in Chicago, IL.", pain)
        assert 25 <= C.word_count(text) <= 45, text


def test_locations_and_titles_read_cleanly():
    from tripwire.textfmt import nice_title, short_location

    assert short_location("Tonawanda, New York, United States, Northern America") == "Tonawanda, NY"
    assert short_location("Los Angeles, California") == "Los Angeles, CA"
    assert (
        short_location("HQ, 151 S. El Camino Dr., Beverly Hills, CA 90212, USA")
        == "Beverly Hills, CA"
    )
    assert short_location("NYC - Midtown") == "NYC"
    assert (
        nice_title("ACQUISITIONS & DEVELOPMENT MANAGER, MULTIFAMILY")
        == "Acquisitions & Development Manager, Multifamily"
    )
    assert nice_title("VP, REO ASSET MANAGEMENT") == "VP, REO Asset Management"
    assert nice_title("Senior Data Engineer") == "Senior Data Engineer"


def test_places_are_city_and_state_code():
    from tripwire.textfmt import long_place, short_states

    assert short_states("a warehouse in Cypress, Texas.") == "a warehouse in Cypress, TX."
    assert short_states("in Southfield, MI, US.") == "in Southfield, MI."
    assert (
        short_states("mostly in Florida, Georgia, and the Carolinas")
        == "mostly in Florida, Georgia, and the Carolinas"
    )
    text = "Prologis plans a $65 million warehouse in Cypress, Texas. Is the team stretched?"
    assert long_place(text) and any(
        p.startswith("write places as") for p in C.check_opener(text, CTX)
    )


def test_sentence_2_asks_one_neutral_question():
    for presumes in (
        "Reporting by hand across properties and systems is slowing your ops crew, so is it on the list?",
        "Each new deal adds another IC memo for the same team, and is that already stretching you?",
        "Hand-pulling numbers from separate tools gets slower with each new site, so is that draining your week?",
    ):
        assert C.question_problems(presumes), presumes
    assert (
        C.question_problems("Is underwriting volume stretching the deal team yet, or still fine?")
        == []
    )
    assert C.question_problems("That is a lot of work.") == ["sentence 2 is not a question"]


def test_a_firm_affiliate_needs_an_article():
    text = (
        "Kennedy Wilson affiliate acquired the 295-unit Owl Apartments in Seattle for $83 million. "
        "Is underwriting volume stretching the deal team yet, or is it still under control?"
    )
    assert any(p.startswith("needs an article") for p in C.check_opener(text, CTX))
    assert not C._BARE_UNIT.match("A Kennedy Wilson affiliate acquired the 295-unit Owl Apartments")


def test_every_template_question_is_one_neutral_question():
    for pain, options in C.PAIN_QUESTIONS.items():
        for q in options:
            assert C.question_problems(q) == [], (pain, q)


def test_leading_yes_no_questions_must_offer_the_other_answer():
    assert C.question_problems("Is your deal team already stretched thin by more underwriting?")
    assert C.question_problems(
        "Does your reporting get heavier each time new money goes out the door?"
    )
    assert (
        C.question_problems(
            "Is underwriting stretching the team yet, or is it still under control?"
        )
        == []
    )
    assert C.question_problems("How stretched is the deal team this month?") == []  # open question
