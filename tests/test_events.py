"""Stage 3 event logic: dates, Form D, 8-K sections, guardrails. No network."""

from datetime import date

import pytest

from tripwire.llm.classify_events import numbers_supported, title_supported
from tripwire.models import Company
from tripwire.sources import form_d
from tripwire.sources.edgar_events import _looks_like_headline, item_section
from tripwire.sources.newsroom import name_in_headline, parse_date


@pytest.mark.parametrize(
    "text,iso",
    [
        ("December 3, 2026", "2026-12-03"),
        ("November 30, 2026", "2026-11-30"),  # was parsed as 2026-12-30 before the fix
        ("Sept. 9, 2026", "2026-09-09"),
        ("Sep 9 2026", "2026-09-09"),
        ("October 1, 2026", "2026-10-01"),
        ("3 Dec 2026", "2026-12-03"),
        ("2026-11-05", "2026-11-05"),
        ("11/05/2026", "2026-11-05"),
        ("no date here", None),
    ],
)
def test_parse_date_every_month_format(text, iso):
    assert parse_date(text) == iso


def test_all_twelve_months():
    names = [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ]
    for i, n in enumerate(names, start=1):
        assert parse_date(f"{n} 2, 2026") == date(2026, i, 2).isoformat()


def test_item_section_cuts_at_next_item():
    text = (
        "Item 2.01 Completion of Acquisition. On Sept 30 the Company acquired 23 properties. "
        "Item 9.01 Financial Statements and Exhibits. Exhibit 99.1 SIGNATURE"
    )
    sec = item_section(text, "2.01")
    assert sec.startswith("Item 2.01") and "23 properties" in sec and "9.01" not in sec


def test_press_headline_filter():
    assert not _looks_like_headline("ex991-dispositionpressrele.htm")
    assert not _looks_like_headline(
        "Company / Investor Contact: Jane Doe, 555-0100, investor relations"
    )
    assert _looks_like_headline(
        "CareTrust Announces Agreement to Acquire 45 Seniors Housing Communities"
    )


def test_guardrails_numbers_and_titles():
    src = "The Company completed the acquisition of 23 properties for $412.5 million."
    assert numbers_supported("Acquired 23 properties for $412.5 million", src)
    assert not numbers_supported("Acquired 25 properties", src)
    assert title_supported(
        "Chief Investment Officer", "appointed X as Chief Investment Officer, effective"
    )
    assert not title_supported("Head of AI", "appointed X as Chief Operating Officer")


def test_form_d_name_and_brand_matching():
    assert form_d.issuer_matches("Harrison Street", "Harrison Street Real Estate Partners X, L.P.")
    assert not form_d.issuer_matches("Harrison Street", "Prime Special Risk Holding Company, LLC")
    assert form_d.brand("Starwood Capital Group") == "starwood"
    assert form_d.brand("Walton Street Capital") == "walton street"
    assert form_d.brand("Origin Investments") is None  # too short/generic to match safely
    assert form_d.brand("Heitman") is None  # nothing to strip: full name already searched
    assert form_d.search_name("KIMCO REALTY CORP") == "KIMCO REALTY"


def test_form_d_xml_parsing():
    xml = """<edgarSubmission><submissionType>D/A</submissionType>
      <primaryIssuer><entityName>Acme Real Estate Fund IV, L.P.</entityName></primaryIssuer>
      <offeringData><industryGroup><industryGroupType>Pooled Investment Fund</industryGroupType></industryGroup>
      <offeringSalesAmounts><totalOfferingAmount>3000000000</totalOfferingAmount>
      <totalAmountSold>1105264500</totalAmountSold></offeringSalesAmounts></offeringData>
      <previousAccessionNumber>0002065554-26-000005</previousAccessionNumber></edgarSubmission>"""
    d = form_d.parse_form_d(xml)
    assert (
        d["entity"].startswith("Acme")
        and d["offering"] == 3_000_000_000
        and d["sold"] == 1_105_264_500
    )
    assert d["previous_accession"] == "0002065554-26-000005" and d["form"] == "D/A"
    assert (
        form_d.parse_form_d("<x><totalOfferingAmount>Indefinite</totalOfferingAmount></x>")[
            "offering"
        ]
        is None
    )


def test_wire_headline_needs_full_firm_name():
    c = Company("Walker & Dunlop, Inc.", "edgar")
    assert name_in_headline(c, "Walker & Dunlop Arranges $110 Million Financing")
    assert not name_in_headline(
        Company("UDR, Inc.", "edgar"), "UDR Reports Results"
    )  # too short to trust
    assert not name_in_headline(c, "Dunlop Tires reports results")


def test_form_d_rejects_generic_brands():
    assert (
        form_d.brand("Healthcare Realty Trust Inc") is None
    )  # "healthcare" alone matches strangers
    assert form_d.brand("American Strategic Investment Co.") is None
    assert form_d.brand("Seven Hills Realty Trust") == "seven hills"


def test_filing_doc_type_gate_and_guardrails():
    from tripwire.llm.classify_events import FilingLabel, classify_filing

    class FakeLLM:
        def __init__(self, out):
            self.out = out

        def parse(self, **_):
            return self.out.model_copy()

    text = "Item 7.01 The Company reported third quarter results including 23 acquisitions."
    out = classify_filing(
        FakeLLM(FilingLabel(doc_type="earnings_release", label="acquisition")),
        "Acme",
        "8k_press",
        text,
    )
    assert out.label == "other"  # results summarize; they don't announce
    out = classify_filing(
        FakeLLM(
            FilingLabel(
                doc_type="press_release", label="acquisition", summary="Acme bought 25 buildings"
            )
        ),
        "Acme",
        "8k_press",
        text,
    )
    assert (
        out.label == "acquisition" and out.summary == ""
    )  # "25" isn't in the text: summary dropped
    out = classify_filing(
        FakeLLM(FilingLabel(doc_type="item_text", label="new_leader", leader_title="Head of AI")),
        "Acme",
        "8k_5.02",
        "appointed a new Chief Financial Officer",
    )
    assert out.label == "other"  # the title isn't in the filing


def test_one_word_firm_names_need_the_full_name():
    assert not form_d.issuer_matches("REDWOOD TRUST INC", "Redwood Lakemore Krumroy Road OH P1 LLC")
    assert form_d.issuer_matches("REDWOOD TRUST INC", "Redwood Trust Opportunity Fund, LP")
    assert form_d.issuer_matches("Heitman", "Heitman Core-Plus Real Estate Storage Trust-V, LP")


def test_form_d_brand_matches_skip_non_real_estate_funds():
    assert form_d._NOT_REAL_ESTATE.search("Granite Creek RBIC Agribusiness, L.P.")
    assert not form_d._NOT_REAL_ESTATE.search("Ventas Life Science & Healthcare Real Estate Fund")
    assert form_d._target(None) == "target undisclosed"
    assert form_d._target(3_000_000_000) == "$3.00B target"


def test_form_d_headlines_use_plain_words():
    import inspect

    src = inspect.getsource(form_d.company_events)
    assert "raised another" in src and "since its prior Form D" not in src
