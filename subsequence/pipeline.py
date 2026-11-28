"""Pipeline steps: ingest -> segment -> align/classify -> inquiries."""

from __future__ import annotations

import json
import logging
import os
from concurrent.futures import ProcessPoolExecutor

from . import store
from .align import align, comparison_pairs
from .classify import classify_change
from .edgar import PERIODIC_FORMS, FilingRef, Source, make_source, resolve_companies
from .inquiries import build_threads
from .segment import KINDS, segment
from .textutil import cik10, stable_id

log = logging.getLogger("subsequence")


# --------------------------------------------------------------------- ingest

def parse_shard(spec: str | None) -> tuple[int, int] | None:
    """``"I/N"`` (1-based) -> (I, N)."""
    if not spec:
        return None
    try:
        i, n = (int(x) for x in spec.split("/"))
    except ValueError:
        raise ValueError(f"--shard must look like I/N, got {spec!r}") from None
    if n < 1 or not 1 <= i <= n:
        raise ValueError(f"--shard {spec}: need 1 <= I <= N")
    return i, n


def shard_select(ciks, shard: tuple[int, int] | None) -> list[str]:
    """Deterministic split of a company list: sort by CIK, deduplicate, and
    give the k-th company (0-based) to shard ``k % N + 1``. Every company lands
    in exactly one shard and shard sizes differ by at most one."""
    ordered = sorted({cik10(c) for c in ciks})
    if not shard:
        return ordered
    i, n = shard
    return [c for k, c in enumerate(ordered) if k % n == i - 1]


def ingest(con, source: Source, companies: list[str] | None = None, since: str | None = None,
           forms=PERIODIC_FORMS, shard: tuple[int, int] | None = None, since_last: bool = False) -> list[str]:
    """Register companies and their periodic filings. Returns the CIKs ingested.

    ``shard`` keeps only this shard's part of the company list. With
    ``since_last`` a company already stored is asked only for filings on or
    after its newest stored filing (others start at ``since``), and with no
    companies given the stored companies are used."""
    tickers = source.company_tickers()
    latest = store.latest_filing_dates(con) if since_last else {}
    stored = [r[0] for r in con.execute("SELECT cik FROM companies ORDER BY cik")] if since_last else []
    if companies:
        resolved = resolve_companies(tickers, companies)
    elif stored:
        resolved = resolve_companies(tickers, stored)
    elif hasattr(source, "ciks"):
        resolved = resolve_companies(tickers, source.ciks())
    else:
        raise ValueError("no companies given")
    keep = set(shard_select([c for c, _t, _n in resolved], shard))
    out = []
    for c, ticker, name in sorted({r[0]: r for r in resolved if r[0] in keep}.values()):
        try:
            sub = source.submissions(c)
            name = sub.get("name") or name
            if not ticker and sub.get("tickers"):
                ticker = sub["tickers"][0]
        except Exception as e:  # noqa: BLE001
            log.warning("no submissions for %s: %s", c, e)
        store.upsert_company(con, c, name, ticker)
        for f in source.filings(c, forms, latest.get(c) or since):
            store.upsert_filing(con, f)
        out.append(c)
    store.set_meta(con, "source", {"kind": source.name,
                                   "root": str(getattr(source, "root", "")) or None})
    if since:
        store.set_meta(con, "since", since)
    con.commit()
    return out


def companies_with_new_filings(con) -> list[str]:
    """Companies with periodic filings not yet segmented (new since the last build)."""
    return [r[0] for r in con.execute(
        "SELECT DISTINCT cik FROM filings WHERE form IN ('10-K','10-Q') AND segmented=0 ORDER BY cik")]


# -------------------------------------------------------------------- segment

_WORKER_SRC = None


def _init_worker(kind, root):
    global _WORKER_SRC
    _WORKER_SRC = make_source(kind, root)


def _segment_one(f: FilingRef):
    try:
        res = segment(_WORKER_SRC.document(f), f.form)
        return f.accession, res.sections, None
    except Exception as e:  # noqa: BLE001
        return f.accession, {}, f"{type(e).__name__}: {e}"


def _ref(row) -> FilingRef:
    return FilingRef(row["cik"], row["accession"], row["form"], row["filed_date"], row["report_date"],
                     row["primary_doc"], row["url"], row["items"])


def segment_all(con, source: Source, force: bool = False, workers: int | None = None) -> dict:
    q = "SELECT * FROM filings WHERE form IN ('10-K','10-Q')" + ("" if force else " AND segmented=0")
    rows = con.execute(q + " ORDER BY cik, filed_date, accession").fetchall()
    refs = [_ref(r) for r in rows]
    errors = {}
    if not refs:
        return errors
    if source.name == "fixtures" and (workers is None or workers > 1) and len(refs) > 2:
        with ProcessPoolExecutor(max_workers=workers or os.cpu_count(), initializer=_init_worker,
                                 initargs=(source.name, str(source.root))) as ex:
            results = list(ex.map(_segment_one, refs, chunksize=2))
    else:
        global _WORKER_SRC
        _WORKER_SRC = source
        results = [_segment_one(f) for f in refs]
    for acc, sections, err in results:
        if err:
            errors[acc] = err
            log.warning("segment failed for %s: %s", acc, err)
            continue
        store.replace_sections(con, acc, sections)
    con.commit()
    return errors


# ------------------------------------------------------------ changes per CIK

def build_changes(con, cik: str) -> list[dict]:
    filings = [dict(r) for r in store.company_filings(con, cik)]
    rows = []
    for kind in KINDS:
        for prev, cur in comparison_pairs(filings, kind, lambda a, k: store.has_section(con, a, k)):
            old = [r["text"] for r in store.section_paragraphs(con, prev["accession"], kind)]
            new = [r["text"] for r in store.section_paragraphs(con, cur["accession"], kind)]
            for ch in align(old, new):
                cls = classify_change(kind, ch.change_type, ch.old_text, ch.new_text, ch.similarity)
                cid = stable_id("chg_", cik, kind, prev["accession"], cur["accession"], ch.change_type,
                                ch.old_ord, ch.new_ord)
                rows.append({
                    "id": cid, "cik": cik, "kind": kind,
                    "from_accession": prev["accession"], "to_accession": cur["accession"],
                    "change_type": ch.change_type, "old_ord": ch.old_ord, "new_ord": ch.new_ord,
                    "old_text": ch.old_text, "new_text": ch.new_text, "similarity": ch.similarity,
                    **cls,
                })
    store.replace_changes(con, cik, rows)
    return rows


def build(con, source: Source | None = None, force: bool = False, ciks: list[str] | None = None,
          incremental: bool = False) -> dict:
    """Segment new filings, then rebuild changes and threads for ``ciks``
    (default all companies; with ``incremental``, only companies that had new
    filings) and apply labels."""
    if source is None:
        meta = store.get_meta(con, "source") or {"kind": "fixtures", "root": None}
        source = make_source(meta["kind"], meta.get("root"))
    if incremental and ciks is None:
        ciks = companies_with_new_filings(con)
    errors = segment_all(con, source, force=force)
    if ciks is None:
        ciks = [r[0] for r in con.execute("SELECT cik FROM companies ORDER BY cik")]
    stats = {"segment_errors": errors, "changes": 0, "inquiries": 0, "companies_rebuilt": len(ciks),
             "rebuilt_ciks": [cik10(c) for c in ciks]}
    for c in ciks:
        c = cik10(c)
        stats["changes"] += len(build_changes(con, c))
        threads = build_threads(con, c)
        store.replace_inquiries(con, c, threads)
        stats["inquiries"] += len(threads)
    from .labels import apply_labels  # late import to avoid a cycle
    stats["labels_applied"] = apply_labels(con)
    con.commit()
    return stats


def dumps(o) -> str:
    return json.dumps(o, sort_keys=True, ensure_ascii=False)
