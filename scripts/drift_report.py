"""List the inquiry threads whose mentions drift from one matter to another.

Usage: python3 scripts/drift_report.py --db work/subsequence.sqlite [--cik CIK ...] [--top 40] [--json OUT]

For every thread: drift score (1 - worst consistency of a mention with the
thread's first mention and with the previous filing's mentions), first-to-last
consistency, opening-date conflicts with the first mention, and the shared
subject terms of first and last mention. See subsequence/drift.py.
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from subsequence.drift import distribution, drift_report  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--cik", action="append")
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    tickers = {r[0]: r[1] for r in con.execute("SELECT cik, ticker FROM companies")}
    rows = drift_report(con, a.cik)
    print(f"{len(rows)} threads; drift score distribution:")
    for rng, n in distribution(rows):
        print(f"  {rng}  {n}")
    print(f"  first and last mention open with conflicting dates: {sum(r['first_last_date_conflict'] for r in rows)}")
    print(f"  threads with a heading-only mention: {sum(1 for r in rows if r['heading_only_mentions'])}")
    print()
    print(f"{'drift':>5} {'f-l':>5} {'dc':>3} {'n':>3}  ticker id                   first..last")
    for r in rows[:a.top]:
        print(f"{r['drift']:5.2f} {r['first_last_consistency']:5.2f} {r['date_conflicts_with_first']:3d} "
              f"{r['mentions']:3d}  {tickers.get(r['cik'], r['cik']):6} {r['id']} {r['first_date']}..{r['last_date']}")
        print(f"      first: {r['first_text'][:110]}")
        print(f"      last:  {r['last_text'][:110]}")
        if r["worst_mention"]:
            print(f"      worst: {r['worst_mention']['filed_date']} {r['worst_mention']['text'][:100]}")
    if a.json:
        Path(a.json).write_text(json.dumps(rows, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
