"""Tests for subsequence.plans (Rule 10b5-1 trading-plan monitor).

Committed excerpts under tests/data/feeds always run. The full-fixture tests
skip when the fixture directory (env SUBSEQUENCE_FIXTURES) is absent.
"""

from __future__ import annotations

import gzip
import json
import os
import sqlite3
from pathlib import Path

import pytest

from subsequence import feeds_schema as fs
from subsequence import plans

DATA = Path(__file__).parent / "data" / "feeds"
FIXTURES = Path(os.environ.get("SUBSEQUENCE_FIXTURES", "/home/claude/fixtures-data"))


def read(name: str) -> bytes:
    return (DATA / name).read_bytes()


# ------------------------------------------------------------ Form 4

def test_form4_real_rsu_grant():
    p = plans.parse_form4(read("form4_smci_0001593123-26-000010.xml"))
    assert p["document_type"] == "4" and not p["amendment"]
    assert p["issuer"] == {"cik": "0001375365", "name": "Super Micro Computer, Inc.", "symbol": "SMCI"}
    assert len(p["owners"]) == 1
    o = p["owners"][0]
    assert o["name"] == "LONG MARK P" and o["is_officer"] and not o["is_director"]
    assert o["officer_title"] == "SVP, Chief Financial Officer"
    assert plans.owner_display_name(o["name"]) == "Mark P Long"
    assert p["aff10b5one"] is False
    t = p["transactions"]
    assert [(x["table"], x["code"], x["shares"], x["acquired_disposed"]) for x in t] == [
        ("derivative", "A", 120000.0, "A"), ("derivative", "A", 150000.0, "A")]
    assert t[0]["conversion_or_exercise_price"] is None and t[1]["conversion_or_exercise_price"] == 28.76
    assert t[0]["footnote_ids"] == ["F1", "F2"]
    assert not any(x["under_plan"] for x in t)


def test_form4_synthetic_plan_amendment_two_owners():
    p = plans.parse_form4(read("form4_synthetic_plan_4a.xml"))
    assert p["amendment"] and p["date_of_original_submission"] == "2025-06-12"
    assert p["aff10b5one"] is True
    assert [o["name"] for o in p["owners"]] == ["DOE JANE Q", "Doe Family Trust"]
    s, g = p["transactions"]
    assert s["shares"] == 1500.0 and s["price"] == 42.17 and s["plan_footnote"]
    assert s["plan_adoption_dates"] == ["2025-03-05"]
    assert g["price"] is None and g["price_missing"] and g["ownership"] == "I"
    assert p["plan_adoption_dates"] == ["2025-03-05"]


def test_plan_adoption_date_phrases():
    f = plans.plan_adoption_dates
    assert f("pursuant to a Rule 10b5-1 trading plan adopted on March 5, 2025") == ["2025-03-05"]
    assert f("pursuant to a 10b5-1 plan entered into by the reporting person on 11/12/2024") == ["2024-11-12"]
    assert f("Rule 10b5-1 trading plan dated September 9, 2024.") == ["2024-09-09"]
    assert f("adopted on March 5, 2025") == []          # no plan mentioned
    assert f(None) == []


def test_person_key_matches_form4_and_text_names():
    assert plans.person_key("LONG MARK P", form4=True) == plans.person_key("Mark Long")
    assert plans.person_key("McAtee David R II", form4=True) == plans.person_key("David R. McAtee II")


# ------------------------------------------------------------ Item 408

def test_item408_xbrl_adm():
    p = plans.parse_item408(read("10q_ecd_adm_0000007084-26-000057.htm"))
    assert p["method"] == "xbrl" and not p["negative_statement"]
    got = [(a["person"], a["action"], a["date"], a["expiration_date"], a["aggregate_shares"], a["duration_days"])
           for a in p["arrangements"]]
    assert got == [("Regina B. Jones", "adopted", "2026-08-28", "2027-10-29", 17148.0, 427),
                   ("Juan R. Luciano", "adopted", "2026-09-10", "2027-03-15", 60000.0, 186),
                   ("Jennifer L. Weber", "adopted", "2026-09-14", "2027-09-14", 25000.0, 365)]
    assert all(a["plan_type"] == "rule_10b5_1" for a in p["arrangements"])
    assert p["company_flags"]["NonRule10b51ArrAdoptedFlag"] is False


def test_item408_xbrl_googl_split_contexts():
    p = plans.parse_item408(read("10q_ecd_googl_0001652044-26-000084.htm"))
    got = {(a["person"], a["action"]): a for a in p["arrangements"]}
    assert set(got) == {("Ruth M. Porat", "adopted"), ("Kent Walker", "adopted"),
                        ("Kent Walker", "terminated"), ("John Hennessy", "adopted")}
    # amounts tagged per share class on separate contexts are summed onto the plan
    assert got[("Kent Walker", "adopted")]["aggregate_shares"] == 9767 + 230315
    assert got[("John Hennessy", "adopted")]["aggregate_shares"] == 5200 + 2600
    assert got[("Kent Walker", "terminated")]["date"] == "2026-08-31"


def test_item408_xbrl_negative_statement_ba():
    p = plans.parse_item408(read("10q_ecd_ba_0001628280-26-067508.htm"))
    assert p["method"] == "xbrl" and p["arrangements"] == [] and p["negative_statement"] is True


def test_item408_text_fallback_adm_2023():
    p = plans.parse_item408(read("10q_item5_adm_0000007084-23-000028.html"))
    assert p["method"] == "text"
    (a,) = p["arrangements"]
    assert a["person"] == "Jennifer L. Weber"
    assert a["title"] == "Senior Vice President, Chief People Officer and Chief Diversity Officer"
    assert (a["action"], a["date"], a["expiration_date"], a["aggregate_shares"]) == (
        "adopted", "2023-06-09", "2024-02-09", 11111.0)
    assert p["negative_statement_present"] is True     # "There were no other ... arrangements"


def test_item408_text_negative_only():
    doc = b"<html><body><p>Item 5. Other Information</p><p>During the quarter ended June 30, 2024, none of our " \
          b"directors or officers adopted or terminated a Rule 10b5-1 trading arrangement or non-Rule 10b5-1 " \
          b"trading arrangement.</p><p>Item 6. Exhibits</p></body></html>"
    p = plans.parse_item408(doc)
    assert p["method"] == "text" and p["negative_statement"] and p["arrangements"] == []


# ------------------------------------------------------------ records and linking

def _row(acc, form, filed, report=""):
    return {"accessionNumber": acc, "form": form, "filingDate": filed, "reportDate": report,
            "primaryDocument": "doc.htm"}


def test_records_gap_under_90_days():
    item408 = {"arrangements": [{"person": "Jane Q. Doe", "title": "Chief Financial Officer", "action": "adopted",
                                 "plan_type": "rule_10b5_1", "date": "2025-03-05", "adoption_date": "2025-03-05",
                                 "termination_date": None, "expiration_date": "2026-03-05", "duration_days": 365,
                                 "aggregate_shares": 10000.0, "method": "xbrl",
                                 "termination_date_is_scheduled_end": False, "text": "..."}]}
    recs = plans.plan_records_from_item408(1, "Example", _row("0000000001-25-000010", "10-Q", "2025-05-01",
                                                              "2025-03-31"), item408)
    f4 = plans.parse_form4(read("form4_synthetic_plan_4a.xml"))
    recs += plans.plan_records_from_form4(1, "Example", _row("0000000011-25-000001", "4/A", "2025-06-13"), f4)
    recs = plans.dedupe_item408(recs)
    recs = plans.link_trades_to_adoptions(recs)
    ev = sorted((r["event"], r["person"]) for r in recs)
    # footnote adoption for Jane duplicates the Item 408 one and is dropped; the trust
    # (second owner) keeps its own footnote-derived adoption record
    assert ev == [("adopted", "Doe Family Trust"), ("adopted", "Jane Q. Doe"),
                  ("trade_under_plan", "Doe Family Trust"), ("trade_under_plan", "Jane Q Doe")]
    jane = [r for r in recs if r["event"] == "trade_under_plan" and r["person"] == "Jane Q Doe"][0]
    assert jane["date"] == "2025-06-10"
    assert jane["detail"]["days_from_adoption"] == 97
    assert jane["detail"]["gap_under_90_days"] is False
    assert jane["detail"]["first_trade_after_adoption"] is True
    for r in recs:
        assert r["record_type"] == "plan" and r["review"] == "rules" and r["id"].startswith("pln_")
        assert r["url"].startswith("https://www.sec.gov/Archives/edgar/data/1/")


def test_gap_under_90_marked():
    recs = [{"record_type": "plan", "id": "pln_a", "cik": "1", "company_name": "x", "person": "Mark Long",
             "role": "CFO", "event": "adopted", "date": "2025-01-10", "accession": "a", "form": "10-Q",
             "url": "u", "detail": {"person_key": "long|mark", "source": "item_408"}, "review": "rules"},
            {"record_type": "plan", "id": "pln_b", "cik": "1", "company_name": "x", "person": "Mark P Long",
             "role": "SVP, Chief Financial Officer", "event": "trade_under_plan", "date": "2025-03-01",
             "accession": "b", "form": "4", "url": "u",
             "detail": {"person_key": "long|mark", "source": "form4", "is_officer": True,
                        "adoption_dates_in_filing": []}, "review": "rules"}]
    out = plans.link_trades_to_adoptions(recs)
    t = [r for r in out if r["event"] == "trade_under_plan"][0]
    assert t["detail"]["days_from_adoption"] == 50 and t["detail"]["gap_under_90_days"] is True
    assert t["detail"]["adoption_match"] == "matched_item_408"
    a = [r for r in out if r["event"] == "adopted"][0]
    assert a["detail"]["days_to_first_trade"] == 50


def test_build_plans_with_loader_and_outputs(tmp_path):
    cols = {k: [] for k in fs.SUB_COLUMNS}
    for acc, form, fd, rd in [("0000007084-26-000057", "10-Q", "2026-11-03", "2026-09-30"),
                              ("0001628280-26-067508", "10-Q", "2026-10-27", "2026-09-30"),
                              ("0001375365-26-000026", "4", "2026-11-10", "2026-11-06"),
                              ("0000000000-00-000000", "4", "2026-11-11", "")]:
        for k, v in zip(("accessionNumber", "form", "filingDate", "reportDate"), (acc, form, fd, rd)):
            cols[k].append(v)
        for k in ("items", "primaryDocument", "primaryDocDescription", "acceptanceDateTime"):
            cols[k].append("")
    docs = {"0000007084-26-000057": read("10q_ecd_adm_0000007084-26-000057.htm"),
            "0001628280-26-067508": read("10q_ecd_ba_0001628280-26-067508.htm"),
            "0001375365-26-000026": read("form4_smci_0001593123-26-000010.xml")}
    st = {}
    recs = plans.build_plans(7084, "Archer-Daniels-Midland Co", {"filings": {"recent": cols}}, docs.get, stats=st)
    assert st["form4_seen"] == 2 and st["form4_parsed"] == 1
    assert [i["method"] for i in st["item408"]] == ["xbrl", "xbrl"]
    assert [r["event"] for r in recs] == ["adopted"] * 3
    p1, p2 = tmp_path / "p1.ndjson.gz", tmp_path / "p2.ndjson.gz"
    plans.write_ndjson(recs, str(p1))
    plans.write_ndjson(list(reversed(recs)), str(p2))
    assert p1.read_bytes() == p2.read_bytes()
    conn = sqlite3.connect(":memory:")
    fs.upsert_plans(conn, recs)
    fs.upsert_plans(conn, recs)
    assert conn.execute("SELECT COUNT(*) FROM feed_plans").fetchone()[0] == 3


# ------------------------------------------------------------ full fixtures

needs_fixtures = pytest.mark.skipif(not (FIXTURES / "manifest.json").exists(),
                                    reason="fixtures not present")


def _manifest():
    return json.loads((FIXTURES / "manifest.json").read_text())


def _load(m):
    return gzip.open(FIXTURES / m["path"].removeprefix("fixtures/")).read()


@needs_fixtures
def test_fixture_all_form4_parse():
    ms = [m for m in _manifest() if m["form"] == "4"]
    assert len(ms) == 45
    parsed = [plans.parse_form4(_load(m)) for m in ms]
    assert all(p is not None and p["owners"] and p["transactions"] is not None for p in parsed)
    assert sum(1 for p in parsed if p["aff10b5one"]) == 0
    assert all(p["issuer"]["cik"] == str(m["cik"]).zfill(10) for p, m in zip(parsed, ms))


@needs_fixtures
def test_fixture_item408_methods():
    by = {}
    for m in _manifest():
        if m["ticker"] in ("BA", "ADM", "SMCI") and m["form"] in ("10-Q", "10-K"):
            p = plans.parse_item408(_load(m))
            by.setdefault(m["ticker"], []).append((m["filed"], p["method"], len(p["arrangements"])))
    for t in ("BA", "ADM", "SMCI"):
        # Item 408 applies from mid-2023. SMCI's FY2023 10-K (filed 2023-08-28) has no
        # Item 408 statement in Item 9B; every later filing has one.
        recent = [x for x in by[t] if x[0] > "2023-08-28"]
        assert recent and all(x[1] in ("xbrl", "text") for x in recent), t
    assert [x[1] for x in by["SMCI"] if x[0] == "2023-08-28"] == ["none"]
    assert sum(x[2] for x in by["ADM"]) == 7
    assert sum(x[2] for x in by["SMCI"]) == 8
    assert sum(x[2] for x in by["BA"]) == 0


def test_termination_dated_after_its_filing_becomes_scheduled_end():
    base = {"cik": "0000000001", "person": "A", "id": "pln_1", "event": "terminated", "date": "2026-12-19",
            "detail": {"filed": "2026-05-06", "adoption_date": "2026-03-13", "person_key": "a", "expiration_date": None}}
    real = {**base, "id": "pln_2", "date": "2026-04-01"}
    orphan = {**base, "id": "pln_3", "detail": {**base["detail"], "adoption_date": None}}
    out = plans.normalize_plan_records([base, real, orphan])
    assert [r["id"] for r in out] == ["pln_1", "pln_2"]
    fixed = out[0]
    assert fixed["event"] == "adopted" and fixed["date"] == "2026-03-13"
    assert fixed["detail"]["expiration_date"] == "2026-12-19"
    assert fixed["detail"]["termination_date_is_scheduled_end"] is True
    assert out[1]["event"] == "terminated"
    # an adoption that is already recorded is not added twice
    have = {**base, "id": "pln_4", "event": "adopted", "date": "2026-03-13"}
    assert [r["id"] for r in plans.normalize_plan_records([have, base])] == ["pln_4"]
