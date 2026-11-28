"""Shared plumbing for the flags and plans feeds.

Contents:
- record ids, sec.gov URLs, dates and text helpers used by ``flags`` and ``plans``
- an inline XBRL fact reader (lxml) for dei: cover facts and ecd: Item 408 facts
- iteration over a SEC submissions JSON (``filings.recent`` plus older pages)
- deterministic gzipped NDJSON output
- SQLite DDL and upsert helpers (stdlib sqlite3) for the two feed tables

Everything here is deterministic. No network access.
"""

from __future__ import annotations

import datetime as _dt
import gzip
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
from typing import Any, Callable, Iterable, Iterator

from lxml import etree
from lxml import html as lxml_html

EXCERPT_MAX = 300
IX_NS = "http://www.xbrl.org/2013/inlineXBRL"
XBRLI_NS = "http://www.xbrl.org/2003/instance"
XBRLDI_NS = "http://xbrl.org/2006/xbrldi"

# A document loader takes an accession (dashed) and returns the raw primary
# document (bytes or str), or None when it is not available.
DocLoader = Callable[[str], "bytes | str | None"]


# ---------------------------------------------------------------- identity

def pad_cik(cik: int | str) -> str:
    return str(int(str(cik).strip())).zfill(10)


def dashed_accession(acc: str) -> str:
    a = re.sub(r"[^0-9]", "", acc)
    if len(a) != 18:
        return acc
    return f"{a[:10]}-{a[10:12]}-{a[12:]}"


def stable_id(prefix: str, *parts: Any) -> str:
    key = "|".join("" if p is None else str(p) for p in parts)
    return prefix + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def filing_url(cik: int | str, accession: str, primary_document: str | None = None) -> str:
    """sec.gov URL for a filing: the primary document when known, else the index page."""
    c = str(int(str(cik)))
    acc = dashed_accession(accession)
    nodash = acc.replace("-", "")
    doc = (primary_document or "").strip()
    # Form 3/4/5 primaryDocument is the XSL-rendered path (xslF345X05/doc4.xml);
    # it is a valid sec.gov URL, so keep it as given.
    if doc:
        return f"https://www.sec.gov/Archives/edgar/data/{c}/{nodash}/{doc}"
    return f"https://www.sec.gov/Archives/edgar/data/{c}/{nodash}/{acc}-index.htm"


# ---------------------------------------------------------------- text

_QUOTES = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "‑": "-", "‐": "-",
    "\xa0": " ", "​": "", "﻿": "",
})
_WS = re.compile(r"\s+")


def clean(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s).translate(_QUOTES)
    return _WS.sub(" ", s).strip()


def excerpt(s: str | None, limit: int = EXCERPT_MAX) -> str:
    s = clean(s)
    if len(s) <= limit:
        return s
    cut = s[: limit - 1]
    sp = cut.rfind(" ")
    if sp > limit * 0.6:
        cut = cut[:sp]
    return cut.rstrip(" ,;:") + "…"


def to_bytes(doc: bytes | str) -> bytes:
    return doc if isinstance(doc, bytes) else doc.encode("utf-8")


def decode_bytes(raw: bytes) -> str:
    """UTF-8 when valid (EDGAR documents often omit a charset), else declared
    charset, else Windows-1252."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    m = re.search(rb"charset=[\"']?([A-Za-z0-9_\-]+)", raw[:4000])
    if m:
        try:
            return raw.decode(m.group(1).decode("ascii"), errors="replace")
        except LookupError:
            pass
    return raw.decode("cp1252", errors="replace")


_BLOCK_TAGS = {"p", "div", "tr", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6",
               "table", "section", "article", "ul", "ol"}


def html_to_text(doc: bytes | str) -> str:
    """Plain text of an HTML/XHTML filing, one line per block element."""
    raw = to_bytes(doc)
    if not raw.strip():
        return ""
    s = decode_bytes(raw)
    s = re.sub(r"^\s*<\?xml[^>]*\?>", "", s)
    try:
        root = lxml_html.fromstring(s)
    except (etree.ParserError, ValueError):
        return clean(raw.decode("utf-8", "replace"))
    for bad in root.xpath("//script|//style|//*[local-name()='header']"):
        if bad.getparent() is not None:
            bad.drop_tree()
    # inline XBRL hidden facts are not visible text
    for hid in root.xpath("//*[local-name()='hidden']"):
        if hid.getparent() is not None:
            hid.drop_tree()
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        tag = el.tag.rsplit("}", 1)[-1].lower()
        if tag in _BLOCK_TAGS or tag in ("td", "th"):
            sep = "\n" if tag not in ("td", "th") else " "
            el.tail = sep + (el.tail or "")
    text = root.text_content()
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES)
    lines = [_WS.sub(" ", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)


_ABBREV = ["Mr", "Ms", "Mrs", "Dr", "Jr", "Sr", "Inc", "Co", "Corp", "Ltd", "No",
           "St", "U.S", "L.L.C", "L.P", "N.A", "Messrs", "vs", "Nos", "Gov", "Hon",
           "Jan", "Feb", "Mar", "Apr", "Aug", "Sept", "Sep", "Oct", "Nov", "Dec"]
_ABBREV_RE = re.compile(r"\b(" + "|".join(re.escape(a) for a in _ABBREV) + r")\.")
_INITIAL_RE = re.compile(r"\b([A-Z])\.(?=\s*[A-Z(\"'])")


def split_sentences(text: str) -> list[str]:
    """Rule-based sentence split that keeps "Mr.", initials and "Inc." intact."""
    t = _ABBREV_RE.sub(lambda m: m.group(1) + "․", text)
    t = _INITIAL_RE.sub(lambda m: m.group(1) + "․", t)
    parts = re.split(r"(?<=[.!?;])\s+(?=[A-Z\"(•*])|\n+", t)
    out = []
    for p in parts:
        p = p.replace("․", ".").strip()
        if p:
            out.append(p)
    return out


# ---------------------------------------------------------------- dates

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}
_MONTHS.update({"jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
                "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12})
_MONTH_ALT = ("January|February|March|April|May|June|July|August|September|October|"
              "November|December|Jan\\.?|Feb\\.?|Mar\\.?|Apr\\.?|Jun\\.?|Jul\\.?|Aug\\.?|"
              "Sept\\.?|Sep\\.?|Oct\\.?|Nov\\.?|Dec\\.?")
DATE_PATTERN = (r"(?:(?:" + _MONTH_ALT + r")\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}"
                r"|\d{1,2}\s+(?:" + _MONTH_ALT + r")\s+\d{4}"
                r"|\d{4}-\d{2}-\d{2}"
                r"|\d{1,2}/\d{1,2}/\d{2,4})")
DATE_RE = re.compile(DATE_PATTERN)


def parse_date(s: str | None) -> str | None:
    """Return ISO date (YYYY-MM-DD) for common SEC date spellings, else None."""
    if not s:
        return None
    s = clean(s)
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        y, mo, d = map(int, m.groups())
        return _iso(y, mo, d)
    m = re.search(r"([A-Za-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", s)
    if m and m.group(1).lower() in _MONTHS:
        return _iso(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\.?\s+(\d{4})", s)
    if m and m.group(2).lower() in _MONTHS:
        return _iso(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", s)
    if m:
        y = int(m.group(3))
        if y < 100:
            y += 2000
        return _iso(y, int(m.group(1)), int(m.group(2)))
    return None


def _iso(y: int, mo: int, d: int) -> str | None:
    try:
        return _dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def days_between(a: str | None, b: str | None) -> int | None:
    if not a or not b:
        return None
    return (_dt.date.fromisoformat(b) - _dt.date.fromisoformat(a)).days


def parse_number(s: str | None) -> float | None:
    if s is None:
        return None
    t = re.sub(r"[,$\s]", "", str(s))
    m = re.match(r"^\(?(-?\d+(?:\.\d+)?)\)?$", t)
    if not m:
        return None
    v = float(m.group(1))
    return -v if t.startswith("(") else v


# ---------------------------------------------------------------- inline XBRL

class IxFact(dict):
    """One inline XBRL fact: name, context, dims, period, format, text, value."""


_TRUE_GLYPHS = {"☒", "☑", "x", "X", "✔", "✓", "true", "yes", "\xfe", "\xfd"}
_FALSE_GLYPHS = {"☐", "o", "\xa8", "false", "no", "□", "q"}


def _ix_bool(fmt: str | None, text: str) -> bool | None:
    f = (fmt or "").lower()
    if f.endswith("fixed-true"):
        return True
    if f.endswith("fixed-false"):
        return False
    t = text.strip()
    if t in _TRUE_GLYPHS or t.lower() in _TRUE_GLYPHS:
        return True
    if t in _FALSE_GLYPHS or t.lower() in _FALSE_GLYPHS:
        return False
    return None


def parse_xml_root(doc: bytes | str):
    raw = to_bytes(doc)
    parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False,
                             no_network=True)
    try:
        return etree.fromstring(raw, parser)
    except etree.XMLSyntaxError:
        return None


def ix_facts(doc: bytes | str, prefixes: tuple[str, ...] = ("dei:", "ecd:")) -> list[IxFact]:
    """Inline XBRL facts whose name starts with one of ``prefixes``.

    Each fact carries its context dimensions (as a sorted tuple of
    ``axis=member``) and period so callers can group per individual.
    """
    root = parse_xml_root(doc)
    if root is None:
        return []
    contexts: dict[str, dict] = {}
    for ctx in root.iter("{%s}context" % XBRLI_NS):
        dims = []
        for mem in ctx.iter("{%s}explicitMember" % XBRLDI_NS):
            dims.append(f"{mem.get('dimension')}={(mem.text or '').strip()}")
        for mem in ctx.iter("{%s}typedMember" % XBRLDI_NS):
            dims.append(f"{mem.get('dimension')}={clean(''.join(mem.itertext()))}")
        period = {}
        for tag in ("startDate", "endDate", "instant"):
            el = ctx.find(".//{%s}%s" % (XBRLI_NS, tag))
            if el is not None and el.text:
                period[tag] = el.text.strip()
        contexts[ctx.get("id")] = {"dims": tuple(sorted(dims)), "period": period}
    facts: list[IxFact] = []
    for el in root.iter("{%s}nonNumeric" % IX_NS, "{%s}nonFraction" % IX_NS):
        name = el.get("name") or ""
        if not name.startswith(prefixes):
            continue
        text = clean("".join(el.itertext()))
        ctx = contexts.get(el.get("contextRef"), {"dims": (), "period": {}})
        fmt = el.get("format")
        f = IxFact(name=name, context=el.get("contextRef"), dims=ctx["dims"],
                   period=ctx["period"], format=fmt, text=text, id=el.get("id"))
        if el.tag.endswith("nonFraction"):
            v = parse_number(text)
            if v is not None and el.get("scale"):
                try:
                    v = v * (10 ** int(el.get("scale")))
                except ValueError:
                    pass
            if el.get("sign") == "-" and v is not None:
                v = -v
            f["value"] = v
        elif name.endswith("Flag"):
            f["value"] = _ix_bool(fmt, text)
        elif name.endswith("Date"):
            f["value"] = parse_date(text) or text
        elif fmt and "dur" in fmt.lower():
            f["value"] = text
        else:
            f["value"] = text
        facts.append(f)
    return facts


def duration_days(text: str | None, fmt: str | None = None) -> int | None:
    """ecd:TrdArrDuration in days: '427' with ixt-sec:durday, or ISO 'P303D'."""
    if not text:
        return None
    t = text.strip()
    m = re.fullmatch(r"P(?:(\d+)Y)?(?:(\d+)M)?(?:(\d+)D)?", t)
    if m and any(m.groups()):
        y, mo, d = (int(x or 0) for x in m.groups())
        return y * 365 + mo * 30 + d
    if re.fullmatch(r"[\d,]+", t):
        f = (fmt or "").lower()
        n = int(t.replace(",", ""))
        if "durmonth" in f:
            return n * 30
        if "duryear" in f:
            return n * 365
        return n
    return None


# ---------------------------------------------------------------- submissions

SUB_COLUMNS = ("accessionNumber", "filingDate", "reportDate", "form", "items",
               "primaryDocument", "primaryDocDescription", "acceptanceDateTime")


def _rows_from_columnar(cols: dict) -> Iterator[dict]:
    forms = cols.get("form") or []
    for i in range(len(forms)):
        row = {}
        for c in SUB_COLUMNS:
            arr = cols.get(c)
            row[c] = arr[i] if arr is not None and i < len(arr) else ""
        yield row


def iter_filings(submissions: dict, pages: Iterable[dict] | None = None) -> list[dict]:
    """All filings in a submissions JSON plus any older pages supplied.

    ``pages`` are the parsed JSON files listed in ``filings.files``
    (``CIK##########-submissions-001.json``...), which are columnar at top level.
    Rows are de-duplicated by accession and returned newest first.
    """
    rows: dict[str, dict] = {}
    recent = (submissions.get("filings") or {}).get("recent") or {}
    sources = [recent] + [p.get("filings", {}).get("recent", p) if isinstance(p, dict) else {}
                          for p in (pages or [])]
    for cols in sources:
        for r in _rows_from_columnar(cols):
            acc = dashed_accession(r["accessionNumber"])
            r["accessionNumber"] = acc
            rows.setdefault(acc, r)
    return sorted(rows.values(), key=lambda r: (r["filingDate"], r["accessionNumber"]),
                  reverse=True)


def older_page_names(submissions: dict) -> list[str]:
    return [f.get("name") for f in (submissions.get("filings") or {}).get("files") or []]


# ---------------------------------------------------------------- NDJSON

def write_ndjson(records: Iterable[dict], path: str) -> int:
    """Write records as deterministic gzipped NDJSON (sorted keys, sorted by
    cik/date/id, gzip mtime 0). Returns the record count."""
    recs = sorted(records, key=lambda r: (r.get("cik", ""), r.get("date") or "", r.get("id", "")))
    buf = io.BytesIO()
    for r in recs:
        buf.write(json.dumps(r, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8"))
        buf.write(b"\n")
    with open(path, "wb") as fh:
        with gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0, compresslevel=9) as gz:
            gz.write(buf.getvalue())
    return len(recs)


def read_ndjson(path: str) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


# ---------------------------------------------------------------- SQLite

DDL = """
CREATE TABLE IF NOT EXISTS feed_flags (
    id            TEXT PRIMARY KEY,
    cik           TEXT NOT NULL,
    company_name  TEXT,
    flag_type     TEXT NOT NULL,
    date          TEXT,
    accession     TEXT,
    form          TEXT,
    url           TEXT,
    source        TEXT,             -- submissions | document | rule
    record_json   TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS feed_flags_cik_date ON feed_flags (cik, date);
CREATE INDEX IF NOT EXISTS feed_flags_type ON feed_flags (flag_type);

CREATE TABLE IF NOT EXISTS feed_plans (
    id            TEXT PRIMARY KEY,
    cik           TEXT NOT NULL,
    company_name  TEXT,
    person        TEXT,
    role          TEXT,
    event         TEXT NOT NULL,    -- adopted | terminated | trade_under_plan
    date          TEXT,
    accession     TEXT,
    form          TEXT,
    url           TEXT,
    record_json   TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS feed_plans_cik_date ON feed_plans (cik, date);
CREATE INDEX IF NOT EXISTS feed_plans_person ON feed_plans (cik, person);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def upsert_flags(conn: sqlite3.Connection, records: Iterable[dict], updated_at: str | None = None) -> int:
    ensure_schema(conn)
    ts = updated_at or _now()
    n = 0
    for r in records:
        conn.execute(
            "INSERT INTO feed_flags (id, cik, company_name, flag_type, date, accession, form, url,"
            " source, record_json, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET company_name=excluded.company_name,"
            " flag_type=excluded.flag_type, date=excluded.date, accession=excluded.accession,"
            " form=excluded.form, url=excluded.url, source=excluded.source,"
            " record_json=excluded.record_json, updated_at=excluded.updated_at"
            " WHERE feed_flags.record_json IS NOT excluded.record_json",
            (r["id"], r["cik"], r.get("company_name"), r["flag_type"], r.get("date"),
             r.get("accession"), r.get("form"), r.get("url"),
             (r.get("detail") or {}).get("source"),
             json.dumps(r, sort_keys=True, ensure_ascii=False), ts))
        n += 1
    conn.commit()
    return n


def upsert_plans(conn: sqlite3.Connection, records: Iterable[dict], updated_at: str | None = None) -> int:
    ensure_schema(conn)
    ts = updated_at or _now()
    n = 0
    for r in records:
        conn.execute(
            "INSERT INTO feed_plans (id, cik, company_name, person, role, event, date, accession,"
            " form, url, record_json, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET company_name=excluded.company_name,"
            " person=excluded.person, role=excluded.role, event=excluded.event, date=excluded.date,"
            " accession=excluded.accession, form=excluded.form, url=excluded.url,"
            " record_json=excluded.record_json, updated_at=excluded.updated_at"
            " WHERE feed_plans.record_json IS NOT excluded.record_json",
            (r["id"], r["cik"], r.get("company_name"), r.get("person"), r.get("role"), r["event"],
             r.get("date"), r.get("accession"), r.get("form"), r.get("url"),
             json.dumps(r, sort_keys=True, ensure_ascii=False), ts))
        n += 1
    conn.commit()
    return n


def load_records(conn: sqlite3.Connection, table: str, cik: str | None = None) -> list[dict]:
    if table not in ("feed_flags", "feed_plans"):
        raise ValueError(table)
    q = f"SELECT record_json FROM {table}"
    args: tuple = ()
    if cik:
        q += " WHERE cik = ?"
        args = (pad_cik(cik),)
    q += " ORDER BY cik, date, id"
    return [json.loads(row[0]) for row in conn.execute(q, args)]
