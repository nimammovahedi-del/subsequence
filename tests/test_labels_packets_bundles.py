"""Labels (drop, merge, absence notes), review packets, split company bundles,
sharding helpers and database merge, on a small synthetic company (no
fixtures needed)."""

import json

import pytest

from subsequence import export as E
from subsequence import store
from subsequence.edgar import FilingRef
from subsequence.export import export, split_changes
from subsequence.inquiries import resolved_threads
from subsequence.labels import apply_labels
from subsequence.packets import MAX_BYTES, company_packet, fit, write_packets
from subsequence.pipeline import build_changes, parse_shard, shard_select
from subsequence.segment import Section

CIK = "0000000099"
F = [("0000000099-24-000001", "10-Q", "2024-05-01"),
     ("0000000099-24-000002", "10-Q", "2024-08-01"),
     ("0000000099-25-000003", "10-K", "2025-02-15"),
     ("0000000099-25-000004", "10-Q", "2025-05-01")]

WIDGET = "In March 2024, the SEC issued a subpoena to the Company requesting documents about widget pricing in Ohio."
WIDGET2 = WIDGET + " The Company is cooperating with the SEC."
WIDGET_NEW = ("The SEC continues its investigation of the pricing of widgets sold in Ohio, which began with a "
              "subpoena in March 2024; the Company continues to cooperate.")
FTC = "In April 2024, the FTC opened an inquiry into the Company's gadget subscription renewals."
FTC_MERGED = ("The Company is subject to inquiries from regulators, including the FTC inquiry into gadget "
              "subscription renewals and other matters in the ordinary course.")
DOL = "In May 2024, the Department of Labor began an audit of the Company's overtime practices in Texas."
DOL_DONE = "The Department of Labor audit of overtime practices in Texas concluded in 2024 with no findings."
ROUTINE = "From time to time the Company receives inquiries from government agencies in the ordinary course."
EPA = "In June 2024, the EPA requested information about emissions at the Company's Kansas plant."
EPA2 = EPA + " The Company responded in July 2024."
LONG = "In July 2024, the CFPB issued a civil investigative demand about lending disclosures. " + "Detail. " * 1500

PARAS = {
    0: [WIDGET, FTC, DOL, ROUTINE, EPA, LONG],
    1: [WIDGET2, EPA2, LONG + " More."],
    2: [WIDGET_NEW],
    3: [WIDGET_NEW, FTC_MERGED, DOL_DONE, "Unrelated text about leases and property obligations in Kansas."],
}


def _ref(acc, form, filed, cik=CIK):
    return FilingRef(cik, acc, form, filed, filed, "d.htm",
                     f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/d.htm", "")


def _thread(n, mentions, status, title, agency, matter="investigation", outcome=None):
    """mentions: [(filing index, paragraph ord, change_type)]."""
    ms = []
    for fi, ordn, ct in mentions:
        acc, form, filed = F[fi]
        ms.append({"accession": acc, "paragraph_id": store.paragraph_id(acc, "contingencies", ordn),
                   "kind": "contingencies", "filed_date": filed, "change_type": ct,
                   "text": PARAS[fi][ordn]})
    first, last = ms[0], ms[-1]
    return {"id": f"inq_{n:016x}", "cik": CIK, "title": title, "matter_type": matter, "agency_or_court": agency,
            "status": status, "first_accession": first["accession"], "last_accession": last["accession"],
            "first_date": first["filed_date"], "last_date": last["filed_date"], "anchor": title.lower(),
            "confidence": 0.7, "review": "rules", "outcome_text": outcome, "mentions": ms}


WIDGET_A = _thread(1, [(0, 0, "first_mention"), (1, 0, "modified")], "not_in_latest", "SEC subpoena: widget", "SEC",
                   "subpoena")
WIDGET_B = _thread(2, [(2, 0, "first_mention"), (3, 0, "unchanged")], "mentioned_in_latest", "SEC inquiry: pricing",
                   "SEC")
FTC_T = _thread(3, [(0, 1, "first_mention")], "not_in_latest", "FTC inquiry: gadget", "FTC")
DOL_T = _thread(4, [(0, 2, "first_mention")], "not_in_latest", "DOL inquiry: overtime", "DOL")
ROUTINE_T = _thread(5, [(0, 3, "first_mention")], "not_in_latest", "Government inquiry: routine", "")
EPA_T = _thread(6, [(0, 4, "first_mention"), (1, 1, "modified")], "not_in_latest", "EPA inquiry: Kansas", "EPA")
CFPB_T = _thread(7, [(0, 5, "first_mention"), (1, 2, "modified")], "not_in_latest", "CFPB subpoena: lending",
                 "CFPB", "subpoena")
THREADS = [WIDGET_A, WIDGET_B, FTC_T, DOL_T, ROUTINE_T, EPA_T, CFPB_T]


def make_db(path, cik=CIK, name="Example Widgets Inc"):
    con = store.connect(path)
    store.upsert_company(con, cik, name, "EXW")
    for i, (acc, form, filed) in enumerate(F):
        acc = acc.replace(CIK, cik)
        store.upsert_filing(con, _ref(acc, form, filed, cik))
        store.replace_sections(con, acc, {
            "contingencies": Section("contingencies", PARAS[i], "ixbrl:CommitmentsAndContingencies",
                                     heading="Note 9. Contingencies"),
            "legal_proceedings": Section("legal_proceedings", ["See Note 9."], "item_heading", xref="Note 9"),
        })
    build_changes(con, cik)
    if cik == CIK:
        store.replace_inquiries(con, cik, [dict(t) for t in THREADS])
    con.commit()
    return con


@pytest.fixture()
def con(tmp_path):
    return make_db(tmp_path / "t.sqlite")


def _labels(tmp_path, *recs):
    d = tmp_path / "labels"
    d.mkdir(exist_ok=True)
    (d / "2026-11-28-a.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    return d


LABELS = [
    {"id": WIDGET_B["id"], "same_matter_as": WIDGET_A["id"]},
    {"id": WIDGET_A["id"], "title": "SEC investigation: widget pricing in Ohio", "agency": "SEC",
     "matter_type": "investigation"},
    {"id": FTC_T["id"], "absence_note": "merged_into_other_paragraph",
     "absence_evidence": "including the FTC inquiry into gadget subscription renewals"},
    {"id": DOL_T["id"], "absence_note": "outcome_stated_elsewhere",
     "absence_evidence": "concluded in 2024 with no findings"},
    {"id": ROUTINE_T["id"], "drop": True, "note": "routine boilerplate"},
    {"id": EPA_T["id"], "absence_note": "absent", "review": "human"},
]


def _export(con, tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1764288000")
    out = tmp_path / "dist"
    export(con, out)
    import gzip
    recs = [json.loads(x) for x in gzip.open(out / "exports" / "v1" / "inquiries.ndjson.gz")]
    _wq = json.loads((out / "api" / "v1" / "went-quiet.json").read_text())
    quiet = _wq["inquiries"] + _wq["unverified_candidates"]
    bundle = json.loads((out / "api" / "v1" / "company" / f"{CIK}.json").read_text())
    return out, {r["id"]: r for r in recs}, [q["id"] for q in quiet], bundle


def test_rules_only_export(con, tmp_path, monkeypatch):
    _, recs, quiet, _ = _export(con, tmp_path, monkeypatch)
    assert len(recs) == 7
    assert all(r["absence_note"] is None and r["merged_from"] == [] for r in recs.values())
    assert set(quiet) == {t["id"] for t in THREADS if t["status"] == "not_in_latest"}


def test_labels_drop_merge_and_absence(con, tmp_path, monkeypatch):
    assert apply_labels(con, _labels(tmp_path, *LABELS)) == 6
    con.commit()
    _, recs, quiet, bundle = _export(con, tmp_path, monkeypatch)
    # dropped: gone from exports, bundle and went-quiet
    assert ROUTINE_T["id"] not in recs and ROUTINE_T["id"] not in quiet
    assert ROUTINE_T["id"] not in {i["id"] for i in bundle["inquiries"]}
    # merged: one thread under the root id, union of mentions, status recomputed
    assert WIDGET_B["id"] not in recs
    w = recs[WIDGET_A["id"]]
    assert w["merged_from"] == [WIDGET_B["id"]]
    assert w["title"] == "SEC investigation: widget pricing in Ohio" and w["matter_type"] == "investigation"
    assert w["first_mentioned"]["accession"] == F[0][0] and w["last_mentioned"]["accession"] == F[3][0]
    assert w["status"] == "mentioned_in_latest" and w["absence_note"] is None
    assert [e["change_type"] for e in w["events"]] == ["first_mention", "modified", "modified", "last_mention"]
    assert WIDGET_A["id"] not in quiet
    # reworded / merged into another paragraph: still not_in_latest, but not "went quiet"
    f = recs[FTC_T["id"]]
    assert f["status"] == "not_in_latest" and f["absence_note"] == "merged_into_other_paragraph"
    assert FTC_T["id"] not in quiet
    # outcome stated elsewhere: exported as outcome_stated
    d = recs[DOL_T["id"]]
    assert d["status"] == "outcome_stated" and d["absence_note"] == "outcome_stated_elsewhere"
    assert d["absence_evidence"] == "concluded in 2024 with no findings"
    # confirmed absent: stays in went-quiet
    assert recs[EPA_T["id"]]["absence_note"] == "absent" and recs[EPA_T["id"]]["review"] == "human"
    assert set(quiet) == {EPA_T["id"], CFPB_T["id"]}
    for r in recs.values():
        assert r["status"] in {"mentioned_in_latest", "not_in_latest", "outcome_stated"}
    # removing the labels restores the rule output (labels are re-applied from scratch)
    (tmp_path / "labels" / "2026-11-28-a.jsonl").write_text("")
    assert apply_labels(con, tmp_path / "labels") == 0
    rows = {r["id"]: r for r in con.execute("SELECT * FROM inquiries")}
    assert rows[WIDGET_A["id"]]["title"] == "SEC subpoena: widget" and rows[WIDGET_A["id"]]["review"] == "rules"
    assert not any(r["dropped"] or r["same_matter_as"] or r["absence_note"] for r in rows.values())
    assert len(resolved_threads(con, CIK)) == 7


def test_merge_chain_and_bad_pointers(con, tmp_path):
    apply_labels(con, _labels(tmp_path,
                              {"id": WIDGET_B["id"], "same_matter_as": WIDGET_A["id"]},
                              {"id": WIDGET_A["id"], "same_matter_as": EPA_T["id"]},  # chain B -> A -> EPA
                              {"id": FTC_T["id"], "same_matter_as": "inq_ffffffffffffffff"},  # unknown: ignored
                              {"id": DOL_T["id"], "same_matter_as": CFPB_T["id"]},
                              {"id": CFPB_T["id"], "same_matter_as": DOL_T["id"]}))  # cycle: not merged into one
    ts = {t["id"]: t for t in resolved_threads(con, CIK)}
    assert sorted(ts[EPA_T["id"]]["merged_from"]) == sorted([WIDGET_A["id"], WIDGET_B["id"]])
    assert ts[EPA_T["id"]]["agency_or_court"] == "SEC; EPA" or ts[EPA_T["id"]]["agency_or_court"] == "EPA; SEC"
    assert FTC_T["id"] in ts
    assert ts[DOL_T["id"]]["merged_from"] == [] and ts[CFPB_T["id"]]["merged_from"] == []


def test_member_drop_and_root_drop(con, tmp_path):
    apply_labels(con, _labels(tmp_path, {"id": WIDGET_B["id"], "same_matter_as": WIDGET_A["id"], "drop": True}))
    ts = {t["id"]: t for t in resolved_threads(con, CIK)}
    assert ts[WIDGET_A["id"]]["merged_from"] == [] and ts[WIDGET_A["id"]]["status"] == "not_in_latest"
    apply_labels(con, _labels(tmp_path, {"id": WIDGET_B["id"], "same_matter_as": WIDGET_A["id"]},
                              {"id": WIDGET_A["id"], "drop": True}))
    ts = {t["id"]: t for t in resolved_threads(con, CIK)}
    assert WIDGET_A["id"] not in ts and WIDGET_B["id"] not in ts


@pytest.mark.parametrize("bad", [
    {"status": "closed"},
    {"absence_note": "gone"},
    {"drop": "yes"},
    {"absense_note": "absent"},
    {"absence_evidence": "x" * 501},
    {"same_matter_as": "chg_0000000000000000"},
    {"review": "rules"},
])
def test_label_validation(con, tmp_path, bad):
    with pytest.raises(ValueError):
        apply_labels(con, _labels(tmp_path, {"id": FTC_T["id"], **bad}))


def test_absence_note_ignored_once_mentioned_again(con, tmp_path):
    # the note was about the filing after F2; once the merge makes the matter current it is moot
    apply_labels(con, _labels(tmp_path, {"id": WIDGET_A["id"], "absence_note": "absent"},
                              {"id": WIDGET_B["id"], "same_matter_as": WIDGET_A["id"]}))
    t = next(t for t in resolved_threads(con, CIK) if t["id"] == WIDGET_A["id"])
    assert t["status"] == "mentioned_in_latest" and t["absence_note"] is None


# -------------------------------------------------------------- packets

def test_review_packet_contents(con):
    pk = company_packet(con, CIK)
    order = sorted(THREADS, key=lambda t: (t["first_date"], t["id"]))
    assert [t["id"] for t in pk["threads"]] == [t["id"] for t in order]
    assert len(pk["inquiries"]) == 7  # all at review "rules"
    e = {x["id"]: x for x in pk["inquiries"]}
    epa = e[EPA_T["id"]]
    assert [m["roles"] for m in epa["mentions"]] == [["first"], ["modified", "last"]]
    assert epa["mentions"][1]["paragraph_text"] == EPA2
    assert epa["mentions"][0]["section_heading"] == "Note 9. Contingencies"
    assert epa["first_mentioned"]["url"].startswith("https://www.sec.gov/Archives/")
    # the next comparable filing skips the 10-K (the matter was only in 10-Qs)
    w = e[WIDGET_A["id"]]
    nxt = w["next_comparable_filing"]
    assert nxt["accession"] == F[3][0] and nxt["form"] == "10-Q"
    assert len(nxt["candidates"]) <= 5 and nxt["candidates"][0]["text"] == WIDGET_NEW
    sims = [c["similarity"] for c in nxt["candidates"]]
    assert sims == sorted(sims, reverse=True) and 0 <= sims[-1] <= sims[0] <= 1
    assert e[WIDGET_B["id"]]["next_comparable_filing"] is None  # mentioned in latest
    assert company_packet(con, CIK) == pk


def test_review_packet_size_cap(con, tmp_path):
    pk = company_packet(con, CIK)
    data, final = fit(pk)
    assert len(data) <= MAX_BYTES
    cfpb = next(x for x in final["inquiries"] if x["id"] == CFPB_T["id"])
    assert "[TRUNCATED:" in cfpb["mentions"][0]["paragraph_text"]
    assert len(cfpb["mentions"][0]["paragraph_text"]) < 6200
    small = len(data) - 4_000
    data, final = fit(pk, max_bytes=small)
    assert len(data) <= small and final["text_cap_chars"] < 6000
    # labelled threads leave the packet; a fully labelled company gets none
    out = tmp_path / "packets"
    (out).mkdir()
    (out / "0000000001.json").write_text("{}")  # stale packet is removed
    st = write_packets(con, out)
    assert st["companies"] == 1 and sorted(p.name for p in out.iterdir()) == [f"{CIK}.json"]
    apply_labels(con, _labels(tmp_path, *[{"id": t["id"]} for t in THREADS]))
    assert company_packet(con, CIK) is None


# -------------------------------------------------------------- bundles

def _fake_changes(n_per_year, years, text_len=400, kind="risk_factors"):
    changes, dates = [], {}
    for y in years:
        for q in range(2):
            acc = f"0000000099-{y % 100:02d}-{q:06d}"
            dates[acc] = f"{y}-0{q + 2}-01"
        for i in range(n_per_year):
            acc = f"0000000099-{y % 100:02d}-{i % 2:06d}"
            changes.append({"id": f"chg_{y:04d}{i:012x}", "kind": kind, "change_type": "modified",
                            "from_accession": acc, "to_accession": acc, "old_text": "a " * text_len,
                            "new_text": "b " * text_len, "similarity": 0.5,
                            "tags": ["boilerplate"] if i % 3 == 0 else ["litigation"], "entities": {},
                            "materiality": round((i % 10) / 10, 1), "review": "rules"})
    changes.sort(key=lambda c: (dates[c["to_accession"]], c["id"]))
    return changes, dates


def test_split_changes_single_and_by_year(monkeypatch):
    changes, dates = _fake_changes(30, [2021, 2022, 2023])
    s = split_changes(CIK, changes, dates)
    assert [rel for rel, _ in s["files"]] == [f"company/{CIK}/changes-risk_factors.json"]
    assert s["counts"]["risk_factors"] == {"total": 90, "boilerplate": 30, "indexed": 60}
    assert sum(len(g["items"]) for g in s["index"]) == 60
    assert all(len(it["snippet"]) <= 200 for g in s["index"] for it in g["items"])
    monkeypatch.setattr(E, "_PACK_BUDGET", 40_000)
    s = split_changes(CIK, changes, dates)
    names = [rel.split("/")[-1] for rel, _ in s["files"]]
    assert len(names) > 1 and all(n.startswith("changes-risk_factors-20") for n in names)
    assert len(set(names)) == len(names)
    got = [c["id"] for _, obj in s["files"] for c in obj["changes"]]
    assert got == [c["id"] for c in changes]
    for _, obj in s["files"]:
        assert len(E._dumps(obj["changes"]).encode()) <= 40_000
    # every index item points at the file that holds its full text
    by_file = {i: {c["id"] for c in obj["changes"]} for i, (_, obj) in enumerate(s["files"])}
    for g in s["index"]:
        assert all(it["id"] in by_file[g["file"]] for it in g["items"])
    s2 = split_changes(CIK, changes, dates, include_boilerplate=False)
    assert sum(len(obj["changes"]) for _, obj in s2["files"]) == 60


def test_fit_snippets_and_size_report():
    changes, dates = _fake_changes(300, [2021, 2022])
    s = split_changes(CIK, changes, dates)
    company = {"changes": s["index"], "filler": "x"}
    full = len(E._dumps(company).encode())
    removed = E.fit_snippets(company, budget=full - 20_000)
    assert removed > 0 and len(E._dumps({**company, "snippets_omitted": removed}).encode()) <= full - 20_000
    kept = [it["materiality"] for g in company["changes"] for it in g["items"] if it["snippet"]]
    dropped = [it["materiality"] for g in company["changes"] for it in g["items"] if not it["snippet"]]
    assert min(kept) >= max(dropped)
    rep = E.size_report({CIK: {f"company/{CIK}.json": 1_200_000, f"company/{CIK}/changes-x.json": 2_500_000,
                               **{f"company/{CIK}/changes-{i}.json": 10 for i in range(10)}}})
    assert len(rep["violations"]) == 3 and "SIZE TARGET EXCEEDED" in E.format_size_report(rep)


def test_export_writes_split_bundle(con, tmp_path, monkeypatch):
    out, _, _, bundle = _export(con, tmp_path, monkeypatch)
    assert set(bundle) >= {"company", "filings", "inquiries", "changes", "change_counts", "change_files"}
    files = bundle["change_files"]
    assert files and all((out / "api" / "v1" / f["path"]).exists() for f in files)
    full = json.loads((out / "api" / "v1" / files[0]["path"]).read_text())
    assert full["changes"][0]["old_text"] is not None or full["changes"][0]["new_text"] is not None
    assert not any("old_text" in it for g in bundle["changes"] for it in g["items"])
    stale = out / "api" / "v1" / "company" / CIK / "changes-old-2001.json"
    stale.write_text("{}")
    export(con, out)
    assert not stale.exists()


# ------------------------------------------------------- shards and merge

def test_shard_select():
    ciks = [str(n) for n in (320193, 12927, 7084, 1375365, 66740, 19617, 200406)]
    parts = [shard_select(ciks, (i, 3)) for i in (1, 2, 3)]
    assert sorted(sum(parts, [])) == sorted(shard_select(ciks, None))
    assert max(map(len, parts)) - min(map(len, parts)) <= 1
    assert parts == [shard_select(list(reversed(ciks)), (i, 3)) for i in (1, 2, 3)]
    assert parse_shard("2/5") == (2, 5) and parse_shard(None) is None
    for bad in ("0/3", "4/3", "x", "1/0"):
        with pytest.raises(ValueError):
            parse_shard(bad)


def test_merge_databases(tmp_path):
    a = make_db(tmp_path / "a.sqlite")
    b = make_db(tmp_path / "b.sqlite", cik="0000000098", name="Other Co")
    a.close()
    b.close()
    m = store.connect(tmp_path / "m.sqlite")
    st = store.merge_databases(m, [tmp_path / "a.sqlite", tmp_path / "b.sqlite"])
    assert st == {"sources": 2, "companies": 2}
    for table in ("companies", "filings", "sections", "paragraphs", "changes", "inquiries", "inquiry_mentions"):
        n = m.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        na, nb = (store.connect(tmp_path / f"{x}.sqlite").execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for x in "ab")
        assert n == na + nb and na > 0
    # merging a source again replaces that company's rows rather than duplicating them
    before = m.execute("SELECT COUNT(*) FROM changes").fetchone()[0]
    store.merge_databases(m, [tmp_path / "a.sqlite"])
    assert m.execute("SELECT COUNT(*) FROM changes").fetchone()[0] == before


def test_migration_adds_columns(tmp_path):
    import sqlite3
    p = tmp_path / "old.sqlite"
    raw = sqlite3.connect(p)
    raw.executescript(store.SCHEMA)
    raw.execute("INSERT INTO companies VALUES ('0000000001', 'Old', 'OLD')")
    raw.execute("""INSERT INTO inquiries(id, cik, title, matter_type, status, first_accession, last_accession,
                   first_date, last_date, anchor, confidence) VALUES ('inq_0000000000000001', '0000000001', 'T',
                   'other', 'not_in_latest', 'a', 'a', '2024-01-01', '2024-01-01', 'x', 0.5)""")
    raw.commit()
    raw.close()
    con = store.connect(p)
    r = con.execute("SELECT rule_title, dropped, absence_note FROM inquiries").fetchone()
    assert (r[0], r[1], r[2]) == ("T", 0, None)


def test_refresh_feeds_skips_unchanged_submissions(con, monkeypatch):
    from subsequence import flags as flags_mod
    from subsequence import plans as plans_mod
    from subsequence.export import refresh_feeds
    calls = []
    monkeypatch.setattr(flags_mod, "build_flags", lambda cik, name, sub, **kw: calls.append(cik) or
                        [{"cik": cik, "id": "flg_1", "date": "2024-01-01"}])
    monkeypatch.setattr(plans_mod, "build_plans", lambda cik, name, sub, load, **kw: [])

    class Src:
        accs = ["0000000099-24-000001"]

        def submissions(self, cik):
            return {"cik": cik, "filings": {"recent": {"accessionNumber": list(self.accs)}}}

    src = Src()
    st = {}
    refresh_feeds(con, src, only_changed=True, stats=st)
    assert calls == [CIK] and st == {"feeds_built": 1, "feeds_unchanged": 0}
    refresh_feeds(con, src, only_changed=True, stats=st)
    assert calls == [CIK] and st["feeds_unchanged"] == 1  # nothing new filed: skipped
    refresh_feeds(con, src)  # a full refresh always rebuilds
    assert len(calls) == 2
    src.accs.append("0000000099-24-000009")  # e.g. a new Form 4
    refresh_feeds(con, src, only_changed=True)
    assert len(calls) == 3
    assert store.feed_records(con, "flag") == [{"cik": CIK, "id": "flg_1", "date": "2024-01-01"}]
