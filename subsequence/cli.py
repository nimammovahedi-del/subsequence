"""Command line: ``python -m subsequence <command>``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import exhibit21, store
from .coverage import format_table, rows_from_db, summarize
from .edgar import fixtures_dir, make_source
from .export import export
from .labels import review_queue
from .pipeline import build, ingest

DEFAULT_DB = "work/subsequence.sqlite"


def _source(args, con=None):
    kind = getattr(args, "source", None)
    root = getattr(args, "fixtures", None)
    if kind is None and con is not None:
        meta = store.get_meta(con, "source")
        if meta:
            kind, root = meta["kind"], root or meta.get("root")
    if kind is None:
        kind = "fixtures" if (root or fixtures_dir()) else "edgar"
    return make_source(kind, root, cache_dir=getattr(args, "cache", "work/http-cache"))


def _companies(args, source) -> list[str] | None:
    vals = []
    for v in args.companies or []:
        vals.extend(x for x in v.split(",") if x.strip())
    if getattr(args, "top", None):
        vals.extend(r["cik"] for r in source.public_float_ranking(args.top))
    return vals or None


def cmd_ingest(args) -> int:
    con = store.connect(args.db)
    src = _source(args)
    ciks = ingest(con, src, _companies(args, src), since=args.since)
    n = con.execute("SELECT COUNT(*) FROM filings").fetchone()[0]
    print(f"ingested {len(ciks)} companies from {src.name}; {n} filings in {args.db}")
    return 0


def cmd_build(args) -> int:
    con = store.connect(args.db)
    src = _source(args, con)
    stats = build(con, src, force=args.force)
    n21 = sum(exhibit21.collect(con, src, r[0]) for r in con.execute("SELECT cik FROM companies ORDER BY cik"))
    con.commit()
    stats["exhibit21_rows"] = n21
    print(json.dumps(stats, indent=1, sort_keys=True))
    return 1 if stats["segment_errors"] else 0


def cmd_export(args) -> int:
    con = store.connect(args.db)
    src = None
    if not args.no_feeds:
        try:
            src = _source(args, con)
        except Exception as e:  # noqa: BLE001
            logging.warning("no source for flags/plans: %s", e)
    res = export(con, args.out, source=src)
    for f in res["manifest"]["files"]:
        print(f"{f['name']:24} {f['count']:6} records  {f['bytes']:9} bytes  {f['sha256'][:12]}")
    print(f"{res['companies']} company bundles, {res['went_quiet']} went-quiet threads -> {args.out}")
    return 0


def cmd_coverage(args) -> int:
    con = store.connect(args.db)
    rows = rows_from_db(con)
    if not rows:
        from .coverage import run
        from .edgar import FixtureSource
        rows = run(FixtureSource(args.fixtures))
    print(format_table(rows))
    if args.json:
        Path(args.json).write_text(json.dumps({"summary": summarize(rows), "rows": rows}, indent=1))
    return 0


def cmd_review_queue(args) -> int:
    con = store.connect(args.db)
    items = review_queue(con, limit=args.limit, min_materiality=args.min_materiality)
    out = sys.stdout if args.out == "-" else open(args.out, "w", encoding="utf-8")
    try:
        for it in items:
            out.write(json.dumps(it, sort_keys=True, ensure_ascii=False) + "\n")
    finally:
        if out is not sys.stdout:
            out.close()
    if args.out != "-":
        print(f"{len(items)} items -> {args.out}")
    return 0


def cmd_run_all(args) -> int:
    rc = cmd_ingest(args)
    args.force = False
    rc |= cmd_build(args)
    args.no_feeds = False
    rc |= cmd_export(args)
    con = store.connect(args.db)
    s = summarize(rows_from_db(con))
    print(json.dumps({"coverage": s}, sort_keys=True))
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="subsequence")
    ap.add_argument("--db", default=DEFAULT_DB, help="SQLite path (default %(default)s)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def src_args(p):
        p.add_argument("--source", choices=["fixtures", "edgar"])
        p.add_argument("--fixtures", help="fixtures directory (default $SUBSEQUENCE_FIXTURES)")
        p.add_argument("--cache", default="work/http-cache", help="HTTP cache directory for edgar")

    p = sub.add_parser("ingest", help="register companies and their 10-K/10-Q filings")
    src_args(p)
    p.add_argument("--companies", action="append", help="tickers or CIKs, comma separated")
    p.add_argument("--top", type=int, help="add the N largest filers by dei:EntityPublicFloat")
    p.add_argument("--since", help="filed on or after YYYY-MM-DD")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("build", help="segment, align, classify, inquiries, exhibit 21")
    src_args(p)
    p.add_argument("--force", action="store_true", help="re-segment every filing")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("export", help="write exports/v1 and api/v1")
    src_args(p)
    p.add_argument("--out", default="dist")
    p.add_argument("--no-feeds", action="store_true", help="skip flags and plans")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("coverage", help="segmentation coverage table")
    p.add_argument("--fixtures")
    p.add_argument("--json")
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("review-queue", help="dump highest-materiality unreviewed items as JSONL")
    p.add_argument("--out", default="-")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--min-materiality", type=float, default=0.0)
    p.set_defaults(func=cmd_review_queue)

    p = sub.add_parser("run-all", help="ingest + build + export (CI)")
    src_args(p)
    p.add_argument("--companies", action="append")
    p.add_argument("--top", type=int)
    p.add_argument("--since")
    p.add_argument("--out", default="dist")
    p.set_defaults(func=cmd_run_all)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(message)s")
    return args.func(args)
