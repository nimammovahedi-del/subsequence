"""Thread drift: does an inquiry thread stay one matter from its first to its
last mention?

For every stored thread, each mention is compared with the thread's first
mention and with the closest mention of the previous filing that carries the
thread. A pair is consistent when it shares the distinguishing subject terms
of :func:`subsequence.inquiries.subject_terms` (weighted by how rare each term
is in the company's legal sections) or when the texts are close, and it is
penalised when the two open with different event dates ("In March 2016 ..."
against "In June 2017 ..."), unless they are nearly the same text with the
same subject terms (a template sentence with another country is not). The thread's drift score is one minus its worst
pair, so 0 is one unchanged paragraph and values near 1 mean at least one
mention shares nothing with its neighbour or with the first mention.

Used by ``scripts/drift_report.py``. Rules only, deterministic.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from rapidfuzz import fuzz

from .inquiries import MENTION_KINDS, _date_in, event_dates, heading_only, opening_date, subject_terms
from .textutil import normalise


def company_idf(con, cik: str) -> dict[str, float]:
    """Inverse document frequency of subject terms over the distinct
    paragraphs of the company's legal-proceedings and contingencies sections."""
    seen, df = set(), {}
    n = 0
    for r in con.execute(
            f"""SELECT p.text, p.norm_hash FROM paragraphs p JOIN filings f ON f.accession = p.accession
                WHERE f.cik = ? AND p.kind IN ({",".join("?" * len(MENTION_KINDS))})""", (cik, *MENTION_KINDS)):
        if r[1] in seen:
            continue
        seen.add(r[1])
        n += 1
        for w in subject_terms(r[0]):
            df[w] = df.get(w, 0) + 1
    return {w: math.log((n + 1) / (c + 0.5)) for w, c in df.items()}


@dataclass
class PairScore:
    consistency: float
    subject: float | None
    text: float
    date_conflict: bool
    shared: list


def _weight(ts, idf, default):
    return sum(idf.get(w, default) for w in ts)


def pair_score(a: str, b: str, idf: dict, cache: dict | None = None) -> PairScore:
    cache = cache if cache is not None else {}

    def feats(t):
        if t not in cache:
            cache[t] = (normalise(t), subject_terms(t), opening_date(t), event_dates(t))
        return cache[t]

    na, ta, oa, da = feats(a)
    nb, tb, ob, db = feats(b)
    default = max(idf.values()) if idf else 1.0
    if na == nb:
        return PairScore(1.0, 1.0 if ta else None, 1.0, False, sorted(ta))
    text = 0.5 * fuzz.ratio(na, nb) / 100 + 0.5 * fuzz.token_set_ratio(na, nb) / 100
    shared = ta & tb
    subj = None
    if ta and tb:
        wa, wb = _weight(ta, idf, default), _weight(tb, idf, default)
        subj = _weight(shared, idf, default) / min(wa, wb) if min(wa, wb) > 0 else 0.0
    conflict = bool(oa and ob and not _date_in(oa, db) and not _date_in(ob, da))
    cons = text if subj is None else max(subj, 0.5 * subj + 0.5 * text)
    if conflict and not (text >= 0.9 and (subj is None or subj >= 0.8)):
        cons = min(cons, 0.3)  # one dated event against another, unless the same paragraph re-dated
    return PairScore(round(cons, 3), None if subj is None else round(subj, 3), round(text, 3), conflict,
                     sorted(shared, key=lambda w: (-idf.get(w, default), w))[:8])


def _first_row(rows: list[dict], anchor: str) -> int:
    acc = rows[0]["accession"]
    for i, r in enumerate(rows):
        if r["accession"] != acc:
            break
        if anchor and anchor[:120] in normalise(r["text"]):
            return i
    return 0


def thread_drift(con, inquiry_id: str, idf: dict, cache: dict | None = None) -> dict:
    t = con.execute("SELECT * FROM inquiries WHERE id=?", (inquiry_id,)).fetchone()
    rows = [dict(r) for r in con.execute(
        """SELECT accession, paragraph_id, filed_date, text FROM inquiry_mentions WHERE inquiry_id=?
           ORDER BY filed_date, accession, paragraph_id""", (inquiry_id,))]
    cache = cache if cache is not None else {}
    fi = _first_row(rows, t["anchor"])
    first = rows[fi]
    groups: list[list[dict]] = []
    for r in rows:
        if groups and groups[-1][0]["accession"] == r["accession"]:
            groups[-1].append(r)
        else:
            groups.append([r])
    worst = (1.0, None)
    conflicts = 0
    pairs = 0
    for gi, g in enumerate(groups):
        for r in g:
            if r is first:
                continue
            refs = [first] + (groups[gi - 1] if gi else [])
            ps = [pair_score(x["text"], r["text"], idf, cache) for x in refs]
            best = max(ps, key=lambda p: p.consistency)
            vs_first = ps[0]
            pairs += 1
            conflicts += int(vs_first.date_conflict)
            score = min(best.consistency, max(vs_first.consistency, 0.5 * best.consistency))
            if score < worst[0]:
                worst = (score, r)
    last = groups[-1]
    fl = min((pair_score(first["text"], r["text"], idf, cache) for r in last),
             key=lambda p: p.consistency) if not (len(groups) == 1 and len(last) == 1) else None
    return {
        "id": inquiry_id, "cik": t["cik"], "title": t["title"], "mentions": len(rows), "filings": len(groups),
        "first_date": t["first_date"], "last_date": t["last_date"],
        "drift": round(1 - worst[0], 3),
        "first_last_consistency": fl.consistency if fl else 1.0,
        "first_last_date_conflict": bool(fl and fl.date_conflict),
        "first_last_shared": fl.shared if fl else [],
        "date_conflicts_with_first": conflicts, "pairs": pairs,
        "heading_only_mentions": sum(1 for r in rows if heading_only(r["text"])),
        "worst_mention": None if worst[1] is None else {"filed_date": worst[1]["filed_date"],
                                                         "text": worst[1]["text"][:150]},
        "first_text": first["text"][:150], "last_text": last[0]["text"][:150],
    }


def drift_report(con, ciks: list[str] | None = None) -> list[dict]:
    ciks = ciks or [r[0] for r in con.execute("SELECT DISTINCT cik FROM inquiries ORDER BY cik")]
    out = []
    for cik in ciks:
        idf = company_idf(con, cik)
        cache: dict = {}
        for (tid,) in con.execute("SELECT id FROM inquiries WHERE cik=? ORDER BY first_date, id", (cik,)).fetchall():
            out.append(thread_drift(con, tid, idf, cache))
    out.sort(key=lambda d: (-d["drift"], d["first_last_consistency"], d["id"]))
    return out


def distribution(rows: list[dict], edges=(0.0, 0.2, 0.4, 0.6, 0.7, 0.8, 0.9)) -> list[tuple[str, int]]:
    out = []
    for i, lo in enumerate(edges):
        hi = edges[i + 1] if i + 1 < len(edges) else 1.0001
        out.append((f"{lo:.1f}-{min(hi, 1.0):.1f}", sum(1 for r in rows if lo <= r["drift"] < hi)))
    return out
