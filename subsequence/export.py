"""Static exports.

``<out>/exports/v1/``: the cross-product contract from ARCHITECTURE.md
(manifest.json, inquiries/flags/plans/exhibit21 as gzipped NDJSON).

``<out>/api/v1/``: what the static site reads: ``index.json``,
``went-quiet.json``, a small first-load file per company under
``company/<cik>.json`` and its full change text under
``company/<cik>/changes-*.json`` (layout and size targets: ARCHITECTURE.md).

Everything is deterministic: records are sorted, JSON keys are sorted, gzip
headers carry mtime 0. Only ``manifest.generated_at`` depends on the clock
(``SOURCE_DATE_EPOCH`` pins it).
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import io
import json
import logging
import os
from pathlib import Path

from . import store
from .textutil import excerpt

log = logging.getLogger("subsequence")

SCHEMA_VERSION = "1.0.0"


def _dumps(o, pretty=False) -> str:
    if pretty:
        return json.dumps(o, sort_keys=True, ensure_ascii=False, indent=1)
    return json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def write_ndjson_gz(path: Path, records: list[dict]) -> bytes:
    buf = io.BytesIO()
    for r in records:
        buf.write(_dumps(r).encode("utf-8"))
        buf.write(b"\n")
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0, compresslevel=9) as gz:
        gz.write(buf.getvalue())
    data = out.getvalue()
    path.write_bytes(data)
    return data


def write_json(path: Path, obj, pretty=False) -> bytes:
    data = (_dumps(obj, pretty) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def generated_at() -> str:
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    t = dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc) if epoch else dt.datetime.now(dt.timezone.utc)
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def page_url(cik: str, anchor: str | None = None) -> str:
    base = os.environ.get("SUBSEQUENCE_BASE_URL", "").rstrip("/")
    u = f"{base}/company/{cik}/"
    return u + (f"#{anchor}" if anchor else "")


# ------------------------------------------------------------------ records

def _filing_ref(row) -> dict:
    return {"accession": row["accession"], "form": row["form"], "filed_date": row["filed_date"], "url": row["url"]}


def _company_filings(con, cik):
    """Periodic filings that carry a legal-proceedings or contingencies section."""
    return con.execute(
        """SELECT * FROM filings f WHERE f.cik=? AND f.form IN ('10-K','10-Q') AND EXISTS (
             SELECT 1 FROM sections s WHERE s.accession=f.accession
             AND s.kind IN ('legal_proceedings','contingencies'))
           ORDER BY f.filed_date, f.report_date, f.accession""", (cik,)).fetchall()


def inquiry_records(con) -> list[dict]:
    """Published inquiry threads: labels applied, ``same_matter_as`` groups
    combined, dropped threads left out (see inquiries.resolved_threads)."""
    from .inquiries import resolved_threads
    out = []
    names = {r["cik"]: r["name"] for r in con.execute("SELECT cik, name FROM companies")}
    filings = {r["accession"]: r for r in con.execute("SELECT * FROM filings")}
    for cik in sorted(names):
        fl = _company_filings(con, cik)
        latest = fl[-1]["filed_date"] if fl else None
        seq = [r["accession"] for r in fl]
        for t in resolved_threads(con, cik):
            ms = t["mentions"]
            events = []
            last_acc = None
            for m in ms:
                if m["change_type"] in ("first_mention", "modified"):
                    f = filings[m["accession"]]
                    events.append({"date": m["filed_date"], "accession": m["accession"], "url": f["url"],
                                   "change_type": m["change_type"], "excerpt": excerpt(m["text"], 300)})
                last_acc = m["accession"]
            if last_acc and (not events or events[-1]["accession"] != last_acc):
                f = filings[last_acc]
                lm = [m for m in ms if m["accession"] == last_acc][0]
                events.append({"date": f["filed_date"], "accession": last_acc, "url": f["url"],
                               "change_type": "last_mention", "excerpt": excerpt(lm["text"], 300)})
            if t["last_accession"] in seq:
                i = seq.index(t["last_accession"])
                if i + 1 < len(seq):
                    f = filings[seq[i + 1]]
                    events.append({"date": f["filed_date"], "accession": f["accession"], "url": f["url"],
                                   "change_type": "not_mentioned", "excerpt": ""})
            out.append({
                "record_type": "inquiry",
                "id": t["id"],
                "cik": cik,
                "company_name": names.get(cik, ""),
                "title": t["title"],
                "matter_type": t["matter_type"],
                "agency_or_court": t["agency_or_court"],
                "status": t["status"],
                "absence_note": t["absence_note"],
                "absence_evidence": t["absence_evidence"],
                "absent_from_later_annual": t["absent_from_later_annual"],
                "absence_verified": t["absence_verified"],
                "merged_from": t["merged_from"],
                "first_mentioned": _filing_ref(filings[t["first_accession"]]),
                "last_mentioned": _filing_ref(filings[t["last_accession"]]),
                "events": events,
                "confidence": t["confidence"],
                "review": t["review"],
                "page_url": page_url(cik, t["id"]),
                "updated_at": latest or t["last_date"],
            })
    out.sort(key=lambda r: (r["cik"], r["first_mentioned"]["filed_date"], r["id"]))
    return out


def exhibit21_records(con) -> list[dict]:
    """Only rows whose text has been fetched (the fixtures hold no exhibits)."""
    return [{"record_type": "exhibit21", "cik": r["cik"], "fiscal_year": r["fiscal_year"],
             "accession": r["accession"], "url": r["url"], "text": r["text"]}
            for r in con.execute("SELECT * FROM exhibit21 WHERE text IS NOT NULL ORDER BY cik, fiscal_year, accession")]


def submissions_fingerprint(sub: dict) -> str:
    """Hash of every accession number in a submissions JSON: it changes when
    the company files anything."""
    accs = sorted(sub.get("filings", {}).get("recent", {}).get("accessionNumber", []) or [])
    return hashlib.sha1("\n".join(accs).encode("utf-8")).hexdigest()


def refresh_feeds(con, source, ciks: list[str] | None = None, only_changed: bool = False,
                  stats: dict | None = None) -> list[str]:
    """Build flags and plans for ``ciks`` (default: every company) from the
    source and store them in the ``feed_records`` table. Returns notes. A
    company whose submissions cannot be read keeps its stored records.

    With ``only_changed`` a company whose submissions list is unchanged since
    its feeds were last built successfully is skipped: the builders read only
    the submissions and the documents they list, so the result would be the
    same, and skipping avoids re-reading years of 8-K and Form 4 documents."""
    notes = []
    st = stats if stats is not None else {}
    st.setdefault("feeds_built", 0)
    st.setdefault("feeds_unchanged", 0)
    try:
        from . import flags as flags_mod
    except Exception as e:  # noqa: BLE001
        flags_mod = None
        notes.append(f"flags module unavailable: {e}")
    try:
        from . import plans as plans_mod
    except Exception as e:  # noqa: BLE001
        plans_mod = None
        notes.append(f"plans module unavailable: {e}")
    # Bound document downloads: parse 8-K / NT documents only inside the ingest
    # window, and Form 4s only since the 10b5-1 checkbox existed (April 2023).
    since = store.get_meta(con, "since")
    plans_since = max(since or "", "2023-04-01")
    rows = con.execute("SELECT cik, name FROM companies ORDER BY cik").fetchall()
    if ciks is not None:
        wanted = set(ciks)
        rows = [r for r in rows if r["cik"] in wanted]
    for c in rows:
        try:
            sub = source.submissions(c["cik"])
        except Exception as e:  # noqa: BLE001
            notes.append(f"{c['cik']}: no submissions ({e})")
            continue

        fp = submissions_fingerprint(sub)
        if only_changed:
            row = con.execute("SELECT fingerprint FROM feed_state WHERE cik=?", (c["cik"],)).fetchone()
            if row and row[0] == fp:
                st["feeds_unchanged"] += 1
                continue

        def load(acc, _cik=c["cik"]):
            return source.document_by_accession(_cik, acc)

        ok = flags_mod is not None and plans_mod is not None
        if flags_mod is not None and hasattr(flags_mod, "build_flags"):
            try:
                recs = flags_mod.build_flags(c["cik"], c["name"], sub, load_document=load, parse_since=since)
                store.replace_feed_records(con, c["cik"], "flag", recs)
            except Exception as e:  # noqa: BLE001
                ok = False
                notes.append(f"{c['cik']}: flags failed ({type(e).__name__}: {e})")
        if plans_mod is not None and hasattr(plans_mod, "build_plans"):
            try:
                recs = plans_mod.build_plans(c["cik"], c["name"], sub, load, since=plans_since)
                store.replace_feed_records(con, c["cik"], "plan", recs)
            except Exception as e:  # noqa: BLE001
                ok = False
                notes.append(f"{c['cik']}: plans failed ({type(e).__name__}: {e})")
        st["feeds_built"] += 1
        if ok:
            con.execute("INSERT INTO feed_state(cik, fingerprint) VALUES (?, ?) ON CONFLICT(cik) DO UPDATE "
                        "SET fingerprint=excluded.fingerprint", (c["cik"], fp))
        else:
            con.execute("DELETE FROM feed_state WHERE cik=?", (c["cik"],))
    con.commit()
    return notes


def feed_records(con, source=None) -> tuple[list[dict], list[dict], list[str]]:
    """Flags and plans. With a source they are rebuilt for every company first;
    without one the stored records are used. Returns (flags, plans, notes)."""
    notes = refresh_feeds(con, source) if source is not None else []
    key = lambda r: (r.get("cik", ""), r.get("date") or "", r.get("id", ""))  # noqa: E731
    from .plans import normalize_plan_records
    return (sorted(store.feed_records(con, "flag"), key=key),
            sorted(normalize_plan_records(store.feed_records(con, "plan")), key=key), notes)


def _has_meta(con) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is not None


# ---------------------------------------------------------------- bundles
#
# api/v1/company/<cik>.json is what a company page loads first: company,
# filings, inquiries and a compact change index. Full old/new text is in
# api/v1/company/<cik>/changes-<kind>[-<years>].json, loaded on demand.

COMPANY_FILE_MAX = 1_000_000  # bytes, first load of a company page
_SNIPPET_BUDGET = 900_000  # snippets are dropped, lowest materiality first, above this
FILE_MAX = 2_000_000  # bytes, any single file
JSON_FILES_PER_COMPANY_MAX = 11  # plus one HTML page = 12 static files per company
SNIPPET_CHARS = 200
CHANGE_KINDS = ("legal_proceedings", "contingencies", "risk_factors")
_PACK_BUDGET = FILE_MAX - 50_000  # room for the file envelope


def _change_record(r) -> dict:
    """Full change, as stored in the per-section files. Filing details are
    in the company file's filings list (join on accession)."""
    return {
        "id": r["id"], "kind": r["kind"], "change_type": r["change_type"],
        "from_accession": r["from_accession"], "to_accession": r["to_accession"],
        "old_text": r["old_text"], "new_text": r["new_text"], "similarity": r["similarity"],
        "tags": json.loads(r["tags"]) if isinstance(r["tags"], str) else r["tags"],
        "entities": json.loads(r["entities"]) if isinstance(r["entities"], str) else r["entities"],
        "materiality": r["materiality"], "review": r["review"],
    }


def change_snippet(old: str | None, new: str | None, limit: int = SNIPPET_CHARS) -> str:
    """About ``limit`` characters around the first changed word: new text for
    additions and modifications, old text for removals."""
    old, new = old or "", new or ""
    if not new:
        return excerpt(old, limit)
    if not old:
        return excerpt(new, limit)
    a, b = old.split(), new.split()
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    start = max(0, i - 6)
    text = " ".join(b[start:])
    return ("…" if start else "") + excerpt(text, limit - (1 if start else 0))


def _is_boilerplate(c: dict) -> bool:
    return "boilerplate" in c["tags"]


def _pack(kind: str, changes: list[dict], dates: dict) -> list[tuple[str, list[dict]]]:
    """Split one section's changes into files of at most ``_PACK_BUDGET``
    bytes, in filing order. One file when it fits; otherwise whole years are
    packed together, a year is split by filing, and a single filing by change.
    Returns (file name, changes)."""
    sizes = [len(_dumps(c).encode("utf-8")) + 1 for c in changes]
    if sum(sizes) <= _PACK_BUDGET:
        return [(f"changes-{kind}.json", changes)]

    def year(c):
        return dates[c["to_accession"]][:4]

    # units: a year, or its filings, or its single changes when needed
    units: list[list[int]] = []
    i = 0
    while i < len(changes):
        j = i
        while j < len(changes) and year(changes[j]) == year(changes[i]):
            j += 1
        if sum(sizes[i:j]) <= _PACK_BUDGET:
            units.append(list(range(i, j)))
        else:
            k = i
            while k < j:
                m = k
                while m < j and changes[m]["to_accession"] == changes[k]["to_accession"]:
                    m += 1
                if sum(sizes[k:m]) <= _PACK_BUDGET:
                    units.append(list(range(k, m)))
                else:
                    units.extend([x] for x in range(k, m))
                k = m
        i = j
    parts: list[list[int]] = []
    cur: list[int] = []
    cur_size = 0
    for u in units:
        us = sum(sizes[x] for x in u)
        if cur and cur_size + us > _PACK_BUDGET:
            parts.append(cur)
            cur, cur_size = [], 0
        cur.extend(u)
        cur_size += us
    if cur:
        parts.append(cur)
    out, used = [], {}
    for part in parts:
        y1, y2 = year(changes[part[0]]), year(changes[part[-1]])
        base = f"changes-{kind}-{y1}" + (f"-{y2}" if y2 != y1 else "")
        used[base] = used.get(base, 0) + 1
        name = base + (f"-p{used[base]}" if used[base] > 1 else "") + ".json"
        out.append((name, [changes[x] for x in part]))
    return out


def split_changes(cik: str, changes: list[dict], dates: dict, include_boilerplate: bool = True) -> dict:
    """Compact index plus per-section files for one company's changes.
    ``changes`` are full records in display order; ``dates`` maps accession
    to filed date. Returns {index, counts, files: [(relpath, obj)], change_files}."""
    by_kind = {k: [] for k in CHANGE_KINDS}
    for c in changes:
        by_kind.setdefault(c["kind"], []).append(c)
    files, change_files, file_of = [], [], {}
    counts = {}
    for kind in sorted(by_kind, key=lambda k: (CHANGE_KINDS.index(k) if k in CHANGE_KINDS else 99, k)):
        cs = by_kind[kind]
        counts[kind] = {"total": len(cs), "boilerplate": sum(_is_boilerplate(c) for c in cs)}
        counts[kind]["indexed"] = counts[kind]["total"] - counts[kind]["boilerplate"]
        kept = cs if include_boilerplate else [c for c in cs if not _is_boilerplate(c)]
        if not kept:
            continue
        for name, part in _pack(kind, kept, dates):
            rel = f"company/{cik}/{name}"
            n = len(change_files)
            accs = sorted({c["to_accession"] for c in part}, key=lambda a: (dates[a], a))
            change_files.append({"path": rel, "kind": kind, "count": len(part),
                                 "from_date": dates[accs[0]], "to_date": dates[accs[-1]]})
            for c in part:
                file_of[c["id"]] = n
            files.append((rel, {"schema_version": SCHEMA_VERSION, "cik": cik, "kind": kind,
                                "boilerplate_included": include_boilerplate, "changes": part}))
    # index: non-boilerplate changes grouped by comparison (kind, from, to, file)
    index, cur_key = [], None
    for c in changes:
        if _is_boilerplate(c):
            continue
        key = (c["kind"], c["from_accession"], c["to_accession"], file_of.get(c["id"]))
        if key != cur_key:
            index.append({"kind": key[0], "from_accession": key[1], "to_accession": key[2], "file": key[3],
                          "items": []})
            cur_key = key
        index[-1]["items"].append({"id": c["id"], "change_type": c["change_type"], "tags": c["tags"],
                                   "materiality": c["materiality"],
                                   "snippet": change_snippet(c["old_text"], c["new_text"])})
    return {"index": index, "counts": counts, "files": files, "change_files": change_files}


def _company_changes(con, cik: str) -> list[dict]:
    return [_change_record(r) for r in con.execute(
        """SELECT c.* FROM changes c JOIN filings f ON f.accession = c.to_accession WHERE c.cik=?
           ORDER BY f.filed_date, c.to_accession, c.kind, COALESCE(c.new_ord, c.old_ord), c.change_type, c.id""",
        (cik,))]


def company_bundle(con, cik: str, inquiries: list[dict]) -> dict:
    """The company file plus its change files: {"company": obj, "files": [(relpath, obj)]}."""
    c = con.execute("SELECT * FROM companies WHERE cik=?", (cik,)).fetchone()
    flist = []
    for r in con.execute("SELECT * FROM filings WHERE cik=? ORDER BY filed_date, report_date, accession", (cik,)):
        secs = {s["kind"]: {"method": s["method"], "char_len": s["char_len"], "xref": s["xref"]}
                for s in con.execute("SELECT kind, method, char_len, xref FROM sections WHERE accession=?",
                                     (r["accession"],))}
        flist.append({**_filing_ref(r), "report_date": r["report_date"], "sections": secs})
    dates = {f["accession"]: f["filed_date"] for f in flist}
    changes = _company_changes(con, cik)
    split = split_changes(cik, changes, dates)
    if len(split["files"]) + 1 > JSON_FILES_PER_COMPANY_MAX:
        # too many files: keep only non-boilerplate full text (boilerplate stays counted)
        split = split_changes(cik, changes, dates, include_boilerplate=False)
    company = {
        "schema_version": SCHEMA_VERSION,
        "company": {"cik": cik, "name": c["name"], "ticker": c["ticker"], "page_url": page_url(cik)},
        "filings": flist,
        "inquiries": [i for i in inquiries if i["cik"] == cik],
        "change_counts": split["counts"],
        "change_files": split["change_files"],
        "changes": split["index"],
    }
    company["snippets_omitted"] = fit_snippets(company)
    return {"company": company, "files": split["files"]}


def fit_snippets(company: dict, budget: int = _SNIPPET_BUDGET) -> int:
    """Keep the company file under ``budget`` bytes by removing index snippets,
    lowest materiality first (ties: by id). Returns how many were removed;
    an item without a snippet has ``snippet: null``."""
    items = [it for g in company["changes"] for it in g["items"]]
    full = len(_dumps({**company, "snippets_omitted": len(items)}).encode("utf-8"))
    if full <= budget:
        return 0
    cost = {it["id"]: len(_dumps(it["snippet"]).encode("utf-8")) - 4 for it in items}  # vs null
    base = full - sum(cost.values())
    keep = set()
    room = budget - base
    for it in sorted(items, key=lambda it: (-it["materiality"], it["id"])):
        if cost[it["id"]] <= room:
            keep.add(it["id"])
            room -= cost[it["id"]]
    removed = 0
    for it in items:
        if it["id"] not in keep:
            it["snippet"] = None
            removed += 1
    return removed


def size_report(sizes: dict[str, dict[str, int]]) -> dict:
    """sizes: cik -> {relpath: bytes}. Checks the targets in ARCHITECTURE.md."""
    rows, violations = [], []
    for cik in sorted(sizes):
        files = sizes[cik]
        main = files.get(f"company/{cik}.json", 0)
        largest = max(files.values()) if files else 0
        row = {"cik": cik, "company_file": main, "largest_file": largest, "files": len(files),
               "total": sum(files.values())}
        rows.append(row)
        if main > COMPANY_FILE_MAX:
            violations.append(f"{cik}: company file {main} bytes > {COMPANY_FILE_MAX}")
        if largest > FILE_MAX:
            violations.append(f"{cik}: a file of {largest} bytes > {FILE_MAX}")
        if len(files) > JSON_FILES_PER_COMPANY_MAX:
            violations.append(f"{cik}: {len(files)} JSON files > {JSON_FILES_PER_COMPANY_MAX}")
    return {
        "targets": {"company_file_max": COMPANY_FILE_MAX, "file_max": FILE_MAX,
                    "json_files_per_company_max": JSON_FILES_PER_COMPANY_MAX},
        "companies": rows,
        "total_bytes": sum(r["total"] for r in rows),
        "total_files": sum(r["files"] for r in rows),
        "max_company_file": max((r["company_file"] for r in rows), default=0),
        "max_file": max((r["largest_file"] for r in rows), default=0),
        "max_files_per_company": max((r["files"] for r in rows), default=0),
        "violations": violations,
    }


def format_size_report(rep: dict, top: int = 5) -> str:
    lines = [f"api/v1 company data: {len(rep['companies'])} companies, {rep['total_files']} files, "
             f"{rep['total_bytes']:,} bytes; largest company file {rep['max_company_file']:,} "
             f"(target {rep['targets']['company_file_max']:,}), largest file {rep['max_file']:,} "
             f"(target {rep['targets']['file_max']:,}), most files per company {rep['max_files_per_company']} "
             f"(target {rep['targets']['json_files_per_company_max']})"]
    for r in sorted(rep["companies"], key=lambda r: (-r["total"], r["cik"]))[:top]:
        lines.append(f"  {r['cik']}  company {r['company_file']:>9,}  largest {r['largest_file']:>9,}  "
                     f"files {r['files']:>2}  total {r['total']:>10,}")
    for v in rep["violations"]:
        lines.append(f"SIZE TARGET EXCEEDED {v}")
    return "\n".join(lines)


def _clear_company_dir(d: Path) -> None:
    if d.is_dir():
        for p in d.glob("changes-*.json"):
            p.unlink()


def export(con, out: str | Path, source=None) -> dict:
    from .inquiries import went_quiet
    out = Path(out)
    ex = out / "exports" / "v1"
    api = out / "api" / "v1"
    ex.mkdir(parents=True, exist_ok=True)
    (api / "company").mkdir(parents=True, exist_ok=True)

    inquiries = inquiry_records(con)
    flags, plans, notes = feed_records(con, source)
    for n in notes:
        log.warning(n)
    files = []
    for name, rtype, recs in (("inquiries.ndjson.gz", "inquiry", inquiries),
                              ("flags.ndjson.gz", "flag", flags),
                              ("plans.ndjson.gz", "plan", plans),
                              ("exhibit21.ndjson.gz", "exhibit21", exhibit21_records(con))):
        data = write_ndjson_gz(ex / name, recs)
        files.append({"name": name, "record_type": rtype, "count": len(recs),
                      "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
    manifest = {"schema_version": SCHEMA_VERSION, "generated_at": generated_at(), "files": files}
    write_json(ex / "manifest.json", manifest, pretty=True)

    index = []
    sizes: dict[str, dict[str, int]] = {}
    for c in con.execute("SELECT * FROM companies ORDER BY cik").fetchall():
        cik = c["cik"]
        b = company_bundle(con, cik, inquiries)
        _clear_company_dir(api / "company" / cik)
        sz = {f"company/{cik}.json": len(write_json(api / "company" / f"{cik}.json", b["company"]))}
        for rel, obj in b["files"]:
            sz[rel] = len(write_json(api / rel, obj))
        sizes[cik] = sz
        co = b["company"]
        index.append({"cik": cik, "name": c["name"], "ticker": c["ticker"],
                      "filings": len(co["filings"]),
                      "changes": sum(v["total"] for v in co["change_counts"].values()),
                      "inquiries": len(co["inquiries"]),
                      "latest_filing": co["filings"][-1]["filed_date"] if co["filings"] else None,
                      "bundle": f"company/{cik}.json"})
    write_json(api / "index.json", {"schema_version": SCHEMA_VERSION, "companies": index})
    quiet = [i for i in inquiries if went_quiet(i)]
    quiet.sort(key=lambda i: (i["last_mentioned"]["filed_date"], i["id"]), reverse=True)
    # Only threads a reviewer checked against the full later annual report are
    # published as "went quiet". The rest are candidates awaiting that check.
    verified = [i for i in quiet if i.get("absence_verified") is True]
    candidates = [i for i in quiet if i.get("absence_verified") is not True]
    write_json(api / "went-quiet.json", {"schema_version": SCHEMA_VERSION, "inquiries": verified,
                                         "unverified_candidates": candidates})
    return {"manifest": manifest, "companies": len(index), "went_quiet": len(verified), "went_quiet_candidates": len(candidates), "notes": notes,
            "sizes": size_report(sizes)}
