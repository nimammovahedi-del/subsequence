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
from .export import export, format_size_report, refresh_feeds
from .labels import apply_labels, review_queue
from .pipeline import build, ingest, parse_shard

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
    return make_source(kind, root, cache_dir=getattr(args, "cache", "work/http-cache"),
                       max_rps=getattr(args, "max_rps", None) or 5.0)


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
    ciks = ingest(con, src, _companies(args, src), since=args.since, shard=parse_shard(args.shard),
                  since_last=args.since_last)
    args.ingested = ciks
    n = con.execute("SELECT COUNT(*) FROM filings").fetchone()[0]
    shard = f" (shard {args.shard})" if args.shard else ""
    print(f"ingested {len(ciks)} companies{shard} from {src.name}; {n} filings in {args.db}")
    return 0


def cmd_build(args) -> int:
    con = store.connect(args.db)
    src = _source(args, con)
    incremental = getattr(args, "incremental", False)
    stats = build(con, src, force=args.force, incremental=incremental)
    all_ciks = [r[0] for r in con.execute("SELECT cik FROM companies ORDER BY cik")]
    rebuilt = stats.pop("rebuilt_ciks")
    n21 = sum(exhibit21.collect(con, src, c) for c in rebuilt)
    con.commit()
    stats["exhibit21_rows"] = n21
    if not getattr(args, "no_feeds", False):
        # flags and plans come from 8-Ks and Form 4s, which arrive between
        # periodic filings: refresh them for every selected company
        feed_ciks = getattr(args, "ingested", None) or all_ciks
        notes = refresh_feeds(con, src, feed_ciks, only_changed=incremental, stats=stats)
        for n in notes:
            logging.warning(n)
    print(json.dumps(stats, indent=1, sort_keys=True))
    if stats["segment_errors"] and not getattr(args, "tolerate_segment_errors", False):
        return 1
    return 0


def _print_export(res, out) -> None:
    for f in res["manifest"]["files"]:
        print(f"{f['name']:24} {f['count']:6} records  {f['bytes']:9} bytes  {f['sha256'][:12]}")
    print(f"{res['companies']} company bundles, {res['went_quiet']} went-quiet threads ({res.get('went_quiet_candidates', 0)} more unverified) -> {out}")
    print(format_size_report(res["sizes"]))


def cmd_export(args) -> int:
    con = store.connect(args.db)
    src = None
    if not args.no_feeds:
        try:
            src = _source(args, con)
        except Exception as e:  # noqa: BLE001
            logging.warning("no source for flags/plans, using stored records: %s", e)
    res = export(con, args.out, source=src)
    _print_export(res, args.out)
    return 1 if (res["sizes"]["violations"] and getattr(args, "strict_sizes", False)) else 0


def _build_site(src, out) -> int:
    from .site import build_site, format_report
    res = build_site(src, out)
    print(format_report(res))
    return 1 if res["problems"] else 0


def cmd_site(args) -> int:
    """Static site pages. With --from, render an existing export directory
    (no database needed); otherwise export --db into --out first."""
    if args.source_dir:
        return _build_site(args.source_dir, args.out)
    con = store.connect(args.db)
    res = export(con, args.out, source=None)
    _print_export(res, args.out)
    return _build_site(args.out, args.out)


def cmd_merge(args) -> int:
    con = store.connect(args.db)
    st = store.merge_databases(con, args.shards)
    st["labels_applied"] = apply_labels(con)
    con.commit()
    print(json.dumps({"merged": st}, sort_keys=True))
    if args.out:
        res = export(con, args.out, source=None)
        _print_export(res, args.out)
        if res["sizes"]["violations"] and args.strict_sizes:
            return 1
    if args.review_out:
        return cmd_review_packets(argparse.Namespace(db=args.db, out=args.review_out))
    return 0


def cmd_list_companies(args) -> int:
    """Resolve the company selection once (e.g. for shard jobs that must all
    see the same list) and print it as comma-separated CIKs."""
    from .edgar import resolve_companies
    from .pipeline import shard_select
    src = _source(args)
    wanted = _companies(args, src) or (src.ciks() if hasattr(src, "ciks") else [])
    ciks = shard_select([c for c, _t, _n in resolve_companies(src.company_tickers(), wanted)],
                        parse_shard(args.shard))
    print(",".join(ciks))
    return 0 if ciks else 1


def cmd_review_packets(args) -> int:
    from .packets import write_packets
    con = store.connect(args.db)
    st = write_packets(con, args.out)
    print(f"{st['inquiries']} inquiries in {st['companies']} review packets -> {args.out} "
          f"({st['bytes']:,} bytes, largest {st['largest']:,})")
    for cik in st["over_limit"]:
        print(f"PACKET OVER LIMIT {cik}")
    return 0


def cmd_verify_packets(args) -> int:
    from .verify import write_verify_packets
    con = store.connect(args.db)
    st = write_verify_packets(con, args.out)
    print(f"{st['threads']} went-quiet threads in verify packets -> {args.out} "
          f"({st['bytes']:,} bytes, largest {st['largest']:,}, truncated {len(st['truncated'])})")
    for i in st["no_annual_report"]:
        print(f"NO LATER ANNUAL REPORT {i}")
    for i in st["over_limit"]:
        print(f"PACKET OVER LIMIT {i}")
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
    args.no_feeds = False
    args.incremental = args.since_last
    rc |= cmd_build(args)  # also refreshes flags and plans for the ingested companies
    args.no_feeds = True  # export uses the records build just stored
    rc |= cmd_export(args)
    if args.review_out:
        rc |= cmd_review_packets(argparse.Namespace(db=args.db, out=args.review_out))
    if args.site:
        rc |= _build_site(args.out, args.out)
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
        p.add_argument("--max-rps", type=float, default=5.0,
                       help="EDGAR requests per second for this process (at most 5; lower it when several "
                            "shards run at once so that their sum stays at 5)")

    def select_args(p):
        p.add_argument("--companies", action="append", help="tickers or CIKs, comma separated")
        p.add_argument("--top", type=int, help="add the N largest filers by dei:EntityPublicFloat")
        p.add_argument("--since", help="filed on or after YYYY-MM-DD")
        p.add_argument("--shard", help="I/N: only the I-th of N parts of the company list (1-based, by CIK)")
        p.add_argument("--since-last", action="store_true",
                       help="incremental: per stored company only filings since its newest stored one; "
                            "with no companies given, the stored companies")

    p = sub.add_parser("ingest", help="register companies and their 10-K/10-Q filings")
    src_args(p)
    select_args(p)
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("build", help="segment, align, classify, inquiries, exhibit 21, flags and plans")
    src_args(p)
    p.add_argument("--force", action="store_true", help="re-segment every filing")
    p.add_argument("--incremental", action="store_true",
                   help="rebuild changes and threads only for companies with new filings")
    p.add_argument("--no-feeds", action="store_true", help="do not rebuild flags and plans")
    p.add_argument("--tolerate-segment-errors", action="store_true",
                   help="exit 0 even if some filings failed to segment (they are listed in the output)")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("export", help="write exports/v1 and api/v1")
    src_args(p)
    p.add_argument("--out", default="dist")
    p.add_argument("--no-feeds", action="store_true",
                   help="do not rebuild flags and plans from the source; export the stored ones")
    p.add_argument("--strict-sizes", action="store_true", help="exit 1 if a size target is exceeded")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("site", help="build the static site (HTML, CSS, JS, search index) next to the JSON")
    p.add_argument("--out", default="dist", help="output directory (default %(default)s)")
    p.add_argument("--from", dest="source_dir",
                   help="render an existing export directory instead of exporting --db first; api/ and exports/ "
                        "are copied into --out when it differs")
    p.set_defaults(func=cmd_site)

    p = sub.add_parser("merge", help="merge per-shard databases into --db, apply labels, export once")
    p.add_argument("shards", nargs="+", help="shard SQLite files")
    p.add_argument("--out", help="export directory (omit to merge only)")
    p.add_argument("--review-out", help="also write review packets to this directory")
    p.add_argument("--strict-sizes", action="store_true")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("list-companies", help="print the selected companies as comma-separated CIKs")
    src_args(p)
    p.add_argument("--companies", action="append")
    p.add_argument("--top", type=int)
    p.add_argument("--shard")
    p.set_defaults(func=cmd_list_companies)

    p = sub.add_parser("review-packets", help="one JSON file per company with its unreviewed inquiry threads")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_review_packets)

    p = sub.add_parser("verify-packets", help="one JSON file per went-quiet thread with the complete legal "
                                              "sections of the later annual report")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_verify_packets)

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
    select_args(p)
    p.add_argument("--out", default="dist")
    p.add_argument("--review-out", help="also write review packets to this directory")
    p.add_argument("--strict-sizes", action="store_true")
    p.add_argument("--tolerate-segment-errors", action="store_true")
    p.add_argument("--site", action="store_true", help="also build the static site into --out")
    p.set_defaults(func=cmd_run_all)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(message)s")
    return args.func(args)
