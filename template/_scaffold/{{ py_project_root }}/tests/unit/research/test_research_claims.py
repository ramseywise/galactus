"""The quote check: kept only when the quote is in the text shown, and the claim fits it."""

from __future__ import annotations

from decimal import Decimal

from core.research.claims import Claim, verify_claims
from core.research.text import normalise, numbers_in

Q = "What was the revenue in 2023?"
SRC = {
    "src-1": "Headcount in 2023 was 5. Revenue in 2023 was 40 million. Offices: Oslo and Bergen."
}


def _one(claim: str, quote: str, source: str = "src-1", shown=None, question: str = Q):
    return verify_claims([Claim(claim, source, quote)], shown or SRC, question)


def test_verbatim_quote_is_kept():
    r = _one("Revenue in 2023 was 40 million", "Revenue in 2023 was 40 million.")
    assert len(r.kept) == 1 and not r.cut and not r.abstain


def test_whitespace_and_case_and_unicode_differences_still_match():
    shown = {"src-1": "Revenue\n in\u00a02023   was 40\u2009million."}
    r = _one("revenue 2023 was 40 million", "REVENUE IN 2023 WAS 40 MILLION", shown=shown)
    assert len(r.kept) == 1


def test_paraphrase_is_cut():
    r = _one("Revenue in 2023 was 40 million", "Revenue during 2023 reached 40 million.")
    assert r.cut[0].reason == "quote_not_in_source"


def test_quote_from_another_document_is_cut():
    shown = {**SRC, "src-2": "Something else entirely about weather patterns."}
    r = _one("Revenue in 2023 was 40 million", "Revenue in 2023 was 40 million.", "src-2", shown)
    assert r.cut[0].reason == "quote_not_in_source"


def test_unknown_source_is_cut():
    assert (
        _one("Revenue in 2023 was 40", "Revenue in 2023 was 40", "src-9").cut[0].reason
        == "unknown_source"
    )


def test_short_or_empty_quote_is_cut():
    assert _one("Revenue 2023", "").cut[0].reason == "empty_or_short_quote"
    assert _one("Revenue 2023", "was 40").cut[0].reason == "empty_or_short_quote"


def test_number_in_claim_missing_from_quote_is_cut():
    r = _one("Revenue in 2023 was 50 million", "Revenue in 2023 was 40 million.")
    assert r.cut[0].reason == "number_not_in_sentence"


def test_nothing_kept_abstains():
    assert _one("Revenue in 2023 was 40", "no such text here at all").abstain


def test_empty_claims_abstains():
    r = verify_claims([], SRC, Q)
    assert r.abstain and not r.kept and not r.cut


def test_headcount_quote_for_a_revenue_claim_is_cut():
    shown = {"src-1": "Headcount in 2023 was 5. Revenue in 2023 was 40."}
    r = _one("2023 revenue was 5", "Headcount in 2023 was 5.", shown=shown)
    assert r.cut[0].reason == "claim_not_in_quote" and r.abstain


def test_revenue_sentence_for_the_revenue_claim_is_kept():
    shown = {"src-1": "Headcount in 2023 was 5. Revenue in 2023 was 40."}
    assert len(_one("2023 revenue was 40", "Revenue in 2023 was 40.", shown=shown).kept) == 1


def test_number_in_another_sentence_than_the_match_is_cut():
    shown = {"src-1": "Revenue grew strongly. In 2023 it was 40 million."}
    r = _one("Revenue grew to 40 million", "Revenue grew strongly.", shown=shown)
    assert r.cut[0].reason == "number_not_in_sentence"


def test_numbers_in_handles_separators_decimals_and_eu_commas():
    assert numbers_in("1,234,567").values == {Decimal(1234567)}
    assert numbers_in("1 234 567").values == {Decimal(1234567)}
    assert numbers_in("1.234.567").values == {Decimal(1234567)}
    assert numbers_in("3,5 and 3.5 and 12.25%").values == {Decimal("3.5"), Decimal("12.25")}
    assert numbers_in("$40 or EUR 40 or 40.").values == {Decimal(40)}
    assert numbers_in("pi is 3.14159").values == {Decimal("3.14159")}
    assert not numbers_in("1,234,567").ambiguous


def test_ambiguous_number_form_is_cut():
    for form in ("1,234", "1.234", "1.234,5", "1,234.5"):
        assert numbers_in(form).ambiguous, form
    shown = {"src-1": "Revenue in 2023 was 1,234 units."}
    r = _one("Revenue in 2023 was 1,234 units", "Revenue in 2023 was 1,234 units.", shown=shown)
    assert r.cut[0].reason == "ambiguous_number"


def test_claim_without_numbers_needs_content_overlap():
    shown = {"src-1": "Offices are in Oslo and Bergen. Revenue in 2023 was 40."}
    ok = _one(
        "Offices are in Oslo and Bergen",
        "Offices are in Oslo and Bergen.",
        shown=shown,
        question="Where are the offices?",
    )
    assert len(ok.kept) == 1
    bad = _one(
        "Offices sell bananas worldwide",
        "Offices are in Oslo and Bergen.",
        shown=shown,
        question="Where are the offices?",
    )
    assert bad.cut[0].reason == "claim_not_in_quote"


def test_claim_with_no_content_tokens_is_cut():
    r = _one("it was so", "Revenue in 2023 was 40 million.")
    assert r.cut[0].reason == "claim_not_in_quote"


def test_kept_claim_offset_slices_to_the_quote():
    r = _one("Revenue in 2023 was 40 million", "REVENUE in 2023  was 40 million.")
    k = r.kept[0]
    assert normalise(SRC["src-1"])[k.start : k.end] == normalise(k.quote)


def test_claim_sharing_no_token_with_the_question_is_cut():
    r = _one(
        "Offices: Oslo and Bergen",
        "Offices: Oslo and Bergen.",
        question="What was the revenue in 2023?",
    )
    assert r.cut[0].reason == "no_question_overlap"


def test_repeated_quote_uses_first_passing_occurrence():
    shown = {"src-1": "Revenue was 5 in Oslo. Filler text here. Revenue was 40 in Oslo."}
    r = _one("Revenue was 40 in Oslo", "Revenue was", shown=shown)
    # the quote appears twice; only the second sentence holds the claim's number
    assert len(r.kept) == 1
    assert r.kept[0].start == normalise(shown["src-1"]).rindex("revenue was")


def test_zero_width_characters_do_not_defeat_or_forge_a_match():
    shown = {"src-1": "Reve\u200bnue in 2023 was 40 million."}
    assert (
        len(
            _one(
                "Revenue in 2023 was 40 million", "Revenue in 2023 was 40 million", shown=shown
            ).kept
        )
        == 1
    )
    forged = {"src-1": "Rev enue in 2023 was 40 million."}
    r = _one("Revenue in 2023 was 40 million", "Rev\u200benue in 2023 was 40 million", shown=forged)
    assert r.cut and r.cut[0].reason == "quote_not_in_source"
