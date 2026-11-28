"""Thread subject identity (subject terms, opening dates, chunk splits, the
same-matter gate), the drift report, verify packets and the
``absence_verified`` label, on synthetic data (no fixtures needed)."""

import gzip
import json

import pytest

from subsequence import store
from subsequence.drift import distribution, drift_report, pair_score
from subsequence.export import export
from subsequence.inquiries import (MIN_SPECIFICITY, Mention, _private_only, agencies, chunks, event_dates, heading_only, keywords, link,
                                   opening_date, resolved_threads, same_matter, specificity, subject_idf, subject_terms,
                                   Thread, went_quiet)
from subsequence.labels import apply_labels
from subsequence.textutil import normalise
from subsequence.verify import MAX_BYTES, fit_packet, keyword_hits, thread_terms, write_verify_packets

from test_labels_packets_bundles import CIK, CFPB_T, DOL_T, EPA_T, F, FTC_T, PARAS, THREADS, WIDGET, WIDGET_A, \
    _labels, _thread, make_db


@pytest.fixture()
def con(tmp_path):
    return make_db(tmp_path / "t.sqlite")


# ------------------------------------------------------- subject identity

def test_subject_terms():
    t = subject_terms("In March 2018, the U.S. Attorney's Office for the Southern District of New York issued a "
                      "subpoena to Pfizer about FCPA compliance in Russia, seeking $120 million.")
    assert {"d:southern new york", "pfizer", "fcpa", "russia", "$120m"} <= t
    assert not t & {"march", "2018", "office", "attorney", "subpoena", "district"}
    assert "d:northern new york" in subject_terms("filed in the N.D.N.Y. in 2021")
    # hyphenated names split into words
    assert {"greenstone"} <= subject_terms("The FTC asked Viatris about Greenstone-branded products.")


def test_event_and_opening_dates():
    assert event_dates("In March 2016 X; in the second quarter of 2017 Y; during 2019 Z; in early 2020 W.") == \
        [(2016, 3), (2017, 4), (2019, 0), (2020, 0)]
    assert opening_date("On December 9, 2020, the FTC filed a complaint.") == (2020, 12)
    assert opening_date("The Company is cooperating with regulators.") is None
    # a caption first, then the date
    assert opening_date("United States ex rel. Doe v. Example Corp. (S.D.N.Y.). In December 2019, the relator "
                        "filed an amended complaint.") == (2019, 12)


def test_heading_only():
    assert heading_only("*California Attorney General Lawsuit and Governmental Inquiries")
    assert heading_only("U.S. Department of Justice Antitrust Division Investigation")
    assert not heading_only("In May 2020, the DOJ issued a civil investigative demand to the Company.")


def test_chunks_split_enumerated_matters():
    para = ("In March 2023, the SEC issued a subpoena to the Company regarding its staking program. "
            "In June 2023, the New York Attorney General issued a subpoena to the Company regarding the listing "
            "of tokens in Nigeria.")
    cs = chunks(para)
    assert len(cs) == 2 and cs[1][0].startswith("In June 2023, the New York Attorney General")


def test_chunks_split_private_then_government():
    para = ("Several putative class actions were filed against the Company by shareholders alleging violations of "
            "the securities laws. In May 2022, the SEC issued a subpoena requesting documents about the Company's "
            "revenue recognition for its Widget Cloud product.")
    cs = chunks(para)
    assert len(cs) == 2 and cs[1][0].startswith("In May 2022, the SEC")
    assert not _private_only(cs[1][0])
    assert _private_only("Plaintiffs in the multidistrict litigation served a subpoena on the Company.")


def test_chunks_back_reference_does_not_split():
    para = ("In March 2023, the SEC issued a subpoena to the Company regarding its staking program. "
            "In June 2024, the SEC notified the Company that it was closing the investigation.")
    assert len(chunks(para)) == 1


def _mentions(fi, texts, heading=""):
    acc, form, filed = F[fi]
    out = []
    for i, text in enumerate(texts):
        for chunk, has_inq in chunks(text):
            ag = set(agencies(chunk))
            spec = specificity(chunk)
            out.append(Mention(fi, acc, form, filed, "u", "contingencies", f"{acc}-{i}", chunk, text, heading,
                               normalise(chunk), ag, keywords(chunk), spec,
                               has_inq and spec >= MIN_SPECIFICITY and not _private_only(chunk)))
    return out


RUSSIA = ("In March 2018, the DOJ and the SEC issued subpoenas to the Company about potential violations "
          "of the FCPA relating to its operations in Russia.")
MEXICO = ("In May 2019, the DOJ and the SEC issued subpoenas to the Company about potential violations "
          "of the FCPA relating to its operations in Mexico.")
OTHER = "In July 2017, the EPA issued a subpoena to the Company about emissions at its Kansas plant."


def test_link_keeps_one_matter_per_thread():
    per_filing = [_mentions(0, [RUSSIA, OTHER]), _mentions(1, [RUSSIA, OTHER]), _mentions(2, [MEXICO, OTHER])]
    threads = link(per_filing)
    by_first = {t.mentions[0].text: t for t in threads}
    assert [m.filing_idx for m in by_first[RUSSIA].mentions] == [0, 1]  # Russia does not walk into Mexico
    assert [m.filing_idx for m in by_first[MEXICO].mentions] == [2]
    assert [m.filing_idx for m in by_first[OTHER].mentions] == [0, 1, 2]


def test_undated_summary_does_not_extend_a_dated_matter():
    a = ("In January 2024, the EPA issued a subpoena to the Company about a release of propylenimine at its "
         "Cottage Grove plant in Minnesota.")
    tail = "The Company continues to engage with the EPA on potential civil claims about the discharges in Minnesota."
    first, m = _mentions(0, [a])[0], _mentions(1, [tail])[0]
    idf, rare = subject_idf([[first], [m]])
    assert not same_matter(m, Thread([first], []), idf, rare)
    dated = _mentions(1, [tail.replace("The Company", "Since January 2024, the Company")])[0]
    assert same_matter(dated, Thread([first], []), idf, rare)


def test_one_heading_two_matters():
    a = "In March 2019, the SEC issued a subpoena to the Company about widget pricing in Ohio."
    b = "In June 2021, the SEC issued a subpoena to the Company about gadget export controls to Brazil."
    threads = link([_mentions(0, [a, b], heading="Securities and Exchange Commission Subpoenas")])
    assert len(threads) == 2


# ------------------------------------------------------------------ drift

def test_pair_score_and_drift_report(con):
    assert pair_score(RUSSIA, RUSSIA, {}).consistency == 1.0
    ps = pair_score(RUSSIA, MEXICO, {})
    assert ps.date_conflict and ps.consistency <= 0.3
    drifting = _thread(8, [(0, 4, "first_mention"), (3, 2, "modified")], "outcome_stated", "EPA: Kansas", "EPA")
    store.replace_inquiries(con, CIK, [dict(t) for t in THREADS] + [drifting])
    rows = drift_report(con)
    assert len(rows) == len(THREADS) + 1
    by_id = {r["id"]: r for r in rows}
    assert rows[0]["id"] == drifting["id"] and by_id[drifting["id"]]["drift"] > 0.6
    assert by_id[FTC_T["id"]]["drift"] == 0.0  # one mention
    assert sum(n for _r, n in distribution(rows)) == len(rows)


# --------------------------------------------------------- verify packets

def test_verify_packets(con, tmp_path):
    out = tmp_path / "verify"
    out.mkdir()
    (out / "inq_ffffffffffffffff.json").write_text("{}")  # stale: removed
    (out / "notes.txt").write_text("kept")
    st = write_verify_packets(con, out)
    quiet = {t["id"] for t in resolved_threads(con, CIK) if went_quiet(t)}
    assert {p.stem for p in out.glob("inq_*.json")} == quiet and st["threads"] == len(quiet)
    assert (out / "notes.txt").exists()
    first = (out / f"{FTC_T['id']}.json").read_bytes()
    write_verify_packets(con, out)
    assert (out / f"{FTC_T['id']}.json").read_bytes() == first  # deterministic

    p = json.loads(first)
    th = p["thread"]
    assert th["id"] == FTC_T["id"] and th["agency_or_court"] == "FTC"
    assert th["first_mention"]["accession"] == F[0][0] and th["first_mention"]["paragraph_text"] == PARAS[0][1]
    assert th["first_mention"]["url"].startswith("https://www.sec.gov/Archives/")
    later = p["later_annual_report"]
    assert (later["accession"], later["form"], later["filed_date"]) == (F[2][0], "10-K", F[2][2])
    secs = {s["kind"]: s for s in later["sections"]}
    assert [x["text"] for x in secs["contingencies"]["paragraphs"]] == PARAS[2]  # complete section
    assert [x["text"] for x in secs["legal_proceedings"]["paragraphs"]] == ["See Note 9."]
    assert secs["contingencies"]["section_heading"] == "Note 9. Contingencies"
    assert "gadget" in p["terms_not_found"] and not p["truncated"]

    w = json.loads((out / f"{WIDGET_A['id']}.json").read_text())
    hit = next(h for h in w["keyword_hits"] if h["term"] == "ohio")
    assert hit["found"] and "widgets sold in Ohio" in hit["hits"][0]["sentence"]


def test_keyword_hits_and_terms():
    secs = [{"kind": "contingencies", "paragraphs": [
        {"ord": 0, "text": "Unrelated. The Ohio widget inquiry was closed in 2025. Other text."},
        {"ord": 1, "text": "The Southern District of New York dismissed the case."}]}]
    terms = thread_terms(WIDGET, "In 2024, the SDNY matter ...")
    assert terms[0] == "ohio" and "d:southern new york" in terms
    hits = {h["term"]: h for h in keyword_hits(terms, secs)}
    assert hits["ohio"]["hits"] == [{"kind": "contingencies", "ord": 0,
                                     "sentence": "The Ohio widget inquiry was closed in 2025."}]
    assert hits["d:southern new york"]["found"]


def test_verify_packet_size_cap(con):
    from subsequence.verify import thread_packet
    from subsequence.inquiries import mention_filings
    t = next(t for t in resolved_threads(con, CIK) if t["id"] == CFPB_T["id"])
    pk = thread_packet(con, t, mention_filings(con, CIK), {"name": "X", "ticker": "X"})
    assert len(fit_packet(pk)) < MAX_BYTES
    big = json.loads(json.dumps(pk))
    sec = big["later_annual_report"]["sections"][0]
    sec["paragraphs"] = [{"ord": i, "heading": False, "subheading": "", "text": "Long text. " * 3000}
                         for i in range(40)]
    data = fit_packet(big, 200_000)
    assert len(data) <= 200_000
    d = json.loads(data)
    assert d["truncated"] and "[TRUNCATED" in data.decode()
    data = fit_packet(big, 60_000)
    d = json.loads(data)
    assert len(data) <= 60_000
    s = next(x for x in d["later_annual_report"]["sections"] if x["paragraphs_omitted"])
    assert s["paragraphs"][-1]["text"].startswith(f"[TRUNCATED: {s['paragraphs_omitted']} trailing paragraphs")


# ------------------------------------------------------ absence_verified

def test_absence_verified_label_and_export(con, tmp_path, monkeypatch):
    apply_labels(con, _labels(tmp_path, {"id": EPA_T["id"], "absence_note": "absent", "absence_verified": True},
                              {"id": DOL_T["id"], "absence_note": "absent"}))
    ts = {t["id"]: t for t in resolved_threads(con, CIK)}
    assert ts[EPA_T["id"]]["absence_verified"] is True and ts[DOL_T["id"]]["absence_verified"] is False
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1764288000")
    export(con, tmp_path / "dist")
    recs = {r["id"]: r for r in (json.loads(x) for x in
                                 gzip.open(tmp_path / "dist" / "exports" / "v1" / "inquiries.ndjson.gz"))}
    assert recs[EPA_T["id"]]["absence_verified"] is True
    assert recs[DOL_T["id"]]["absence_verified"] is False and recs[FTC_T["id"]]["absence_verified"] is False
    # verify packet shows the current label
    write_verify_packets(con, tmp_path / "v")
    assert json.loads((tmp_path / "v" / f"{EPA_T['id']}.json").read_text())["thread"]["absence_verified"] is True


@pytest.mark.parametrize("bad", [{"absence_verified": "yes"}, {"absence_verified": True}])
def test_absence_verified_validation(con, tmp_path, bad):
    with pytest.raises(ValueError):
        apply_labels(con, _labels(tmp_path, {"id": FTC_T["id"], **bad}))


def test_migration_adds_absence_verified(tmp_path):
    import sqlite3
    p = tmp_path / "old.sqlite"
    raw = sqlite3.connect(p)
    raw.executescript(store.SCHEMA)
    raw.commit()
    raw.close()
    con = store.connect(p)
    assert "absence_verified" in [r[1] for r in con.execute("PRAGMA table_info(inquiries)")]
