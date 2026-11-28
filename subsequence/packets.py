"""Review packets: everything a batch reviewer needs to label a company's
inquiry threads without opening any other source.

``python -m subsequence review-packets --out DIR`` writes ``DIR/<cik>.json``
for every company with at least one thread still at ``review: "rules"``.
Each packet holds:

- ``threads``: a compact list of all the company's threads (to spot
  duplicates to merge with ``same_matter_as``);
- ``inquiries``: every thread still at review "rules", with the rule output,
  the full paragraph text of the first mention, the last mention and every
  mention whose text changed (with section and sub-heading), and for threads
  that are ``not_in_latest`` the next comparable filing with its five
  paragraphs most similar to the last mention.

Packets are deterministic (no timestamps) and kept under ``MAX_BYTES``:
paragraph text is cut at ``TEXT_CAPS[0]`` characters with an explicit marker,
and the cap is lowered step by step, then middle "modified" mentions are left
out (and counted), until the file fits.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from rapidfuzz import fuzz

from . import store
from .inquiries import (MENTION_KINDS, _section_paragraphs_with_heading, keywords, mention_filings,
                        next_comparable_filing)
from .labels import ABSENCE_NOTES, MATTER_TYPES
from .textutil import normalise

PACKET_VERSION = "1"
MAX_BYTES = 400_000
TEXT_CAPS = (6000, 3000, 1500, 800)
CANDIDATES = 5
MIN_CANDIDATE_CHARS = 60

INSTRUCTIONS = {
    "task": ("For each entry in `inquiries`, decide whether it is one specific government inquiry, give it a "
             "neutral title, and, if its status is not_in_latest, read `next_comparable_filing.candidates` "
             "to say why the matter is not found there. Write one JSON line per thread to labels/*.jsonl."),
    "fields": {
        "id": "required: the inquiry id",
        "drop": "true if this is not a specific government inquiry (generic or routine text); excluded from "
                "exports and went-quiet",
        "title": "short neutral title: agency plus subject, no verdicts (never 'closed', 'dropped', 'cleared')",
        "matter_type": sorted(MATTER_TYPES),
        "agency": "agencies or court, '; '-separated, e.g. 'DOJ; SEC'",
        "same_matter_as": "id of another thread of this company (see `threads`) that is the same matter; "
                          "the two are published as one thread",
        "absence_note": list(ABSENCE_NOTES),
        "absence_evidence": "short quote (at most 500 characters) from the candidate paragraph that supports "
                            "absence_note",
        "absence_verified": "leave out here: set true only after reading the complete legal sections of the "
                            "later annual report in a verify packet (python -m subsequence verify-packets)",
        "review": "'model' (default) or 'human'",
        "note": "optional free-text reasoning, not published",
    },
    "absence_note_meaning": {
        "absent": "no candidate paragraph describes this matter",
        "reworded_still_present": "a candidate describes the same matter in new words",
        "merged_into_other_paragraph": "the matter is now one sentence or clause inside a broader paragraph",
        "outcome_stated_elsewhere": "a candidate states the outcome (settled, closed by the agency, resolved)",
    },
    "status_is_not_labelled": "status always comes from the filings; absence_note is the only way to qualify it",
}


def cap_text(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    cut = text[:cap]
    sp = cut.rfind(" ")
    if sp > cap * 0.8:
        cut = cut[:sp]
    return f"{cut} [TRUNCATED: {len(cut)} of {len(text)} characters shown]"


def similarity(a: str, b: str) -> float:
    """0..1: 0.5 token-set ratio + 0.25 character ratio + 0.25 keyword
    containment (share of the smaller keyword set found in the other)."""
    na, nb = normalise(a), normalise(b)
    if not na or not nb:
        return 0.0
    ka, kb = keywords(a), keywords(b)
    kw = len(ka & kb) / min(len(ka), len(kb)) if ka and kb else 0.0
    s = 0.5 * fuzz.token_set_ratio(na, nb) / 100 + 0.25 * fuzz.ratio(na, nb) / 100 + 0.25 * kw
    return round(s, 3)


class _Paragraphs:
    """Paragraph text, section heading and sub-heading by paragraph id."""

    def __init__(self, con):
        self.con = con
        self._cache: dict[tuple, dict] = {}

    def section(self, accession: str, kind: str) -> dict:
        key = (accession, kind)
        if key not in self._cache:
            sec = self.con.execute("SELECT heading FROM sections WHERE accession=? AND kind=?",
                                   (accession, kind)).fetchone()
            rows = store.section_paragraphs(self.con, accession, kind)
            subs = {r["id"]: h for r, h in _section_paragraphs_with_heading(rows)}
            self._cache[key] = {"heading": sec["heading"] if sec else "", "rows": rows, "sub": subs,
                                "by_id": {r["id"]: r for r in rows}}
        return self._cache[key]


def _filing_ref(f) -> dict:
    return {"accession": f["accession"], "form": f["form"], "filed_date": f["filed_date"], "url": f["url"]}


def _mentions(con, inquiry_id: str) -> list[dict]:
    return [dict(m) for m in con.execute(
        """SELECT m.*, f.form, f.url FROM inquiry_mentions m JOIN filings f ON f.accession = m.accession
           WHERE m.inquiry_id=? ORDER BY m.filed_date, m.accession, m.paragraph_id""", (inquiry_id,))]


def _thread_entry(con, paras: _Paragraphs, t, filings: list[dict], filing_by_acc: dict) -> dict:
    ms = _mentions(con, t["id"])
    accs = []
    for m in ms:
        if m["accession"] not in accs:
            accs.append(m["accession"])
    roles: dict[str, list[str]] = {}
    if accs:
        roles.setdefault(accs[0], []).append("first")
        for m in ms:
            if m["change_type"] == "modified":
                roles.setdefault(m["accession"], []).append("modified")
        roles.setdefault(accs[-1], []).append("last")
    mentions = []
    seen = set()
    for m in ms:
        if m["accession"] not in roles or (m["accession"], m["paragraph_id"]) in seen:
            continue
        seen.add((m["accession"], m["paragraph_id"]))
        sec = paras.section(m["accession"], m["kind"])
        row = sec["by_id"].get(m["paragraph_id"])
        full = row["text"] if row else m["text"]
        mentions.append({
            "roles": sorted(set(roles[m["accession"]]), key=["first", "modified", "last"].index),
            "accession": m["accession"], "form": m["form"], "filed_date": m["filed_date"], "url": m["url"],
            "kind": m["kind"], "section_heading": sec["heading"], "subheading": sec["sub"].get(m["paragraph_id"], ""),
            "paragraph_id": m["paragraph_id"], "change_type": m["change_type"],
            "matter_text": None if normalise(m["text"]) == normalise(full) else m["text"],
            "paragraph_text": full,
        })
    entry = {
        "id": t["id"], "title": t["title"], "matter_type": t["matter_type"],
        "agency_or_court": t["agency_or_court"], "status": t["status"], "confidence": t["confidence"],
        "outcome_text": t["outcome_text"],
        "first_mentioned": _filing_ref(filing_by_acc[t["first_accession"]]),
        "last_mentioned": _filing_ref(filing_by_acc[t["last_accession"]]),
        "filings_with_mention": len(accs), "mentions": mentions, "modified_mentions_omitted": 0,
        "next_comparable_filing": None,
    }
    if t["status"] == "not_in_latest":
        nxt = next_comparable_filing(filings, [m["form"] for m in ms], t["last_accession"])
        if nxt:
            last_texts = []
            for m in ms:
                if m["accession"] == t["last_accession"]:
                    sec = paras.section(m["accession"], m["kind"])
                    row = sec["by_id"].get(m["paragraph_id"])
                    last_texts.extend({m["text"], row["text"] if row else m["text"]})
            cands, seen_hash = [], set()
            for kind in MENTION_KINDS:
                sec = paras.section(nxt["accession"], kind)
                for r in sec["rows"]:
                    if r["id"] not in sec["sub"] or len(r["text"]) < MIN_CANDIDATE_CHARS \
                            or r["norm_hash"] in seen_hash:
                        continue
                    seen_hash.add(r["norm_hash"])
                    score = max(similarity(lt, r["text"]) for lt in last_texts) if last_texts else 0.0
                    cands.append({"similarity": score, "kind": kind, "section_heading": sec["heading"],
                                  "subheading": sec["sub"].get(r["id"], ""), "paragraph_id": r["id"],
                                  "text": r["text"]})
            cands.sort(key=lambda c: (-c["similarity"], c["paragraph_id"]))
            entry["next_comparable_filing"] = {**_filing_ref(nxt), "candidates": cands[:CANDIDATES],
                                               "paragraphs_compared": len(cands)}
    return entry


def _apply_caps(packet: dict, cap: int, max_modified: int | None) -> dict:
    out = json.loads(json.dumps(packet))
    for e in out["inquiries"]:
        ms = e["mentions"]
        if max_modified is not None:
            mod = [i for i, m in enumerate(ms) if m["roles"] == ["modified"]]
            if len(mod) > max_modified:
                # keep evenly spaced modified mentions
                step = len(mod) / max_modified if max_modified else 0
                keep = {mod[int(k * step)] for k in range(max_modified)}
                e["mentions"] = [m for i, m in enumerate(ms) if i not in mod or i in keep]
                e["modified_mentions_omitted"] = len(mod) - len(keep)
        for m in e["mentions"]:
            m["paragraph_text"] = cap_text(m["paragraph_text"], cap)
            if m["matter_text"]:
                m["matter_text"] = cap_text(m["matter_text"], cap)
        if e["next_comparable_filing"]:
            for c in e["next_comparable_filing"]["candidates"]:
                c["text"] = cap_text(c["text"], cap)
    out["text_cap_chars"] = cap
    return out


def _encode(packet: dict) -> bytes:
    return (json.dumps(packet, sort_keys=True, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def company_packet(con, cik: str) -> dict | None:
    rows = con.execute("SELECT * FROM inquiries WHERE cik=? ORDER BY first_date, id", (cik,)).fetchall()
    todo = [r for r in rows if r["review"] == "rules"]
    if not todo:
        return None
    c = con.execute("SELECT * FROM companies WHERE cik=?", (cik,)).fetchone()
    filings = mention_filings(con, cik)
    filing_by_acc = {f["accession"]: f for f in store.company_filings(con, cik)}
    paras = _Paragraphs(con)
    latest = filings[-1] if filings else None
    return {
        "packet_version": PACKET_VERSION,
        "cik": cik, "company_name": c["name"], "ticker": c["ticker"],
        "latest_filing": _filing_ref(latest) if latest else None,
        "instructions": INSTRUCTIONS,
        "threads": [{"id": r["id"], "title": r["title"], "agency_or_court": r["agency_or_court"],
                     "first_date": r["first_date"], "last_date": r["last_date"], "status": r["status"],
                     "review": r["review"], "same_matter_as": r["same_matter_as"],
                     "dropped": bool(r["dropped"])} for r in rows],
        "inquiries": [_thread_entry(con, paras, r, filings, filing_by_acc) for r in todo],
    }


def fit(packet: dict, max_bytes: int = MAX_BYTES) -> tuple[bytes, dict]:
    """Encode a packet under ``max_bytes`` if it can be done."""
    attempts = [(cap, None) for cap in TEXT_CAPS] + [(TEXT_CAPS[-1], k) for k in (8, 4, 2, 0)]
    for cap, k in attempts:
        p = _apply_caps(packet, cap, k)
        data = _encode(p)
        if len(data) <= max_bytes:
            return data, p
    return data, p  # still too large: written anyway, reported by the caller


_CIK_FILE = re.compile(r"^\d{10}\.json$")


def write_packets(con, out_dir: str | Path, max_bytes: int = MAX_BYTES) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for p in out.iterdir():
        if _CIK_FILE.match(p.name):
            p.unlink()  # stale packets of companies that are fully labelled now
    stats = {"companies": 0, "inquiries": 0, "bytes": 0, "largest": 0, "over_limit": []}
    for (cik,) in con.execute("SELECT cik FROM companies ORDER BY cik").fetchall():
        pk = company_packet(con, cik)
        if pk is None:
            continue
        data, final = fit(pk, max_bytes)
        (out / f"{cik}.json").write_bytes(data)
        stats["companies"] += 1
        stats["inquiries"] += len(final["inquiries"])
        stats["bytes"] += len(data)
        stats["largest"] = max(stats["largest"], len(data))
        if len(data) > max_bytes:
            stats["over_limit"].append(cik)
    return stats
