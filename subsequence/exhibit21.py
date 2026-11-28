"""Exhibit 21 (subsidiaries of the registrant) per 10-K.

The filing index JSON (``.../<accession>/index.json``) lists document names
but not exhibit types, so the exhibit is found by name; when the
``-index.htm`` page is available its type column (``EX-21``) is preferred.
Raw text is stored per (cik, fiscal_year, accession). Downloads go through the
source interface (the fixtures hold no exhibit documents, so text stays NULL
there).
"""

from __future__ import annotations

import logging
import re

import lxml.html

from . import store
from .textutil import clean_text, dashed_accession

log = logging.getLogger("subsequence")

_EX21_RE = re.compile(r"(?i)(?:ex|exhibit)[-_]?21(?:[-_.]?([0-9]))?(?![0-9])")
_DOC_EXT = (".htm", ".html", ".txt")


def find_exhibit21(index_json: dict) -> str | None:
    """Name of the Exhibit 21 document in a filing index JSON, or None."""
    items = (index_json or {}).get("directory", {}).get("item", []) or []
    best = None
    for it in items:
        name = it.get("name", "")
        low = name.lower()
        if not low.endswith(_DOC_EXT) or re.match(r"^r\d+\.htm$", low):
            continue
        m = _EX21_RE.search(name)
        if not m:
            continue
        # prefer plain ex21, then ex21.1, then anything else; break ties by name
        rank = 0 if m.group(1) is None else (1 if m.group(1) == "1" else 2)
        key = (rank, name)
        if best is None or key < best[0]:
            best = (key, name)
    return best[1] if best else None


def exhibit_types_from_index_html(html: bytes | str) -> dict[str, str]:
    """Map document name -> type from an EDGAR ``-index.htm`` page."""
    if isinstance(html, str):
        html = html.encode("utf-8")
    root = lxml.html.fromstring(html)
    out = {}
    for tr in root.iter("tr"):
        cells = [clean_text(td.text_content()) for td in tr.findall("td")]
        if len(cells) >= 4:
            name = cells[2].split(" ")[0]
            typ = cells[3]
            if name:
                out[name] = typ
    return out


def find_exhibit21_typed(types: dict[str, str]) -> str | None:
    cands = sorted(n for n, t in types.items() if re.fullmatch(r"EX-21(?:\.\d+)?", t.strip().upper()))
    return cands[0] if cands else None


def html_to_text(doc: bytes | str) -> str:
    if isinstance(doc, str):
        doc = doc.encode("utf-8")
    try:
        root = lxml.html.fromstring(doc)
    except Exception:  # noqa: BLE001
        return clean_text(doc.decode("utf-8", "replace"))
    for bad in root.xpath("//script|//style"):
        bad.drop_tree()
    lines = []
    for el in root.iter("p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
        if any(isinstance(c.tag, str) and c.tag in ("p", "div", "tr", "table") for c in el):
            continue
        t = clean_text(" ".join(el.itertext()))
        if t:
            lines.append(t)
    return "\n".join(lines) if lines else clean_text(root.text_content())


def archive_url(cik: str, accession: str, name: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{dashed_accession(accession).replace('-', '')}/{name}"


def collect(con, source, cik: str) -> int:
    """Find (and, where the source can, download) Exhibit 21 for every 10-K of
    a company. Returns the number of rows stored."""
    n = 0
    for f in store.company_filings(con, cik, forms=("10-K",)):
        idx = source.filing_index(cik, f["accession"])
        if not idx:
            continue
        name = None
        html = source.filing_file(cik, f["accession"], f"{f['accession']}-index.htm")
        if html:
            name = find_exhibit21_typed(exhibit_types_from_index_html(html))
        name = name or find_exhibit21(idx)
        if not name:
            log.info("no Exhibit 21 found for %s", f["accession"])
            continue
        raw = source.filing_file(cik, f["accession"], name)
        text = html_to_text(raw) if raw else None
        fy = int((f["report_date"] or f["filed_date"])[:4])
        store.upsert_exhibit21(con, cik, fy, f["accession"], name, archive_url(cik, f["accession"], name), text)
        n += 1
    return n
