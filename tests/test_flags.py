"""Tests for subsequence.flags.

The first part runs on small committed excerpts in tests/data/feeds (always, in CI).
The second part runs over the full fixture set when it is present
(env SUBSEQUENCE_FIXTURES, default /home/claude/fixtures-data) and skips otherwise.
"""

from __future__ import annotations

import copy
import gzip
import json
import os
import sqlite3
from collections import Counter
from pathlib import Path

import pytest

from subsequence import feeds_schema as fs
from subsequence import flags

DATA = Path(__file__).parent / "data" / "feeds"
FIXTURES = Path(os.environ.get("SUBSEQUENCE_FIXTURES", "/home/claude/fixtures-data"))
SMCI = "0001375365"


def read(name: str) -> bytes:
    return (DATA / name).read_bytes()


def smci_subs() -> dict:
    return json.loads(read("submissions_smci_excerpt.json"))


# ------------------------------------------------------------ submissions layer

def test_submissions_metadata_counts():
    recs = flags.flags_from_submissions(SMCI, "Super Micro Computer, Inc.", smci_subs())
    c = Counter(r["flag_type"] for r in recs)
    assert c == {"officer_director_change": 12, "delisting_notice": 5, "late_filing_notice": 3,
                 "auditor_change": 2}


def test_envelope_and_ids_are_stable():
    a = flags.flags_from_submissions(SMCI, "Super Micro Computer, Inc.", smci_subs())
    b = flags.flags_from_submissions(int(SMCI), "Super Micro Computer, Inc.", smci_subs())
    assert [r["id"] for r in a] == [r["id"] for r in b]
    assert len({r["id"] for r in a}) == len(a)
    for r in a:
        assert set(r) == {"record_type", "id", "cik", "company_name", "flag_type", "date", "accession",
                          "form", "url", "detail", "excerpt", "review"}
        assert r["record_type"] == "flag" and r["review"] == "rules"
        assert r["id"].startswith("flg_") and len(r["id"]) == 20
        assert r["cik"] == SMCI
        assert r["url"].startswith("https://www.sec.gov/Archives/edgar/data/1375365/")
        assert len(r["excerpt"]) <= 300


def test_older_pages_are_merged_and_deduplicated():
    subs = smci_subs()
    page = {k: [] for k in fs.SUB_COLUMNS}
    old = {"accessionNumber": "0001628280-18-014419", "filingDate": "2018-11-15", "reportDate": "2018-11-15",
           "form": "8-K", "items": "2.02,4.02", "primaryDocument": "x.htm", "primaryDocDescription": "8-K",
           "acceptanceDateTime": ""}
    for k in fs.SUB_COLUMNS:
        page[k].append(old[k])
    # a row that is also in recent must not be counted twice
    r = subs["filings"]["recent"]
    for k in fs.SUB_COLUMNS:
        page[k].append(r[k][0] if k in r else "")
    recs = flags.flags_from_submissions(SMCI, "x", subs, pages=[page])
    c = Counter(x["flag_type"] for x in recs)
    assert c["non_reliance"] == 1
    assert c["officer_director_change"] == 12


def test_amendment_and_8k_items_from_metadata():
    cols = {k: [] for k in fs.SUB_COLUMNS}
    rows = [("0000000001-24-000001", "2024-03-01", "2023-12-31", "10-K/A", ""),
            ("0000000001-24-000002", "2024-03-02", "", "8-K/A", "4.01,9.01"),
            ("0000000001-24-000003", "2024-03-03", "", "8-K", "1.05,2.06"),
            ("0000000001-24-000004", "2024-03-04", "", "NT 10-Q/A", "")]
    for acc, fd, rd, form, items in rows:
        for k, v in zip(("accessionNumber", "filingDate", "reportDate", "form", "items"),
                        (acc, fd, rd, form, items)):
            cols[k].append(v)
        for k in ("primaryDocument", "primaryDocDescription", "acceptanceDateTime"):
            cols[k].append("")
    recs = flags.flags_from_submissions(1, "Example", {"filings": {"recent": cols}})
    got = sorted((r["flag_type"], r["detail"]["amendment"]) for r in recs)
    assert got == [("auditor_change", True), ("cybersecurity_incident", False),
                   ("late_filing_notice", True), ("material_impairment", False),
                   ("periodic_report_amendment", True)]
    nt = [r for r in recs if r["flag_type"] == "late_filing_notice"][0]
    assert nt["detail"]["notice_for"] == "10-Q"
    assert nt["url"].endswith("/000000000124000004/0000000001-24-000004-index.htm")


# ------------------------------------------------------------ document layer

def test_502_cfo_transition_smci():
    text = fs.html_to_text(read("8k_502_0001375365-26-000024.html"))
    p = flags.parse_item_502(flags.item_section(text, "5.02"), "Super Micro Computer, Inc.")
    ev = {(e["person"], e["change"]): e for e in p["events"]}
    assert ev[("Mark Long", "appointment")]["role_class"] == "CFO"
    assert ev[("Mark Long", "appointment")]["effective_date"] == "immediately"
    w = ev[("David Weigand", "departure")]
    assert w["role_class"] == "CFO" and w["higher_weight"]
    assert p["higher_weight"] and p["departures"] == 1 and p["appointments"] == 1


def test_502_boeing_director_not_standing_and_coo_title():
    text = fs.html_to_text(read("8k_502_0000012927-25-000018.html"))
    p = flags.parse_item_502(flags.item_section(text, "5.02"), "BOEING CO")
    ev = {e["person"]: e for e in p["events"]}
    assert set(ev) == {"Stephanie F. Pope", "Sabrina Soussan"}
    assert ev["Stephanie F. Pope"]["change"] == "departure_from_role"
    assert ev["Stephanie F. Pope"]["role_class"] == "COO"
    assert ev["Stephanie F. Pope"]["effective_date"] == "2025-02-19"
    assert not ev["Stephanie F. Pope"]["higher_weight"]          # COO is not in the higher-weight list
    assert not ev["Stephanie F. Pope"]["no_disagreement_stated"]  # that sentence is about Ms. Soussan
    s = ev["Sabrina Soussan"]
    assert s["change"] == "departure" and s["role_class"] == "director"
    assert s["no_disagreement_stated"] and s["higher_weight"]


def test_502_previous_employer_role_is_not_a_departure():
    text = fs.html_to_text(read("8k_502_0001193125-26-314103.html"))
    p = flags.parse_item_502(flags.item_section(text, "5.02"), "Archer-Daniels-Midland Co")
    assert [(e["person"], e["change"], e["role_class"]) for e in p["events"]] == [
        ("Jeffrey Rowe", "appointment", "COO")]
    assert p["higher_weight"] is False


def test_nt_10k_narrative():
    p = flags.parse_nt(read("nt10k_adm_0001193125-24-054362.html"))
    assert p["period_ended"] == "2023-12-31"
    assert p["expected_filing_date"] == "2024-03-15"
    assert p["within_extension_period_stated"] is True
    assert {"investigation", "material_weakness"} <= set(p["reason_tags"])
    assert p["significant_change_in_results_anticipated"] is True
    assert "unable to file" not in p["narrative_excerpt"]
    assert len(p["narrative_excerpt"]) <= 300


def test_item_401_synthetic():
    text = fs.html_to_text(read("8k_401_synthetic.html"))
    p = flags.parse_item_401(flags.item_section(text, "4.01"))
    assert p["change_type"] == "auditor_resigned"
    assert p["former_auditor"] == "Alpha Beta & Co. LLP"
    assert p["new_auditor"] == "Gamma Delta LLP"
    assert p["disagreements"] is False
    assert p["reportable_events"] is True and p["material_weakness_mentioned"] is True
    assert p["adverse_or_qualified_opinion"] is False
    assert p["letter_from_auditor_exhibit_16"] is True


def test_item_401_dismissed_and_declined():
    assert flags.parse_item_401("The Audit Committee dismissed Foo LLP. There were no disagreements "
                                "and no reportable events.")["change_type"] == "auditor_dismissed"
    p = flags.parse_item_401("Foo LLP informed the Company that it declined to stand for re-election.")
    assert p["change_type"] == "declined_to_stand_for_reappointment"
    assert p["reportable_events"] is None


def test_item_402_synthetic():
    text = fs.html_to_text(read("8k_402_synthetic.html"))
    p = flags.parse_item_402(flags.item_section(text, "4.02"))
    assert p["periods_affected"] == ["fiscal years ended December 31, 2024 and 2023",
                                     "quarterly periods ended March 31, 2025 and June 30, 2024"]
    assert p["concluded_by"] == "audit_committee"
    assert p["restatement_mentioned"] and p["should_no_longer_be_relied_upon"]


def test_cover_flags_adm_error_correction():
    doc = read("10k_cover_adm_0000007084-24-000009.htm")
    cov = flags.parse_cover(doc)
    assert cov["dei:DocumentFinStmtErrorCorrectionFlag"]["value"] is True
    assert cov["dei:DocumentFinStmtRestatementRecoveryAnalysisFlag"]["value"] is False
    assert cov["dei:IcfrAuditorAttestationFlag"]["value"] is True
    row = {"accessionNumber": "0000007084-24-000009", "filingDate": "2024-03-12", "form": "10-K",
           "primaryDocument": "adm-20231231.htm", "reportDate": "2023-12-31"}
    recs = flags.cover_flags("7084", "Archer-Daniels-Midland Co", row, doc)
    assert [r["flag_type"] for r in recs] == ["cover_error_correction"]
    assert recs[0]["detail"]["filer_category"] == "Large accelerated filer"


def test_enrich_keeps_id_and_build_with_loader():
    subs = smci_subs()
    docs = {"0001375365-26-000024": read("8k_502_0001375365-26-000024.html")}
    base = flags.flags_from_submissions(SMCI, "Super Micro Computer, Inc.", subs)
    built = flags.build_flags(SMCI, "Super Micro Computer, Inc.", subs, load_document=docs.get)
    by_id = {r["id"]: r for r in built}
    target = [r for r in base if r["accession"] == "0001375365-26-000024"][0]
    enriched = by_id[target["id"]]
    assert enriched["detail"]["source"] == "submissions+document"
    assert enriched["detail"]["weight"] == "higher"
    assert "Weigand" in enriched["excerpt"] or "Long" in enriched["excerpt"]


# ------------------------------------------------------------ cluster rule

def _f(cik, date, ft, hw=False, acc=None):
    acc = acc or f"0000000001-{date[2:4]}-{date[5:7]}{date[8:10]}00"
    return {"record_type": "flag", "id": fs.stable_id("flg_", cik, acc, ft), "cik": cik,
            "company_name": "X", "flag_type": ft, "date": date, "accession": acc, "form": "8-K",
            "url": "https://www.sec.gov/x", "detail": {"higher_weight": hw}, "excerpt": "", "review": "rules"}


def test_cluster_rule():
    c = "0000000001"
    fl = [_f(c, "2024-01-10", "late_filing_notice"),
          _f(c, "2024-03-01", "officer_director_change", hw=False),   # not counted
          _f(c, "2024-06-01", "auditor_change"),
          _f(c, "2024-06-20", "officer_director_change", hw=True),    # counted -> cluster
          _f(c, "2024-07-01", "non_reliance"),                        # within 90 days: no new cluster
          _f(c, "2026-01-01", "late_filing_notice")]
    out = flags.cluster_flags(fl)
    assert len(out) == 1
    cl = out[0]
    assert cl["flag_type"] == "flag_cluster" and cl["date"] == "2024-06-20"
    assert cl["detail"]["distinct_types"] == ["auditor_change", "late_filing_notice",
                                              "officer_departure_higher_weight"]
    assert len(cl["detail"]["flag_ids"]) == 3
    assert flags.cluster_flags(fl)[0]["id"] == cl["id"]


def test_cluster_needs_types_within_window():
    c = "0000000001"
    fl = [_f(c, "2023-01-01", "late_filing_notice"), _f(c, "2023-06-01", "auditor_change"),
          _f(c, "2024-02-01", "non_reliance")]   # first flag is 396 days earlier
    assert flags.cluster_flags(fl) == []


# ------------------------------------------------------------ output helpers

def test_ndjson_is_deterministic(tmp_path):
    recs = flags.flags_from_submissions(SMCI, "Super Micro Computer, Inc.", smci_subs())
    p1, p2 = tmp_path / "a.ndjson.gz", tmp_path / "b.ndjson.gz"
    fs.write_ndjson(recs, str(p1))
    fs.write_ndjson(list(reversed(recs)), str(p2))
    assert p1.read_bytes() == p2.read_bytes()
    assert fs.read_ndjson(str(p1))[0]["record_type"] == "flag"


def test_sqlite_upsert_roundtrip():
    conn = sqlite3.connect(":memory:")
    recs = flags.flags_from_submissions(SMCI, "Super Micro Computer, Inc.", smci_subs())
    fs.upsert_flags(conn, recs, updated_at="2026-01-01T00:00:00+00:00")
    changed = copy.deepcopy(recs[0])
    changed["detail"]["weight"] = "higher"
    fs.upsert_flags(conn, [changed], updated_at="2026-01-02T00:00:00+00:00")
    assert conn.execute("SELECT COUNT(*) FROM feed_flags").fetchone()[0] == len(recs)
    ts = dict(conn.execute("SELECT id, updated_at FROM feed_flags"))
    assert ts[changed["id"]] == "2026-01-02T00:00:00+00:00"
    assert ts[recs[1]["id"]] == "2026-01-01T00:00:00+00:00"
    assert len(fs.load_records(conn, "feed_flags", SMCI)) == len(recs)


def test_parse_date_variants():
    assert fs.parse_date("March 5, 2025") == "2025-03-05"
    assert fs.parse_date("Sept. 5, 2025") == "2025-09-05"
    assert fs.parse_date("5 March 2025") == "2025-03-05"
    assert fs.parse_date("3/5/2025") == "2025-03-05"
    assert fs.parse_date("nothing") is None


# ------------------------------------------------------------ full fixtures

needs_fixtures = pytest.mark.skipif(not (FIXTURES / "manifest.json").exists(),
                                    reason="fixtures not present")


def _manifest():
    return json.loads((FIXTURES / "manifest.json").read_text())


def _loader():
    by_acc = {m["accession"]: m for m in _manifest()}

    def load(acc):
        m = by_acc.get(acc)
        if not m:
            return None
        return gzip.open(FIXTURES / m["path"].removeprefix("fixtures/")).read()
    return load


def _subs(cik):
    return json.loads(gzip.open(FIXTURES / "submissions" / f"CIK{cik}.json.gz").read())


@needs_fixtures
def test_fixture_metadata_counts():
    expect = {
        "0000012927": {"officer_director_change": 28},
        "0000007084": {"officer_director_change": 19, "periodic_report_amendment": 4,
                       "late_filing_notice": 2, "non_reliance": 1},
        "0001375365": {"officer_director_change": 31, "delisting_notice": 14, "late_filing_notice": 13,
                       "periodic_report_amendment": 3, "auditor_change": 3, "non_reliance": 1},
    }
    for cik, want in expect.items():
        s = _subs(cik)
        got = Counter(r["flag_type"] for r in flags.flags_from_submissions(cik, s["name"], s))
        assert dict(got) == want, cik


@needs_fixtures
def test_fixture_every_8k_and_nt_parses():
    load = _loader()
    names = {m["cik"]: _subs(str(m["cik"]).zfill(10))["name"] for m in _manifest() if m["form"] == "8-K"}
    for m in _manifest():
        if m["form"] == "8-K":
            text = fs.html_to_text(load(m["accession"]))
            sec = flags.item_section(text, "5.02")
            assert sec, m["accession"]
            p = flags.parse_item_502(sec, names[m["cik"]])
            assert p["events"] or p["compensatory_arrangement_only"], m["accession"]
        elif m["form"].startswith("NT "):
            p = flags.parse_nt(load(m["accession"]))
            assert p["period_ended"] and p["narrative_chars"] > 500, m["accession"]


@needs_fixtures
def test_fixture_build_flags_adm_cluster_and_cover():
    s = _subs("0000007084")
    recs = flags.build_flags("0000007084", s["name"], s, _loader())
    c = Counter(r["flag_type"] for r in recs)
    assert c["cover_error_correction"] == 1
    assert c["flag_cluster"] == 2
    ids = [r["id"] for r in recs]
    assert len(ids) == len(set(ids))
