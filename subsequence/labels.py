"""Batch model labels: merge ``labels/*.jsonl`` over the rule output, and dump
a review queue of the highest-materiality unreviewed items.

See labels/README.md for the format.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

CHANGE_FIELDS = {"tags", "materiality"}
INQUIRY_FIELDS = {"title", "matter_type", "agency", "same_matter_as", "drop", "absence_note", "absence_evidence",
                  "absence_verified"}
META_FIELDS = {"id", "review", "note"}  # note: reviewer's reasoning, kept in labels/ only
MATTER_TYPES = {"investigation", "subpoena", "litigation", "other"}
ABSENCE_NOTES = ("absent", "reworded_still_present", "merged_into_other_paragraph", "outcome_stated_elsewhere")
REVIEWS = {"model", "human"}
MAX_EVIDENCE = 500


def default_labels_dir() -> Path:
    env = os.environ.get("SUBSEQUENCE_LABELS")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "labels"


def read_labels(labels_dir: Path | None = None) -> dict[str, dict]:
    """id -> merged label record. Files are read in name order and lines in
    file order; later records override earlier ones field by field."""
    d = Path(labels_dir) if labels_dir else default_labels_dir()
    out: dict[str, dict] = {}
    if not d.exists():
        return out
    for p in sorted(d.glob("*.jsonl")):
        with open(p, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                line = line.strip()
                if not line or line.startswith("//"):
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError as e:
                    raise ValueError(f"{p}:{n}: bad JSON: {e}") from e
                rid = rec.get("id")
                if not isinstance(rid, str) or not rid.startswith(("chg_", "inq_")):
                    raise ValueError(f"{p}:{n}: id must be a chg_ or inq_ id")
                out.setdefault(rid, {}).update(rec)
    return out


def _validate(rid: str, rec: dict) -> dict:
    clean = {}
    allowed = META_FIELDS | (CHANGE_FIELDS if rid.startswith("chg_") else INQUIRY_FIELDS)
    if "status" in rec:
        raise ValueError(f"{rid}: status cannot be labelled; use absence_note (see labels/README.md)")
    unknown = sorted(set(rec) - allowed)
    if unknown:
        raise ValueError(f"{rid}: unknown label fields {unknown}")
    if rec.get("review", "model") not in REVIEWS:
        raise ValueError(f"{rid}: review must be one of {sorted(REVIEWS)}")
    if rid.startswith("chg_"):
        if "tags" in rec:
            if not isinstance(rec["tags"], list) or not all(isinstance(t, str) for t in rec["tags"]):
                raise ValueError(f"{rid}: tags must be a list of strings")
            clean["tags"] = sorted(set(rec["tags"]))
        if "materiality" in rec:
            m = float(rec["materiality"])
            if not 0 <= m <= 1:
                raise ValueError(f"{rid}: materiality must be within 0..1")
            clean["materiality"] = round(m, 3)
    else:
        for k in ("title", "agency"):
            if k in rec:
                if not isinstance(rec[k], str) or not rec[k].strip():
                    raise ValueError(f"{rid}: {k} must be a non-empty string")
                clean[k] = rec[k].strip()
        if "same_matter_as" in rec:
            v = rec["same_matter_as"]
            if v is not None and not (isinstance(v, str) and v.startswith("inq_")):
                raise ValueError(f"{rid}: same_matter_as must be an inquiry id or null")
            if v == rid:
                raise ValueError(f"{rid}: same_matter_as points at itself")
            clean["same_matter_as"] = v
        if "matter_type" in rec:
            if rec["matter_type"] not in MATTER_TYPES:
                raise ValueError(f"{rid}: matter_type must be one of {sorted(MATTER_TYPES)}")
            clean["matter_type"] = rec["matter_type"]
        if "drop" in rec:
            if not isinstance(rec["drop"], bool):
                raise ValueError(f"{rid}: drop must be true or false")
            clean["drop"] = rec["drop"]
        if "absence_note" in rec:
            if rec["absence_note"] is not None and rec["absence_note"] not in ABSENCE_NOTES:
                raise ValueError(f"{rid}: absence_note must be one of {list(ABSENCE_NOTES)} or null")
            clean["absence_note"] = rec["absence_note"]
        if "absence_verified" in rec:
            v = rec["absence_verified"]
            if not isinstance(v, bool):
                raise ValueError(f"{rid}: absence_verified must be true or false")
            if v and not rec.get("absence_note"):
                raise ValueError(f"{rid}: absence_verified true needs an absence_note (what the full sections showed)")
            clean["absence_verified"] = v
        if "absence_evidence" in rec:
            v = rec["absence_evidence"]
            if v is not None and (not isinstance(v, str) or len(v) > MAX_EVIDENCE):
                raise ValueError(f"{rid}: absence_evidence must be a string of at most {MAX_EVIDENCE} characters")
            clean["absence_evidence"] = v
    return clean


def reset_labels(con) -> None:
    """Put every previously labelled row back to its rule output, so that a
    label removed from labels/ stops applying."""
    con.execute("""UPDATE changes SET tags=rule_tags, materiality=rule_materiality, review='rules'
                   WHERE review != 'rules' AND rule_tags IS NOT NULL""")
    con.execute("""UPDATE inquiries SET title=rule_title, matter_type=rule_matter_type,
                   agency_or_court=rule_agency, same_matter_as=NULL, dropped=0, absence_note=NULL,
                   absence_evidence=NULL, absence_verified=NULL, review='rules'
                   WHERE (review != 'rules' OR dropped != 0 OR same_matter_as IS NOT NULL
                          OR absence_note IS NOT NULL OR absence_verified IS NOT NULL) AND rule_title IS NOT NULL""")


def apply_labels(con, labels_dir: Path | None = None) -> int:
    """Apply labels to the changes and inquiries tables, starting from the
    rule output. Returns the number of rows updated. Labels for ids that no
    longer exist are ignored. Every label is validated before any is applied."""
    labels = read_labels(labels_dir)
    cleaned = {rid: _validate(rid, labels[rid]) for rid in sorted(labels)}
    reset_labels(con)
    n = 0
    for rid, clean in cleaned.items():
        review = labels[rid].get("review", "model")
        if rid.startswith("chg_"):
            sets, vals = ["review=?"], [review]
            if "tags" in clean:
                sets.append("tags=?")
                vals.append(json.dumps(clean["tags"]))
            if "materiality" in clean:
                sets.append("materiality=?")
                vals.append(clean["materiality"])
            cur = con.execute(f"UPDATE changes SET {', '.join(sets)} WHERE id=?", (*vals, rid))
        else:
            sets, vals = ["review=?"], [review]
            mapping = {"title": "title", "matter_type": "matter_type", "agency": "agency_or_court",
                       "same_matter_as": "same_matter_as", "absence_note": "absence_note",
                       "absence_evidence": "absence_evidence"}
            for k, col in mapping.items():
                if k in clean:
                    sets.append(f"{col}=?")
                    vals.append(clean[k])
            if "drop" in clean:
                sets.append("dropped=?")
                vals.append(1 if clean["drop"] else 0)
            if "absence_verified" in clean:
                sets.append("absence_verified=?")
                vals.append(1 if clean["absence_verified"] else 0)
            cur = con.execute(f"UPDATE inquiries SET {', '.join(sets)} WHERE id=?", (*vals, rid))
        n += cur.rowcount
    return n


def review_queue(con, limit: int = 200, min_materiality: float = 0.0) -> list[dict]:
    """Highest-materiality items still at review='rules', changes and inquiries
    together, deterministic order."""
    items = []
    for r in con.execute(
            """SELECT c.*, f.filed_date, f.url, co.name FROM changes c
               JOIN filings f ON f.accession = c.to_accession JOIN companies co ON co.cik = c.cik
               WHERE c.review = 'rules' AND c.materiality >= ? AND c.tags NOT LIKE '%"boilerplate"%'""",
            (min_materiality,)):
        items.append({
            "id": r["id"], "record_type": "change", "priority": r["materiality"], "cik": r["cik"],
            "company_name": r["name"], "kind": r["kind"], "change_type": r["change_type"],
            "filed_date": r["filed_date"], "url": r["url"], "rule_tags": json.loads(r["tags"]),
            "rule_materiality": r["materiality"], "old_text": r["old_text"], "new_text": r["new_text"],
            "fields_to_label": sorted(CHANGE_FIELDS),
        })
    for r in con.execute(
            """SELECT i.*, co.name FROM inquiries i JOIN companies co ON co.cik = i.cik
               WHERE i.review = 'rules'"""):
        texts = [m["text"] for m in con.execute(
            "SELECT text FROM inquiry_mentions WHERE inquiry_id=? ORDER BY filed_date, accession, paragraph_id",
            (r["id"],))]
        items.append({
            "id": r["id"], "record_type": "inquiry", "priority": round(0.5 + 0.5 * (1 - r["confidence"]), 3),
            "cik": r["cik"], "company_name": r["name"], "rule_title": r["title"],
            "rule_matter_type": r["matter_type"], "rule_agency": r["agency_or_court"], "status": r["status"],
            "first_text": texts[0] if texts else "", "last_text": texts[-1] if texts else "",
            "fields_to_label": sorted(INQUIRY_FIELDS),
        })
    items.sort(key=lambda x: (-x["priority"], x["id"]))
    return items[:limit]
