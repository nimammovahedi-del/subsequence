"""Read a finished export (``api/v1`` and ``exports/v1``) into one object the
page builders use. The site is built only from these files, so it shows
exactly what the JSON downloads contain."""

from __future__ import annotations

import gzip
import json
from functools import cached_property
from pathlib import Path


def _read_ndjson_gz(p: Path) -> list[dict]:
    if not p.exists():
        return []
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class SiteData:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.api = self.root / "api" / "v1"
        self.ex = self.root / "exports" / "v1"
        if not (self.api / "index.json").exists():
            raise FileNotFoundError(f"{self.api / 'index.json'} not found: run export first")
        self.index = json.loads((self.api / "index.json").read_text(encoding="utf-8"))["companies"]
        self.companies: dict[str, dict] = {}
        for c in self.index:
            self.companies[c["cik"]] = json.loads((self.api / c["bundle"]).read_text(encoding="utf-8"))
        wq = json.loads((self.api / "went-quiet.json").read_text(encoding="utf-8"))
        # only the verified list is ever shown as "went quiet"
        self.went_quiet: list[dict] = wq.get("inquiries", [])
        self.verified_ids = {i["id"] for i in self.went_quiet}
        mp = self.ex / "manifest.json"
        self.manifest = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {"files": []}
        self.flags = _read_ndjson_gz(self.ex / "flags.ndjson.gz")
        self.plans = _read_ndjson_gz(self.ex / "plans.ndjson.gz")
        self._change_cache: dict[str, list[dict]] = {}

    # ---------------------------------------------------------- derived
    @cached_property
    def inquiries(self) -> list[dict]:
        out = [i for c in self.index for i in self.companies[c["cik"]]["inquiries"]]
        return out

    @cached_property
    def inquiry_by_id(self) -> dict[str, dict]:
        return {i["id"]: i for i in self.inquiries}

    @cached_property
    def filing_by_acc(self) -> dict[str, dict]:
        return {f["accession"]: f for b in self.companies.values() for f in b["filings"]}

    @cached_property
    def filing_dates(self) -> tuple[str | None, str | None]:
        ds = [f["filed_date"] for b in self.companies.values() for f in b["filings"] if f.get("filed_date")]
        return (min(ds), max(ds)) if ds else (None, None)

    @cached_property
    def flags_by_cik(self) -> dict[str, list[dict]]:
        d: dict[str, list[dict]] = {}
        for f in self.flags:
            d.setdefault(f["cik"], []).append(f)
        return d

    @cached_property
    def plans_by_cik(self) -> dict[str, list[dict]]:
        d: dict[str, list[dict]] = {}
        for p in self.plans:
            d.setdefault(p["cik"], []).append(p)
        return d

    def name(self, cik: str) -> str:
        b = self.companies.get(cik)
        return b["company"]["name"] if b else ""

    def totals(self) -> dict:
        return {
            "companies": len(self.index),
            "filings": sum(c["filings"] for c in self.index),
            "changes": sum(self.listed_changes(c["cik"]) for c in self.index),
            "inquiries": len(self.inquiries),
            "went_quiet": len(self.went_quiet),
            "flags": len(self.flags),
            "plans": len(self.plans),
        }

    def listed_changes(self, cik: str) -> int:
        """Text changes shown on the site for one company: boilerplate (date
        roll-forwards, renumbered notes) is left out. Every page uses this
        number so the totals agree."""
        return sum(len(g["items"]) for g in self.companies[cik].get("changes", []))

    def change_records(self, cik: str, kind: str | None = None) -> list[dict]:
        """Full change records of one company (all sections, or one), read
        from its change files."""
        if cik not in self._change_cache:
            recs = []
            for cf in self.companies[cik].get("change_files", []):
                p = self.api / cf["path"]
                if p.exists():
                    recs.extend(json.loads(p.read_text(encoding="utf-8"))["changes"])
            self._change_cache[cik] = recs
        recs = self._change_cache[cik]
        return [r for r in recs if kind is None or r["kind"] == kind]

    def first_annual_after(self, cik: str, date: str) -> dict | None:
        """The first 10-K filed after ``date`` (rule 2 of "went quiet")."""
        for f in self.companies[cik]["filings"]:
            if f["form"] == "10-K" and f["filed_date"] > date:
                return f
        return None
