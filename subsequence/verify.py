"""Verification packets for the went-quiet feed.

A thread is listed as "went quiet" when an annual report filed after its last
mention leaves the matter out (see :func:`subsequence.inquiries.went_quiet`).
Review packets show a reviewer only the five paragraphs of the next filing
most similar to the last mention, which is weak evidence that a matter is
gone. A verification packet gives the whole evidence instead:

- the thread (id, title, agency, matter type, current absence note) with its
  first and last mention (form, date, sec.gov URL, the matter text and the
  full paragraph);
- the first 10-K filed after the last mention (accession, date, URL) and the
  COMPLETE text of its legal-proceedings and contingencies sections, as
  ordered paragraphs with their headings;
- a keyword hit list: each distinguishing term of the thread (the subject
  terms of its first and last mention, see
  :func:`subsequence.inquiries.subject_terms`) with every sentence of those
  sections that contains it, or an empty list when it does not appear.

``python -m subsequence verify-packets --out DIR`` writes ``DIR/<id>.json``
for every thread that currently qualifies as went quiet, and removes stale
packets of threads that no longer do. Packets are deterministic and kept
under about ``MAX_BYTES``: if a packet is larger, paragraph text is cut with
explicit ``[TRUNCATED: ...]`` markers, longest paragraphs first, and as a
last resort trailing paragraphs are replaced by one marker entry that says
how many were left out. Hit sentences are found on the full text before any
cut. A reviewer records the result with ``absence_note``,
``absence_evidence`` and ``absence_verified: true`` (labels/README.md).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import store
from .inquiries import _MONTH_NAMES, MENTION_KINDS, _base_form, _is_heading_paragraph, keywords, mention_filings, \
    resolved_threads, subject_terms, went_quiet
from .packets import cap_text
from .textutil import sentences

VERIFY_VERSION = "1"
MAX_BYTES = 600_000
PARAGRAPH_CAPS = (None, 20_000, 8_000, 3_000, 1_200)
MAX_HIT_SENTENCES = 8
HIT_SENTENCE_CHARS = 700
MIN_SUBJECT_TERMS = 4
MAX_TERMS = 40
# content words every legal note uses: no help in finding one matter
_CONTENT_STOP = set("""
about against alleged alleging allegations among another before believes between certain company company's
continue continues continuing cooperate cooperating cooperation could during filed following former further
including information issued matter matters opened other possible potential received regarding related relating
requested requesting response responded seeking should their there these those under which while whether would
""".split())

INSTRUCTIONS = {
    "task": ("First read the thread's last mention: if it already states an outcome (settled, paid, closed, dismissed, "
             "decided), the matter did not go quiet, so use `outcome_stated_elsewhere` and quote that sentence. "
             "Otherwise read `later_annual_report.sections` in full: every paragraph of the legal-proceedings and "
             "contingencies sections of the first 10-K filed after the thread's last mention. Decide whether "
             "the matter of `thread` (see its first and last mention) is described anywhere in them, in any "
             "words. `keyword_hits` lists where the thread's distinguishing terms occur, to help, but a hit is "
             "not proof and a miss is not proof either. Record the result as one JSON line in labels/*.jsonl."),
    "fields": {
        "id": "required: the thread id",
        "absence_note": {
            "absent": "no paragraph of these sections describes the matter",
            "reworded_still_present": "a paragraph describes the same matter in other words",
            "merged_into_other_paragraph": "the matter is now a clause or sentence inside a broader paragraph",
            "outcome_stated_elsewhere": "the last mention or a later paragraph states the outcome (settled, "
                                        "closed, resolved, dismissed)",
        },
        "absence_evidence": "short quote (at most 500 characters) from these sections, or from the last "
                            "mention for an outcome stated there, supporting the note; "
                            "for 'absent', leave it out or quote the closest paragraph's first words",
        "absence_verified": "true: you read the complete sections in this packet (only then)",
        "review": "'model' (default) or 'human'",
        "note": "optional free-text reasoning, not published",
    },
    "truncation": "if `truncated` is true, some paragraph text was cut; the cut text is marked in place and "
                  "`paragraphs_omitted` counts paragraphs left out at the end of a section. Do not set "
                  "absence_verified to true for a truncated packet unless the cut text cannot matter.",
}


def _filing_ref(f) -> dict:
    return {"accession": f["accession"], "form": f["form"], "filed_date": f["filed_date"], "url": f["url"]}


def later_annual_report(filings: list[dict], last_accession: str) -> dict | None:
    """The first 10-K after ``last_accession`` in the company's filing sequence."""
    accs = [f["accession"] for f in filings]
    if last_accession not in accs:
        return None
    for f in filings[accs.index(last_accession) + 1:]:
        if _base_form(f.get("form", "")) == "10-K":
            return f
    return None


def section_record(con, accession: str, kind: str) -> dict | None:
    sec = con.execute("SELECT heading, method, xref FROM sections WHERE accession=? AND kind=?",
                      (accession, kind)).fetchone()
    if sec is None:
        return None
    paras = []
    sub = ""
    for r in store.section_paragraphs(con, accession, kind):
        t = r["text"]
        if _is_heading_paragraph(t):
            paras.append({"ord": r["ord"], "heading": True, "text": t})
            sub = t.lstrip("*").strip()
            continue
        paras.append({"ord": r["ord"], "heading": False, "subheading": sub, "text": t})
    return {"kind": kind, "section_heading": sec["heading"], "method": sec["method"], "xref": sec["xref"],
            "paragraph_count": len(paras), "characters": sum(len(p["text"]) for p in paras),
            "paragraphs": paras, "paragraphs_omitted": 0}


_DIRECTIONS = {"northern": "N", "southern": "S", "eastern": "E", "western": "W", "central": "C", "middle": "M"}


def _term_pattern(term: str) -> re.Pattern:
    """Regex that finds a subject term in running text."""
    if term.startswith("d:"):
        d, _, place = term[2:].partition(" ")
        if d not in _DIRECTIONS:
            d, place = "", term[2:]
        words = r"\s+".join(map(re.escape, place.split()))
        if d:
            return re.compile(rf"\b{d}\s+district\s+of\s+{words}\b|\b{_DIRECTIONS[d]}\.?\s?D\.?\s?{re.escape(place[:1])}",
                              re.I)
        return re.compile(rf"\bdistrict\s+of\s+{words}\b", re.I)
    if term.startswith("$"):
        num = term[1:].rstrip("mb")
        return re.compile(r"\$\s?" + r",?".join(map(re.escape, num)) + r"\b")
    if term.startswith("#"):
        return re.compile(re.escape(term[1:]), re.I)
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", re.I)


def keyword_hits(terms: list[str], sections: list[dict]) -> list[dict]:
    out = []
    for term in terms:
        pat = _term_pattern(term)
        hits, n = [], 0
        for sec in sections:
            for p in sec["paragraphs"]:
                if not pat.search(p["text"]):
                    continue
                for s in sentences(p["text"]) or [p["text"]]:
                    if pat.search(s):
                        n += 1
                        if len(hits) < MAX_HIT_SENTENCES:
                            hits.append({"kind": sec["kind"], "ord": p["ord"],
                                         "sentence": cap_text(s, HIT_SENTENCE_CHARS)})
        out.append({"term": term, "found": n > 0, "sentences_with_term": n, "hits": hits})
    return out


def thread_terms(first_text: str, last_text: str) -> list[str]:
    """The thread's distinguishing terms: subject terms of its first and last
    mention, first-mention terms first. A thread with fewer than
    ``MIN_SUBJECT_TERMS`` of them (a matter described without names: "an
    inquiry into gadget subscription renewals") also gets its longer content
    words, after the subject terms."""
    a, b = subject_terms(first_text), subject_terms(last_text)
    out = sorted(a) + sorted(b - a)
    if len(out) < MIN_SUBJECT_TERMS:
        words = (keywords(first_text) | keywords(last_text)) - set(out)
        words = {w for w in words if len(w) >= 5 and w not in _MONTH_NAMES and not w.endswith("'s")
                 and w not in _CONTENT_STOP}
        out += sorted(words)[:MAX_TERMS - len(out)]
    return out[:MAX_TERMS]


def _paragraph_text(con, accession: str, paragraph_id: str, fallback: str) -> str:
    r = con.execute("SELECT text FROM paragraphs WHERE id=?", (paragraph_id,)).fetchone()
    return r["text"] if r else fallback


def _mention_record(con, m: dict) -> dict:
    full = _paragraph_text(con, m["accession"], m["paragraph_id"], m["text"])
    return {"accession": m["accession"], "form": m["form"], "filed_date": m["filed_date"], "url": m["url"],
            "kind": m["kind"], "paragraph_id": m["paragraph_id"], "matter_text": m["text"], "paragraph_text": full}


def thread_packet(con, t: dict, filings: list[dict], company: dict) -> dict | None:
    ms = t["mentions"]
    if not ms:
        return None
    first_m = next((m for m in ms if m["accession"] == t["first_accession"]), ms[0])
    last_ms = [m for m in ms if m["accession"] == t["last_accession"]] or [ms[-1]]
    later = later_annual_report(filings, t["last_accession"])
    sections = []
    if later:
        for kind in MENTION_KINDS[::-1]:  # legal proceedings first, then the contingencies note
            sec = section_record(con, later["accession"], kind)
            if sec:
                sections.append(sec)
    terms = thread_terms(first_m["text"], " ".join(m["text"] for m in last_ms))
    hits = keyword_hits(terms, sections)
    return {
        "verify_version": VERIFY_VERSION,
        "cik": t["cik"], "company_name": company["name"], "ticker": company["ticker"],
        "instructions": INSTRUCTIONS,
        "thread": {
            "id": t["id"], "title": t["title"], "matter_type": t["matter_type"],
            "agency_or_court": t["agency_or_court"], "status": t["status"], "review": t["review"],
            "absence_note": t.get("absence_note"), "absence_evidence": t.get("absence_evidence"),
            "absence_verified": t.get("absence_verified", False), "merged_from": t.get("merged_from", []),
            "mentions": len(ms), "filings_with_mention": len({m["accession"] for m in ms}),
            "first_mention": _mention_record(con, first_m),
            "last_mention": [_mention_record(con, m) for m in last_ms],
        },
        "later_annual_report": None if later is None else {**_filing_ref(later), "sections": sections},
        "keyword_hits": hits,
        "terms_not_found": [h["term"] for h in hits if not h["found"]],
        "truncated": False,
    }


def _encode(packet: dict) -> bytes:
    return (json.dumps(packet, sort_keys=True, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def fit_packet(packet: dict, max_bytes: int = MAX_BYTES) -> bytes:
    """Encode under ``max_bytes`` by cutting paragraph text (marked in place),
    then by leaving out trailing paragraphs (counted per section)."""
    data = _encode(packet)
    if len(data) <= max_bytes or not packet.get("later_annual_report"):
        return data
    for cap in PARAGRAPH_CAPS[1:]:
        p = json.loads(json.dumps(packet))
        for sec in p["later_annual_report"]["sections"]:
            for para in sec["paragraphs"]:
                para["text"] = cap_text(para["text"], cap)
        for m in [p["thread"]["first_mention"], *p["thread"]["last_mention"]]:
            m["paragraph_text"] = cap_text(m["paragraph_text"], cap)
        p["truncated"] = True
        p["paragraph_text_cap"] = cap
        data = _encode(p)
        if len(data) <= max_bytes:
            return data
    # still too large: drop paragraphs from the end of the longest section
    while len(data) > max_bytes:
        secs = p["later_annual_report"]["sections"]
        sec = max(secs, key=lambda s: sum(len(x["text"]) for x in s["paragraphs"] if "omitted" not in x))
        body = [x for x in sec["paragraphs"] if "omitted" not in x]
        if not body:
            break
        drop = max(1, len(body) // 10)
        sec["paragraphs_omitted"] += drop
        sec["paragraphs"] = body[:-drop] + [{"omitted": sec["paragraphs_omitted"],
                                              "text": f"[TRUNCATED: {sec['paragraphs_omitted']} trailing paragraphs "
                                                      f"of this section left out to fit the packet]"}]
        data = _encode(p)
    return data


_ID_FILE = re.compile(r"^inq_[0-9a-f]{16}\.json$")


def write_verify_packets(con, out_dir: str | Path, max_bytes: int = MAX_BYTES) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for p in out.iterdir():
        if _ID_FILE.match(p.name):
            p.unlink()  # threads that no longer qualify
    stats = {"threads": 0, "bytes": 0, "largest": 0, "truncated": [], "over_limit": [], "no_annual_report": []}
    for c in con.execute("SELECT * FROM companies ORDER BY cik").fetchall():
        threads = [t for t in resolved_threads(con, c["cik"]) if went_quiet(t)]
        if not threads:
            continue
        filings = mention_filings(con, c["cik"])
        for t in threads:
            pk = thread_packet(con, t, filings, dict(c))
            if pk is None:
                continue
            if pk["later_annual_report"] is None:
                stats["no_annual_report"].append(t["id"])
            data = fit_packet(pk, max_bytes)
            (out / f"{t['id']}.json").write_bytes(data)
            stats["threads"] += 1
            stats["bytes"] += len(data)
            stats["largest"] = max(stats["largest"], len(data))
            if b'"truncated": true' in data:
                stats["truncated"].append(t["id"])
            if len(data) > max_bytes:
                stats["over_limit"].append(t["id"])
    return stats
