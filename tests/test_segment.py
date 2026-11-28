from ss_helpers import FIXTURES, ix_doc, needs_fixtures, p, page_break

from subsequence.edgar import FixtureSource
from subsequence.segment import flatten, segment


def _toc():
    rows = [("Item 1A.", "Risk Factors", "5", "id_rf"), ("Item 1B.", "Unresolved Staff Comments", "9", "id_1b"),
            ("Item 3.", "Legal Proceedings", "21", "id_lp"), ("Item 4.", "Mine Safety Disclosures", "21", "id_4")]
    trs = "".join(
        f'<tr><td><div><a href="#{a}">{i}</a></div></td><td><div><a href="#{a}">{t}</a></div></td>'
        f'<td><div>{n}</div></td></tr>' for i, t, n, a in rows)
    return f"<table>{trs}</table>"


TEN_K = ix_doc(
    p("TABLE OF CONTENTS", bold=True) + _toc()
    + p("PART I", bold=True)
    + '<div id="id_rf"></div>'
    + '<div><span style="font-weight:700">Item&#160;1A.</span><span style="font-weight:700"> Risk Factors</span></div>'
    + p("An investment in our securities involves risks and uncertainties, including those described below.")
    + p("Our business depends on commercial aircraft demand, and a downturn could reduce our revenues and harm our")
    + page_break(15, "Example Co | 2024 Form 10-K")
    + p("results of operations in ways we cannot predict.")
    + p("We are subject to government investigations.", bold=True)
    + p("Investigations could result in fines and penalties, and could restrict our ability to contract.")
    + page_break(16, "Example Co | 2024 Form 10-K")
    + '<div id="id_1b"></div>' + p("Item 1B. Unresolved Staff Comments", bold=True) + p("Not applicable.")
    + p("Item 2. Properties", bold=True) + p("We own plants in several states.")
    + '<div id="id_lp"></div>'
    + '<div><span style="font-weight:700">Item&#160;3.</span></div><div><span style="font-weight:700">Legal Proceedings</span></div>'
    + p("We incorporate by reference into this Item our disclosures made in Note 22 to our Consolidated "
        "Financial Statements.")
    + '<div id="id_4"></div>' + p("Item 4. Mine Safety Disclosures", bold=True) + p("Not applicable.")
    + p("PART II", bold=True) + p("Item 8. Financial Statements and Supplementary Data", bold=True)
    + '<div><span style="font-weight:700">Note 22 &#8211; <ix:nonNumeric name="us-gaap:LegalMattersAndContingenciesTextBlock" '
      'id="f-1" continuedAt="f-1-1" contextRef="c-1" escape="true">Legal Proceedings</ix:nonNumeric></span></div>'
    + '<ix:continuation id="f-1-1" continuedAt="f-1-2">'
    + p("Various legal proceedings, claims and investigations are pending against us.")
    + p("On January 5, 2024, the Department of Justice opened an investigation relating to the 737-9 accident.")
    + "</ix:continuation>"
    + page_break(88, "Example Co | 2024 Form 10-K")
    + '<ix:continuation id="f-1-2">'
    + '<table><tr><td>Accrual</td><td>2024</td><td>2023</td></tr><tr><td>Legal</td><td>$ 244</td><td>$ 0</td></tr></table>'
    + "</ix:continuation>"
    + p("Note 23 &#8211; Segment Information", bold=True)
    + p("We operate in three segments.")
    + p("Item 9. Changes in and Disagreements with Accountants", bold=True) + p("None.")
)


def test_ten_k_sections_and_methods():
    r = segment(TEN_K, "10-K")
    lp = r.sections["legal_proceedings"]
    assert lp.method == "item_heading"
    assert lp.xref == "Note 22"  # cross-reference recorded
    assert lp.paragraphs == ["We incorporate by reference into this Item our disclosures made in Note 22 to "
                             "our Consolidated Financial Statements."]
    rf = r.sections["risk_factors"]
    assert rf.method == "item_heading"
    # the real section, not the TOC row
    assert rf.paragraphs[0].startswith("An investment in our securities")
    # paragraph split by a page break is rejoined and the footer is gone
    assert any(x.endswith("harm our results of operations in ways we cannot predict.") for x in rf.paragraphs)
    assert not any("Form 10-K" in x or x == "15" for x in rf.paragraphs)
    assert "Not applicable." not in rf.paragraphs  # stops at Item 1B
    ct = r.sections["contingencies"]
    assert ct.method == "ixbrl:LegalMattersAndContingenciesTextBlock"
    assert ct.paragraphs[0] == "Various legal proceedings, claims and investigations are pending against us."
    assert any("737-9" in x for x in ct.paragraphs)
    assert ct.paragraphs[-1] == "Accrual | 2024 | 2023\nLegal | $ 244 | $ 0"  # table kept as one paragraph
    assert not any("Segment" in x for x in ct.paragraphs)


TEN_Q = ix_doc(
    p("PART I - FINANCIAL INFORMATION", bold=True)
    + p("Item 1. Financial Statements", bold=True)
    + p("Condensed consolidated statements follow.")
    + p("Note 9. Commitments and Contingencies", bold=True)
    + p("The Company is party to various lawsuits. In March 2024, the SEC issued a subpoena to the Company "
        "relating to revenue recognition.")
    + p("The Company is cooperating with the SEC.")
    + p("Note 10. Segment Information", bold=True)
    + p("Two segments.")
    + p("Item 2. Management's Discussion and Analysis", bold=True)
    + p("Revenue grew.")
    + p("PART II - OTHER INFORMATION", bold=True)
    + p("ITEM 1. LEGAL PROCEEDINGS", bold=True)
    + p("The information required by this item is incorporated herein by reference to Note 9 "
        "\"Commitments and Contingencies\".")
    + p("ITEM 1A. RISK FACTORS", bold=True)
    + p("There have been no material changes to the risk factors disclosed in our Annual Report on Form 10-K.")
    + p("ITEM 2. UNREGISTERED SALES OF EQUITY SECURITIES AND USE OF PROCEEDS", bold=True)
    + p("None.")
    + p("SIGNATURES", bold=True)
)


def test_ten_q_part_ii_items_and_heading_fallback():
    r = segment(TEN_Q, "10-Q")
    lp = r.sections["legal_proceedings"]
    assert lp.xref == "Note 9"
    assert "Financial Statements" not in lp.text
    rf = r.sections["risk_factors"]
    assert rf.paragraphs == ["There have been no material changes to the risk factors disclosed in our "
                             "Annual Report on Form 10-K."]
    ct = r.sections["contingencies"]
    assert ct.method == "note_heading"
    assert ct.paragraphs[-1] == "The Company is cooperating with the SEC."
    assert "Two segments." not in ct.paragraphs


def test_continued_headers_and_bare_titles():
    doc = ix_doc(
        p("RISK FACTORS", bold=True)
        + p("Our business is subject to many risks, including the ones below, which could hurt results.")
        + page_break(29)
        + p("RISK FACTORS (Continued)", bold=True)
        + p("OPERATIONAL RISKS", bold=True)
        + p("Supply chain disruption could delay deliveries to customers and reduce margins this year.")
        + p("UNRESOLVED STAFF COMMENTS", bold=True)
        + p("Not applicable.")
        + p("LEGAL PROCEEDINGS", bold=True)
        + p("See Note 19 Commitments and Contingencies of Notes to Consolidated Financial Statements.")
        + p("MINE SAFETY DISCLOSURES", bold=True)
        + p("Not applicable.")
    )
    r = segment(doc, "10-K")
    rf = r.sections["risk_factors"]
    assert rf.method == "title_heading"
    assert "RISK FACTORS (Continued)" not in rf.paragraphs
    assert rf.paragraphs[-1].startswith("Supply chain disruption")
    lp = r.sections["legal_proceedings"]
    assert lp.method == "title_heading" and lp.xref == "Note 19"


def test_flatten_skips_hidden_header_and_reads_tables():
    blocks = flatten(TEN_K)
    texts = [b.text for b in blocks]
    assert "HIDDEN" not in " ".join(texts)
    assert any(t.startswith("Item 1A. | Risk Factors | 5") for t in texts)


def test_segment_is_deterministic():
    a = segment(TEN_K, "10-K")
    b = segment(TEN_K, "10-K")
    assert {k: v.paragraphs for k, v in a.sections.items()} == {k: v.paragraphs for k, v in b.sections.items()}


# --------------------------------------------------------------- real filings

def _doc(src, ticker, form, filed):
    for m in src.manifest:
        if m["ticker"] == ticker and m["form"] == form and m["filed"] == filed:
            f = [x for x in src.filings(m["cik"], (form,)) if x.accession == m["accession"]][0]
            return src.document(f)
    raise KeyError((ticker, form, filed))


@needs_fixtures
def test_real_boeing_10k():
    src = FixtureSource(FIXTURES)
    r = segment(_doc(src, "BA", "10-K", "2025-02-03"), "10-K")
    assert r.sections["legal_proceedings"].xref == "Note 22"
    assert r.sections["contingencies"].method == "ixbrl:LegalMattersAndContingenciesTextBlock"
    assert "737" in r.sections["contingencies"].text
    rf = r.sections["risk_factors"]
    assert rf.char_len > 30000 and rf.paragraphs[0].startswith("An investment in our securities")


@needs_fixtures
def test_real_adm_10k_continued_headers():
    src = FixtureSource(FIXTURES)
    r = segment(_doc(src, "ADM", "10-K", "2023-02-14"), "10-K")
    rf = r.sections["risk_factors"]
    assert rf.char_len > 25000  # not cut at the "(Continued)" page header
    assert not any("(Continued)" in x for x in rf.paragraphs)


@needs_fixtures
def test_real_adm_10q_without_contingency_note():
    src = FixtureSource(FIXTURES)
    r = segment(_doc(src, "ADM", "10-Q", "2022-07-26"), "10-Q")
    assert "AOT Holding" in r.sections["legal_proceedings"].text
    assert "contingencies" not in r.sections  # the 10-Q has no such note


@needs_fixtures
def test_real_honeywell_bare_titles():
    src = FixtureSource(FIXTURES)
    r = segment(_doc(src, "HON", "10-K", "2026-02-17"), "10-K")
    assert r.sections["risk_factors"].method == "title_heading"
    assert r.sections["risk_factors"].char_len > 30000
    assert not any(x.startswith("TABLE OF CONTENTS") for x in r.sections["risk_factors"].paragraphs)
