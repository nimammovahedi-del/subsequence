"""Sharded-then-merged equals unsharded, incremental equals full, size
targets and review packets, on the real fixtures (skipped when absent)."""

import json
from pathlib import Path

import pytest
from ss_helpers import FIXTURES, needs_fixtures

from subsequence import store
from subsequence.cli import main
from subsequence.edgar import FixtureSource

# ADM has 24 filings and a not_in_latest thread; the others are small
COMPANIES = "ADM,GOOGL,JNJ,HON,XOM,MMM"


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    if FIXTURES is None:
        pytest.skip("fixtures not available")
    mp = pytest.MonkeyPatch()
    mp.setenv("SOURCE_DATE_EPOCH", "1764288000")
    d = tmp_path_factory.mktemp("shards")
    fx = ["--source", "fixtures", "--fixtures", str(FIXTURES), "--companies", COMPANIES]
    assert main(["--db", str(d / "full.sqlite"), "run-all", *fx, "--out", str(d / "full"),
                 "--review-out", str(d / "packets")]) == 0
    for i in (1, 2, 3):
        db = str(d / f"shard{i}.sqlite")
        assert main(["--db", db, "ingest", *fx, "--shard", f"{i}/3"]) == 0
        assert main(["--db", db, "build", "--source", "fixtures", "--fixtures", str(FIXTURES)]) == 0
    assert main(["--db", str(d / "merged.sqlite"), "merge", *(str(d / f"shard{i}.sqlite") for i in (3, 1, 2)),
                 "--out", str(d / "merged"), "--review-out", str(d / "merged-packets")]) == 0
    yield d
    mp.undo()


@needs_fixtures
def test_sharded_merge_equals_unsharded(runs):
    full, merged = _files(runs / "full"), _files(runs / "merged")
    assert sorted(full) == sorted(merged)
    for name in full:
        assert full[name] == merged[name], name
    shard_companies = [set(r[0] for r in store.connect(runs / f"shard{i}.sqlite").execute("SELECT cik FROM companies"))
                       for i in (1, 2, 3)]
    assert sum(len(s) for s in shard_companies) == 6 and not (shard_companies[0] & shard_companies[1])


@needs_fixtures
def test_merged_review_packets_equal_unsharded(runs):
    assert _files(runs / "packets") == _files(runs / "merged-packets")


@needs_fixtures
def test_list_companies(capsys):
    fx = ["--source", "fixtures", "--fixtures", str(FIXTURES)]
    assert main(["list-companies", *fx, "--companies", COMPANIES]) == 0
    all_ciks = capsys.readouterr().out.strip().split(",")
    assert len(all_ciks) == 6 and all_ciks == sorted(all_ciks)
    parts = []
    for i in (1, 2, 3):
        assert main(["list-companies", *fx, "--companies", COMPANIES, "--shard", f"{i}/3"]) == 0
        parts.extend(capsys.readouterr().out.strip().split(","))
    assert sorted(parts) == all_ciks


@needs_fixtures
def test_size_targets_on_fixtures(runs):
    from subsequence import export as E
    api = runs / "full" / "api" / "v1"
    for p in (api / "company").glob("*.json"):
        cik = p.stem
        files = [p, *sorted((api / "company" / cik).glob("*.json"))]
        assert p.stat().st_size <= E.COMPANY_FILE_MAX
        assert all(f.stat().st_size <= E.FILE_MAX for f in files)
        assert len(files) <= E.JSON_FILES_PER_COMPANY_MAX
        b = json.loads(p.read_text())
        listed = {f["path"] for f in b["change_files"]}
        assert listed == {str(f.relative_to(api)) for f in files[1:]}
        n_index = sum(len(g["items"]) for g in b["changes"])
        assert n_index == sum(v["indexed"] for v in b["change_counts"].values())


@needs_fixtures
def test_review_packets_on_fixtures(runs):
    packets = sorted((runs / "packets").glob("*.json"))
    assert packets and all(p.stat().st_size <= 400_000 for p in packets)
    adm = json.loads((runs / "packets" / "0000007084.json").read_text())
    quiet = [e for e in adm["inquiries"] if e["status"] == "not_in_latest"]
    assert quiet and quiet[0]["next_comparable_filing"]["candidates"]
    assert any("intersegment" in m["paragraph_text"].lower() for m in quiet[0]["mentions"])


class _UntilSource(FixtureSource):
    """Fixtures as they looked on ``until``: later filings do not exist yet."""

    def __init__(self, root, until):
        super().__init__(root)
        self.until = until
        self.asked = []

    def filings(self, cik, forms=("10-K", "10-Q"), since=None):
        self.asked.append((cik, since))
        return [f for f in super().filings(cik, forms, since) if f.filed_date < self.until]


@needs_fixtures
def test_since_last_incremental_equals_full(tmp_path, monkeypatch):
    from subsequence.export import export
    from subsequence.pipeline import build, ingest
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1764288000")
    companies = ["ADM", "HON"]
    full = store.connect(tmp_path / "full.sqlite")
    src = FixtureSource(FIXTURES)
    ingest(full, src, companies)
    build(full, src)
    export(full, tmp_path / "full")

    inc = store.connect(tmp_path / "inc.sqlite")
    early = _UntilSource(FIXTURES, "2026-11-01")  # before ADM's last two filings, after HON's
    ingest(inc, early, companies)
    build(inc, early)
    hon_changes = inc.execute("SELECT COUNT(*) FROM changes WHERE cik='0000773840'").fetchone()[0]
    later = _UntilSource(FIXTURES, "9999")
    assert ingest(inc, later, since_last=True) == ["0000007084", "0000773840"]
    latest = dict(later.asked)
    assert "2026-01-01" < latest["0000007084"] < "2026-11-01" and latest["0000773840"] == "2026-10-22"
    stats = build(inc, later, incremental=True)
    assert stats["rebuilt_ciks"] == ["0000007084"]  # HON had no new filings
    assert inc.execute("SELECT COUNT(*) FROM changes WHERE cik='0000773840'").fetchone()[0] == hon_changes
    export(inc, tmp_path / "inc")
    a, b = _files(tmp_path / "full"), _files(tmp_path / "inc")
    assert sorted(a) == sorted(b)
    assert all(a[k] == b[k] for k in a)
    # nothing new: nothing rebuilt
    ingest(inc, later, since_last=True)
    assert build(inc, later, incremental=True)["rebuilt_ciks"] == []
