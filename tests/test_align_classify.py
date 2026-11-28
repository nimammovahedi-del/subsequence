from subsequence.align import align, comparison_pairs, exact_matches
from subsequence.classify import (agencies, amounts, captions, case_numbers, classify_change, is_government_inquiry,
                                  specificity, text_tags)
from subsequence.textutil import cik10, dashed_accession, excerpt, norm_hash, normalise, sentences, stable_id

P1 = ("On June 30, 2023, the Company received a voluntary document request from the SEC relating to "
      "intersegment sales between the Company's Nutrition reporting segment and other segments.")
P2 = ("On September 4, 2019, AOT Holding AG filed a putative class action in federal district court in "
      "Urbana, Illinois, alleging that the Company sought to manipulate ethanol prices.")
P3 = "The Company is not currently a party to any legal proceeding that it believes would have a material effect."


# ------------------------------------------------------------------ textutil

def test_textutil_basics():
    assert normalise("The  Company’s “Note 9”.") == "the company s note 9"
    assert norm_hash("A  b.") == norm_hash("a b")
    assert cik10(12927) == "0000012927" and cik10("CIK0000012927") == "0000012927"
    assert dashed_accession("000001292725000015") == "0000012927-25-000015"
    assert stable_id("inq_", "1", "2") == stable_id("inq_", "1", "2") != stable_id("inq_", "1", "3")
    assert len(excerpt("word " * 200, 300)) <= 300
    assert sentences("The U.S. Attorney's Office issued a subpoena. See Doe v. Roe, Inc., No. 1:24-cv-1. Next one.") == [
        "The U.S. Attorney's Office issued a subpoena.", "See Doe v. Roe, Inc., No. 1:24-cv-1.", "Next one."]


# -------------------------------------------------------------------- align

def test_align_added_removed_modified_moved():
    old = [P1, P2, P3]
    p1b = P1.replace("a voluntary document request", "voluntary document requests") + \
        " The Company is cooperating with the SEC."
    new = [P3, p1b, "On January 24, 2024, a stockholder filed a putative class action against the Company."]
    ch = align(old, new)
    kinds = sorted((c.change_type, c.old_ord, c.new_ord) for c in ch)
    assert kinds == [("added", None, 2), ("modified", 0, 1), ("removed", 1, None)]
    mod = [c for c in ch if c.change_type == "modified"][0]
    assert 0.7 < mod.similarity < 1.0
    # P3 only moved: no change event
    assert not any(c.old_ord == 2 for c in ch)


def test_align_is_deterministic_and_whitespace_insensitive():
    old = [P1, P2]
    new = [P2.replace(" ", "  "), P1.replace("Company's", "Company’s")]
    assert align(old, new) == []
    assert align([P1, P2, P3], [P3, P2]) == align([P1, P2, P3], [P3, P2])
    assert exact_matches([P1, P2], [P2, P1]) == {0: 1, 1: 0}


def test_comparison_pairs_rules():
    fl = [{"accession": "a", "form": "10-K", "filed_date": "2024-02-01", "report_date": "2023-12-31"},
          {"accession": "b", "form": "10-Q", "filed_date": "2024-05-01", "report_date": "2024-03-31"},
          {"accession": "c", "form": "10-Q", "filed_date": "2024-08-01", "report_date": "2024-06-30"},
          {"accession": "d", "form": "10-K", "filed_date": "2025-02-01", "report_date": "2024-12-31"}]
    has = lambda acc, kind: not (kind == "contingencies" and acc == "c")  # noqa: E731
    assert [(a["accession"], b["accession"]) for a, b in comparison_pairs(fl, "legal_proceedings", has)] == [
        ("a", "b"), ("b", "c"), ("c", "d")]
    assert [(a["accession"], b["accession"]) for a, b in comparison_pairs(fl, "contingencies", has)] == [
        ("a", "b"), ("b", "d")]
    assert [(a["accession"], b["accession"]) for a, b in comparison_pairs(fl, "risk_factors", has)] == [("a", "d")]


# ----------------------------------------------------------------- classify

def test_entities():
    t = ("The DOJ and the Securities and Exchange Commission issued subpoenas. Averza v. Super Micro Computer, "
         "Inc., et al., No. 5:24-cv-06147 is pending in the U.S. District Court for the Northern District of "
         "California. Damages of $500 million to over $2.0 billion are alleged; the fine was $244.")
    assert agencies(t)[:2] == ["DOJ", "SEC"]
    assert "5:24-cv-06147" in case_numbers(t)
    assert any(c.startswith("Averza v. Super Micro Computer") for c in captions(t))
    assert amounts(t) == ["$500 million", "$2.0 billion", "$244"]
    assert text_tags(t) >= {"government_inquiry", "litigation", "amount"}


def test_government_inquiry_needs_inquiry_and_government():
    assert is_government_inquiry("In 2024 the FTC issued a civil investigative demand to the Company.")
    assert not is_government_inquiry("Pursuant to SEC regulations, we use a $1 million threshold.")
    assert not is_government_inquiry("The audit committee conducted an internal review of the matter.")
    generic = "From time to time we receive various inquiries from government agencies in the ordinary course."
    specific = "On June 30, 2023, the Company received a subpoena from the SEC relating to intersegment sales."
    assert specificity(specific) > specificity(generic)


def test_classify_date_roll_is_boilerplate():
    old = "As of December 31, 2023, the Company has accrued for these matters."
    new = "As of December 31, 2024, the Company has accrued for these matters."
    r = classify_change("contingencies", "modified", old, new, 0.98)
    assert "boilerplate" in r["tags"] and r["entities"]["boilerplate_reason"] == "date_roll"
    assert r["materiality"] <= 0.1 and r["review"] == "rules"


def test_classify_amount_change_not_boilerplate():
    old = "The Company accrued $100 million for the settlement."
    new = "The Company accrued $250 million for the settlement."
    r = classify_change("contingencies", "modified", old, new, 0.95)
    assert "amount_changed" in r["tags"] and "boilerplate" not in r["tags"]
    assert r["entities"]["amounts_added"] == ["$250 million"]
    assert r["materiality"] > 0.3


def test_classify_outcome_and_settlement():
    old = "The SEC is investigating the Company's revenue recognition. The Company is cooperating."
    new = old + " In March 2025 the SEC informed the Company that it had concluded its investigation and " \
                "does not intend to recommend an enforcement action."
    r = classify_change("legal_proceedings", "modified", old, new, 0.7)
    assert {"government_inquiry", "outcome_stated"} <= set(r["tags"])
    r2 = classify_change("contingencies", "added", None, "The Company agreed to pay $40 million to settle the "
                         "SEC investigation into intersegment sales.", None)
    assert {"settlement", "government_inquiry", "amount"} <= set(r2["tags"])
    # an outcome only counts when stated in the newer text
    r3 = classify_change("contingencies", "removed", "The case was dismissed with prejudice.", None, None)
    assert "outcome_stated" not in r3["tags"]


def test_classify_new_inquiry_scores_higher_than_rewording():
    new_inq = classify_change("contingencies", "added", None,
                              "In late 2024, the Company received subpoenas from the Department of Justice and the "
                              "Securities and Exchange Commission seeking a variety of documents.", None)
    reword = classify_change("risk_factors", "modified", "Our results may vary significantly from quarter to quarter.",
                             "Our results may vary significantly from quarter to quarter and year to year.", 0.93)
    assert new_inq["materiality"] > 0.5 > reword["materiality"]


def test_align_paragraph_split_pairs_with_its_larger_half():
    a = ("In January 2024, the Company received a subpoena from the SEC relating to its accounting for warranty "
         "reserves and related disclosures for the years 2020 through 2023. ")
    b = ("The Company has also received a grand jury subpoena from the DOJ seeking documents relating to the same "
         "subject matter, and it is cooperating fully with both agencies in these matters. ")
    ch = align([a + b], [a.strip(), b.strip()])
    kinds = sorted(c.change_type for c in ch)
    assert kinds == ["added", "modified"]


def test_removed_sentence_is_not_boilerplate():
    keep = "As of December 31, 2024, the Company had accrued $12 million for these matters. "
    gone = ("In addition, the Company received a civil investigative demand from the FTC relating to its "
            "subscription cancellation practices during 2022. ")
    r = classify_change("contingencies", "modified", keep + gone, keep.strip(), 0.6)
    assert "boilerplate" not in r["tags"]


def test_outcome_sentence_skips_pending_and_requested_relief():
    from subsequence.inquiries import _outcome_sentence
    assert _outcome_sentence("Netlist reached a settlement with Samsung, which is expected to resolve both "
                             "ongoing investigations.") is None
    assert _outcome_sentence("Netlist filed a complaint with the USITC seeking cease-and-desist orders.") is None
    assert _outcome_sentence("In December 2022, the Company reached a comprehensive resolution with the DOJ "
                             "and the SEC regarding the investigations.")
