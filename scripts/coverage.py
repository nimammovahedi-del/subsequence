"""Print the segmentation coverage table for all fixture 10-K/10-Q filings.

Usage: python3 scripts/coverage.py [--fixtures DIR] [--json OUT]
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from subsequence.coverage import format_table, run  # noqa: E402
from subsequence.edgar import FixtureSource  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures")
    ap.add_argument("--json")
    a = ap.parse_args()
    rows = run(FixtureSource(a.fixtures))
    print(format_table(rows))
    if a.json:
        Path(a.json).write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
