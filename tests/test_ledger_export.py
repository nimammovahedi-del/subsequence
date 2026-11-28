"""Store, inquiry ledger, labels, exhibit 21, export and CLI on a small
synthetic company (no fixtures needed)."""

import gzip
import hashlib
import json

import pytest

from subsequence import store
from subsequence.edgar import FilingRef
from subsequence.exhibit21 import (exhibit_types_from_index_html, find_exhibit21, find_exhibit21_typed,
                                   html_to_text)
from subsequence.export import export
from subsequence.inquiries import build_threads, chunks
from subsequence.labels import apply_labels, read_labels, review_queue
from subsequence.pipeline import build_changes
from subsequence.segment import Section

CIK = "0000000042"
BASE = "On June 30, 2023, the Company received a voluntary document request from the SEC relating to " \
       "intersegment sales between the Company's Nutrition reporting segment and other segments."
GENERIC = "The Company is routinely involved in a number of legal actions and receives inquiries from regulators " \
          "from time to time in the ordinary course of business."
CLASS = "On September 4, 2019, AOT Holding AG filed a putative class action in federal district court in Urbana, " \
        "Illinois, alleging that the Company sought to manipulate ethanol prices."
FILINGS = [
    # accession, form, filed, report, contingencies paragraphs
    ("0000000042-24-000001", "10-K", "2024-02-15", "2023-12-31", [GENERIC, "Intersegment Sales Investigation", BASE, CLASS]),
    ("0000000042-24-000002", "10-Q", "2024-05-01", "2024-03-31",
     [GENERIC, "Intersegment Sales Investigation", BASE + " The Company is cooperating with the SEC.", CLASS]),
    ("0000000042-24-000003", "10-Q", "2024-08-01", "2024-06-30",
     [GENERIC, "Intersegment Sales Investigation", BASE + " The Company is cooperating with the SEC.",
      "In July 2024, the Department of Justice issued a grand jury subpoena to the Company relating to the "
      "pricing of Widget Line products sold in Ohio.", CLASS]),
    ("0000000042-24-000004", "10-Q", "2024-11-01", "2024-09-30",
     [GENERIC, "In July 2024, the Department of Justice issued a grand jury subpoena to the Company relating to the "
      "pricing of Widget Line products sold in Ohio. In October 2024 the Department of Justice informed the Company "
      "that it had closed its investigation and declined to pursue the matter.",
      CLASS.replace("ethanol prices.", "ethanol prices. The court dismissed the case with prejudice on May 1, 2024.")]),
]


def _ref(acc, form, filed, report):
    url = f"https://www.sec.gov/Archives/edgar/data/42/{acc.replace('-', '')}/doc.htm"
    return FilingRef(CIK, acc, form, filed, report, "doc.htm", url, "")


@pytest.fixture()
def con(tmp_path):
    c = store.connect(tmp_path / "t.sqlite")
    store.upsert_company(c, CIK, "Example Foods Inc", "EXF")
    for acc, form, filed, report, paras in FILINGS:
        store.upsert_filing(c, _ref(acc, form, filed, report))
        store.replace_sections(c, acc, {
            "contingencies": Section("contingencies", paras, "ixbrl:LegalMattersAndContingenciesTextBlock"),
            "legal_proceedings": Section("legal_proceedings", ["See Note 9."], "item_heading", xref="Note 9"),
        })
    c.commit()
    return c


def test_store_upserts_are_idempotent(con):
    acc, form, filed, report, paras = FILINGS[0]
    for _ in range(2):
        store.upsert_company(con, CIK, "", "")  # blank values never overwrite
        store.upsert_filing(con, _ref(acc, form, filed, report))
        store.replace_sections(con, acc, {"contingencies": Section("contingencies", paras, "x")})
    assert con.execute("SELECT name FROM companies").fetchone()[0] == "Example Foods Inc"
    assert con.execute("SELECT COUNT(*) FROM filings").fetchone()[0] == 4
    ids = [r[0] for r in con.execute("SELECT id FROM paragraphs WHERE accession=? ORDER BY ord", (acc,))]
    assert ids[0] == store.paragraph_id(acc, "contingencies", 0)
    assert len(ids) == len(paras)


def test_changes_and_threads(con):
    rows = build_changes(con, CIK)
    assert rows == build_changes(con, CIK)  # deterministic, same ids on rebuild
    types = {(r["to_accession"][-1], r["kind"], r["change_type"]) for r in rows}
    assert ("2", "contingencies", "modified") in types  # cooperation sentence added
    assert ("4", "contingencies", "removed") in types  # SEC paragraph gone
    threads = build_threads(con, CIK)
    store.replace_inquiries(con, CIK, threads)
    by_agency = {t["agency_or_court"]: t for t in threads}
    sec = by_agency["SEC"]
    assert sec["first_date"] == "2024-02-15" and sec["last_date"] == "2024-08-01"
    assert sec["status"] == "not_in_latest"
    assert sec["title"] == "SEC inquiry: Intersegment Sales Investigation"
    assert [m["change_type"] for m in sec["mentions"]] == ["first_mention", "modified", "unchanged"]
    doj = by_agency["DOJ"]
    assert doj["matter_type"] == "subpoena"
    assert doj["status"] == "outcome_stated" and "declined to pursue" in doj["outcome_text"]
    assert all(t["id"].startswith("inq_") and len(t["id"]) == 20 for t in threads)
    # the class action and the generic paragraph are not inquiries
    assert len(threads) == 2
    assert [t["id"] for t in build_threads(con, CIK)] == [t["id"] for t in threads]


def test_chunks_split_new_event():
    para = ("Multiple legal actions were initiated as a result of the October 2018 accident of Lion Air Flight 610. "
            "On January 7, 2021, we entered into a Deferred Prosecution Agreement with the U.S. Department of Justice "
            "that resolved the Department of Justice's investigation into us regarding the 737 MAX. "
            "Multiple legal actions were initiated as a result of the January 5, 2024 Alaska Airlines Flight 1282 "
            "accident. We are also subject to multiple governmental and regulatory investigations relating to the "
            "Alaska Airlines Flight 1282 accident.")
    cs = chunks(para)
    assert len(cs) == 2
    assert cs[1][0].startswith("Multiple legal actions were initiated as a result of the January 5, 2024")


def test_labels_merge_and_review_queue(con, tmp_path):
    build_changes(con, CIK)
    threads = build_threads(con, CIK)
    store.replace_inquiries(con, CIK, threads)
    con.commit()
    q = review_queue(con, limit=50)
    assert q and q == review_queue(con, limit=50)
    assert all(x["id"].startswith(("chg_", "inq_")) for x in q)
    prios = [x["priority"] for x in q]
    assert prios == sorted(prios, reverse=True)
    chg = next(x for x in q if x["record_type"] == "change")
    inq = threads[0]
    d = tmp_path / "labels"
    d.mkdir()
    (d / "2026-11-batch1.jsonl").write_text(
        json.dumps({"id": chg["id"], "tags": ["government_inquiry"], "materiality": 0.9, "review": "model"}) + "\n"
        + json.dumps({"id": inq["id"], "title": "SEC: intersegment sales", "matter_type": "investigation",
                      "agency": "SEC", "same_matter_as": None}) + "\n")
    assert set(read_labels(d)) == {chg["id"], inq["id"]}
    assert apply_labels(con, d) == 2
    r = con.execute("SELECT tags, materiality, review FROM changes WHERE id=?", (chg["id"],)).fetchone()
    assert json.loads(r["tags"]) == ["government_inquiry"] and r["materiality"] == 0.9 and r["review"] == "model"
    i = con.execute("SELECT title, review FROM inquiries WHERE id=?", (inq["id"],)).fetchone()
    assert i["title"] == "SEC: intersegment sales" and i["review"] == "model"
    assert all(x["id"] not in (chg["id"], inq["id"]) for x in review_queue(con))
    (d / "bad.jsonl").write_text('{"id": "chg_x", "materiality": 5}\n')
    with pytest.raises(ValueError):
        apply_labels(con, d)


def test_export_contract(con, tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1764288000")
    build_changes(con, CIK)
    store.replace_inquiries(con, CIK, build_threads(con, CIK))
    con.commit()
    out = tmp_path / "dist"
    export(con, out)
    ex = out / "exports" / "v1"
    man = json.loads((ex / "manifest.json").read_text())
    assert man["generated_at"] == "2025-11-28T00:00:00Z"
    assert {f["name"] for f in man["files"]} == {"inquiries.ndjson.gz", "flags.ndjson.gz", "plans.ndjson.gz",
                                                 "exhibit21.ndjson.gz"}
    for f in man["files"]:
        data = (ex / f["name"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == f["sha256"] and len(data) == f["bytes"]
        assert len(gzip.decompress(data).splitlines()) == f["count"]
    recs = [json.loads(x) for x in gzip.decompress((ex / "inquiries.ndjson.gz").read_bytes()).splitlines()]
    keys = {"record_type", "id", "cik", "company_name", "title", "matter_type", "agency_or_court", "status",
            "first_mentioned", "last_mentioned", "events", "confidence", "review", "page_url", "updated_at",
            "absence_note", "absence_evidence", "absent_from_later_annual", "absence_verified", "merged_from"}
    for r in recs:
        assert set(r) == keys
        assert r["record_type"] == "inquiry" and r["review"] == "rules"
        assert r["matter_type"] in {"investigation", "subpoena", "litigation", "other"}
        assert r["status"] in {"mentioned_in_latest", "not_in_latest", "outcome_stated"}
        assert set(r["first_mentioned"]) == {"accession", "form", "filed_date", "url"}
        assert all(len(e["excerpt"]) <= 300 and e["url"].startswith("https://www.sec.gov/") for e in r["events"])
        assert 0 <= r["confidence"] <= 1
    sec = next(r for r in recs if r["agency_or_court"] == "SEC")
    assert [e["change_type"] for e in sec["events"]] == ["first_mention", "modified", "last_mention", "not_mentioned"]
    _wq = json.loads((out / "api" / "v1" / "went-quiet.json").read_text())
    quiet = _wq["inquiries"] + _wq["unverified_candidates"]
    # listed only when a later annual report also leaves the matter out
    assert [q["id"] for q in quiet] == [r["id"] for r in recs
                                        if r["status"] == "not_in_latest" and r["absent_from_later_annual"]]
    assert sec["status"] == "not_in_latest"
    bundle = json.loads((out / "api" / "v1" / "company" / f"{CIK}.json").read_text())
    assert bundle["company"]["ticker"] == "EXF" and len(bundle["filings"]) == 4
    assert bundle["changes"] and bundle["inquiries"]
    idx = json.loads((out / "api" / "v1" / "index.json").read_text())
    assert idx["companies"][0]["bundle"] == f"company/{CIK}.json"
    # byte-identical rerun
    first = {p.name: p.read_bytes() for p in ex.iterdir()}
    export(con, out)
    assert first == {p.name: p.read_bytes() for p in ex.iterdir()}


INDEX = {"directory": {"item": [
    {"name": "0000012927-25-000015-index.html"}, {"name": "R21.htm"}, {"name": "a202412dec3110kex1021.htm"},
    {"name": "a202412dec3110kex211.htm"}, {"name": "a202412dec3110kex21.htm"}, {"name": "ba-20241231.htm"}]}}


def test_exhibit21_lookup():
    assert find_exhibit21(INDEX) == "a202412dec3110kex21.htm"
    assert find_exhibit21({"directory": {"item": [{"name": "smci-ex211_2022630xxex211s.htm"}]}}) == \
        "smci-ex211_2022630xxex211s.htm"
    assert find_exhibit21({"directory": {"item": [{"name": "x-ex1021.htm"}, {"name": "R21.htm"}]}}) is None
    html = ("<table><tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th></tr>"
            "<tr><td>1</td><td>10-K</td><td>ba-20241231.htm</td><td>10-K</td></tr>"
            "<tr><td>9</td><td>EX-21</td><td>a202412dec3110kex21.htm</td><td>EX-21</td></tr></table>")
    assert find_exhibit21_typed(exhibit_types_from_index_html(html)) == "a202412dec3110kex21.htm"
    assert html_to_text("<html><body><p>Boeing Capital Corp</p><p>Delaware</p></body></html>") == \
        "Boeing Capital Corp\nDelaware"


def test_exhibit21_collect_uses_source(con):
    from subsequence.exhibit21 import collect

    class Src:
        def filing_index(self, cik, acc):
            return INDEX if acc.endswith("01") else None

        def filing_file(self, cik, acc, name):
            return b"<p>Sub One LLC</p>" if name.endswith("ex21.htm") else None

    assert collect(con, Src(), CIK) == 1
    r = con.execute("SELECT * FROM exhibit21").fetchone()
    assert (r["fiscal_year"], r["document"], r["text"]) == (2023, "a202412dec3110kex21.htm", "Sub One LLC")


def test_went_quiet_needs_a_later_annual_report():
    from subsequence.inquiries import went_quiet
    base = {"status": "not_in_latest", "absence_note": None}
    assert went_quiet({**base, "absent_from_later_annual": True})
    assert not went_quiet({**base, "absent_from_later_annual": False})
    assert not went_quiet({**base, "absent_from_later_annual": True, "absence_note": "reworded_still_present"})
    assert not went_quiet({"status": "mentioned_in_latest", "absence_note": None, "absent_from_later_annual": True})


def test_went_quiet_file_separates_verified_from_candidates(con, tmp_path):
    build_changes(con, CIK)
    store.replace_inquiries(con, CIK, build_threads(con, CIK))
    con.commit()
    out = tmp_path / "dist"
    export(con, out)
    wq = json.loads((out / "api" / "v1" / "went-quiet.json").read_text())
    assert set(wq) == {"schema_version", "inquiries", "unverified_candidates"}
    # nothing is labelled in this test, so nothing may be published as verified
    assert wq["inquiries"] == []
    assert all(i["absence_verified"] is not True for i in wq["unverified_candidates"])
