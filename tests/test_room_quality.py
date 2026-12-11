"""Room-quality rules: no question twice across the 25 cards, follow-ups that stay on the opener's
pain, drafts that only name roles / numbers / officers from the firm's own signals, interim officers
called interim, and filing words swapped for spoken ones. Made-up firms, no network, no model."""

from tripwire.llm.copy import CopyContext, Ledger, check_followup, spoken, template_followup
from tripwire.room_check import Card, card_problems, room_problems


def test_a_question_on_two_cards_fails_the_room_check():
    q = "How does reporting across the portfolio get put together today?"
    cards = [Card("Acme", [f"Acme is hiring a Data Engineer. {q}"], roles=["Data Engineer"]),
             Card("Zenith", [f"Zenith is hiring a Data Analyst. {q}"], roles=["Data Analyst"])]  # fmt: skip
    assert any("2 cards" in p for p in room_problems(cards))
    assert room_problems(cards[:1]) == []


def test_drafts_only_name_roles_and_numbers_in_the_firms_signals():
    c = Card("Acme", ["Acme is hiring a Lead Software Engineer in Malvern, PA. How is reporting going?"],
             roles=["Senior Data Scientist"], source="Senior Data Scientist")  # fmt: skip
    assert any("not in its hiring signals" in p for p in card_problems(c))
    reworded = Card("Acme", ["Acme is hiring a Machine Learning engineer. What slows reporting?"],
                    roles=["Senior Engineer - Machine Learning"])  # fmt: skip
    assert card_problems(reworded) == []  # same role, words in another order
    money = Card("Acme", ["Acme bought a building for $95M. How is the team?"], source="paid $90M")
    assert any("numbers not in its signals" in p for p in card_problems(money))


def test_an_interim_officer_is_interim_and_holds_the_seat():
    leaders = ["New Interim Chief Financial Officer and Treasurer"]
    bad = Card("Acme", ["Acme announced a new Chief Financial Officer on August 11, 2026. How is the "
                        "team covering deal work until that seat is filled?"], leaders=leaders,
               source="August 11, 2026")  # fmt: skip
    problems = card_problems(bad)
    assert any("interim" in p for p in problems) and any("seat" in p for p in problems)
    good = Card("Acme", ["Acme announced a new interim Chief Financial Officer on August 11, 2026."],
                leaders=leaders, source="August 11, 2026")  # fmt: skip
    assert card_problems(good) == []


def test_follow_ups_never_ask_about_recruiting_or_reuse_a_question():
    ctx = CopyContext("Acme", "Acme is hiring a Property Accountant in Jacksonville, FL.")
    fact = "Acme is hiring a Property Accountant in Jacksonville, FL."
    opener = "Acme bought a center for $96M. Is reporting keeping pace?"
    recruiting = f"{fact} What does your team look for first when filling a role like that?"
    assert any("recruiting" in p for p in check_followup(recruiting, opener, fact, ctx))
    ledger = Ledger()
    first = template_followup(fact, "fallback_deal", ledger)
    ledger.add_questions(first)
    second = template_followup(fact, "fallback_deal", ledger)
    assert first.split(". ", 1)[1] != second.split(". ", 1)[1]
    ctx.ledger = ledger
    assert any("already used" in p for p in check_followup(first, opener, fact, ctx))


def test_filing_words_become_spoken_words_and_keep_the_numbers():
    assert spoken("Acme owned or held interests in 212 income-producing US properties as of "
                  "December 31, 2025.") == "Acme has stakes in 212 US properties."  # fmt: skip
    assert spoken("Acme sold an approximately 29% noncontrolling interest for $475 million.") == (
        "Acme sold about a 29% minority stake for $475 million."
    )
