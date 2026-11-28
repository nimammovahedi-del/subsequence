"""End to end over the real fixtures (skipped when they are absent)."""

import gzip
import json
import sqlite3

import pytest
from ss_helpers import FIXTURES, needs_fixtures

from subsequence.cli import main


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    if FIXTURES is None:
        pytest.skip("fixtures not available")
    d = tmp_path_factory.mktemp("run")
    db = d / "s.sqlite"
    rc = main(["--db", str(db), "run-all", "--source", "fixtures", "--fixtures", str(FIXTURES),
               "--companies", "BA,ADM,SMCI", "--out", str(d / "dist")])
    assert rc == 0
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    return con, d


def _threads(con, ticker):
    return con.execute("""SELECT i.* FROM inquiries i JOIN companies c USING(cik) WHERE c.ticker=?
                          ORDER BY i.first_date""", (ticker,)).fetchall()


@needs_fixtures
def test_coverage_on_three_companies(built):
    con, _ = built
    n = con.execute("SELECT COUNT(*) FROM filings").fetchone()[0]
    assert n == 72
    lp = con.execute("SELECT COUNT(*) FROM sections WHERE kind='legal_proceedings'").fetchone()[0]
    assert lp == 72
    rf10k = con.execute("""SELECT COUNT(*) FROM sections s JOIN filings f USING(accession)
                           WHERE s.kind='risk_factors' AND f.form='10-K'""").fetchone()[0]
    assert rf10k == 18


@needs_fixtures
def test_adm_intersegment_thread(built):
    con, _ = built
    t = [r for r in _threads(con, "ADM") if "SEC" in r["agency_or_court"] and "DOJ" in r["agency_or_court"]]
    assert t, "ADM DOJ/SEC inquiry thread missing"
    t = t[0]
    assert t["first_date"] == "2024-03-12"  # first 10-K after the January 2024 announcement
    assert t["last_date"] == "2025-11-04"  # no longer in the 2026 10-K
    assert t["status"] == "not_in_latest"
    assert "intersegment" in con.execute("SELECT text FROM inquiry_mentions WHERE inquiry_id=? LIMIT 1",
                                         (t["id"],)).fetchone()[0].lower()


@needs_fixtures
def test_smci_threads(built):
    con, _ = built
    ts = _threads(con, "SMCI")
    late_2024 = [t for t in ts if t["first_date"] == "2025-02-25" and "DOJ" in t["agency_or_court"]]
    assert late_2024 and late_2024[0]["matter_type"] == "subpoena"
    assert any(t["first_date"] < "2022-01-01" and "SEC" in t["agency_or_court"] for t in ts)


@needs_fixtures
def test_boeing_threads(built):
    con, _ = built
    ts = _threads(con, "BA")
    texts = " ".join(r[0] for t in ts for r in con.execute(
        "SELECT text FROM inquiry_mentions WHERE inquiry_id=?", (t["id"],)))
    assert len(ts) >= 3
    assert "737 MAX" in texts and "door plug" in texts


@needs_fixtures
def test_exports_written(built):
    _, d = built
    man = json.loads((d / "dist" / "exports" / "v1" / "manifest.json").read_text())
    counts = {f["name"]: f["count"] for f in man["files"]}
    assert counts["inquiries.ndjson.gz"] >= 8
    recs = [json.loads(x) for x in gzip.open(d / "dist" / "exports" / "v1" / "inquiries.ndjson.gz")]
    assert all(r["first_mentioned"]["url"].startswith("https://www.sec.gov/Archives/") for r in recs)
    for word in ("closed", "dropped"):
        assert not any(word in r["status"] for r in recs)


@needs_fixtures
def test_review_queue_cli(built, tmp_path):
    _, d = built
    out = tmp_path / "q.jsonl"
    assert main(["--db", str(d / "s.sqlite"), "review-queue", "--out", str(out), "--limit", "25"]) == 0
    lines = [json.loads(x) for x in out.read_text().splitlines()]
    assert len(lines) == 25 and all("fields_to_label" in x for x in lines)
