"""EDGAR access: a polite HTTP client and the "source" interface the pipeline uses.

Two sources implement the same interface:

- :class:`EdgarSource` talks to sec.gov through :class:`EdgarClient`
  (declared User-Agent from ``SEC_USER_AGENT``, at most 5 requests a second,
  retries with backoff, on-disk cache keyed by URL).
- :class:`FixtureSource` reads a local fixtures directory with the same
  layout as ``fixtures-data`` (manifest.json, filings/, submissions/, ...).

The rest of the pipeline only sees :class:`Source`.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Protocol

from .textutil import cik10, dashed_accession

PERIODIC_FORMS = ("10-K", "10-Q")

SEC_WWW = "https://www.sec.gov"
SEC_DATA = "https://data.sec.gov"


class EdgarError(RuntimeError):
    pass


class NotFound(EdgarError):
    pass


class MissingUserAgent(EdgarError):
    pass


# ------------------------------------------------------------------ transport

@dataclass
class Response:
    status: int
    body: bytes
    headers: dict = field(default_factory=dict)


class Transport(Protocol):
    def get(self, url: str, headers: dict) -> Response: ...


class UrllibTransport:
    """Plain urllib transport. Raises nothing for HTTP status codes; network
    errors propagate as OSError."""

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout

    def get(self, url: str, headers: dict) -> Response:
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return Response(r.status, body, dict(r.headers))
        except urllib.error.HTTPError as e:
            return Response(e.code, e.read() or b"", dict(e.headers or {}))


# --------------------------------------------------------------------- client

class RateLimiter:
    """Simple interval limiter: at most ``rate`` calls per second."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.interval = 1.0 / rate
        self.clock = clock
        self.sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self.clock()
            if now < self._next:
                self.sleep(self._next - now)
                now = self._next
            self._next = now + self.interval


class EdgarClient:
    """Cached, rate-limited, retrying GET client for sec.gov."""

    RETRY_STATUS = {429, 500, 502, 503, 504}

    def __init__(self, user_agent: str | None = None, cache_dir: str | os.PathLike = "work/http-cache",
                 transport: Transport | None = None, max_rps: float = 5.0, retries: int = 4,
                 backoff: float = 1.0, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        ua = user_agent if user_agent is not None else os.environ.get("SEC_USER_AGENT", "")
        if not ua or not ua.strip():
            raise MissingUserAgent(
                "SEC_USER_AGENT is not set. EDGAR requires a declared User-Agent such as "
                "'<project name> <contact email>'. Set the environment variable and retry.")
        if max_rps > 5:
            raise ValueError("max_rps above 5 is not allowed (project limit)")
        self.user_agent = " ".join(ua.split())  # a value pasted on two lines must not break the header
        self.cache_dir = Path(cache_dir)
        self.transport = transport or UrllibTransport()
        self.limiter = RateLimiter(max_rps, clock=clock, sleep=sleep)
        self.retries = retries
        self.backoff = backoff
        self.sleep = sleep
        self.requests_made = 0

    # cache -------------------------------------------------------------
    def cache_path(self, url: str) -> Path:
        h = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / h[:2] / (h + ".gz")

    def _cache_get(self, url: str, max_age: float | None) -> bytes | None:
        p = self.cache_path(url)
        if not p.exists():
            return None
        if max_age is not None and time.time() - p.stat().st_mtime > max_age:
            return None
        with gzip.open(p, "rb") as f:
            return f.read()

    def _cache_put(self, url: str, body: bytes) -> None:
        p = self.cache_path(url)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        with gzip.open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, p)

    # http --------------------------------------------------------------
    def get(self, url: str, max_age: float | None = None) -> bytes:
        """GET with cache. ``max_age`` (seconds) bounds the age of a cached copy;
        None means cached forever (right for immutable Archives content)."""
        cached = self._cache_get(url, max_age)
        if cached is not None:
            return cached
        headers = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip"}
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            self.limiter.wait()
            self.requests_made += 1
            try:
                r = self.transport.get(url, headers)
            except OSError as e:  # network failure
                last_err = e
                r = None
            if r is not None:
                if r.status == 200:
                    self._cache_put(url, r.body)
                    return r.body
                if r.status == 404:
                    raise NotFound(url)
                if r.status not in self.RETRY_STATUS:
                    raise EdgarError(f"HTTP {r.status} for {url}")
                last_err = EdgarError(f"HTTP {r.status} for {url}")
            if attempt < self.retries:
                delay = self.backoff * (2 ** attempt) + random.uniform(0, self.backoff / 4)
                if r is not None:
                    ra = {k.lower(): v for k, v in r.headers.items()}.get("retry-after")
                    if ra and str(ra).isdigit():
                        delay = max(delay, float(ra))
                self.sleep(delay)
        raise EdgarError(f"giving up on {url}: {last_err}")

    def get_json(self, url: str, max_age: float | None = None):
        return json.loads(self.get(url, max_age=max_age))

    # endpoints -----------------------------------------------------------
    def submissions(self, cik, max_age: float | None = 20 * 3600) -> dict:
        """Submissions JSON with the older ``filings.files`` pages merged into
        ``filings.recent`` (same column layout)."""
        c = cik10(cik)
        data = self.get_json(f"{SEC_DATA}/submissions/CIK{c}.json", max_age=max_age)
        recent = data.get("filings", {}).get("recent", {})
        for page in data.get("filings", {}).get("files", []) or []:
            older = self.get_json(f"{SEC_DATA}/submissions/{page['name']}", max_age=None)
            for k, vals in older.items():
                if isinstance(vals, list):
                    recent.setdefault(k, []).extend(vals)
        return data

    def archive_url(self, cik, accession: str, name: str) -> str:
        return f"{SEC_WWW}/Archives/edgar/data/{int(cik10(cik))}/{dashed_accession(accession).replace('-', '')}/{name}"

    def document(self, cik, accession: str, name: str) -> bytes:
        return self.get(self.archive_url(cik, accession, name))

    def filing_index(self, cik, accession: str) -> dict:
        return self.get_json(self.archive_url(cik, accession, "index.json"))

    def company_tickers(self, max_age: float | None = 7 * 86400) -> dict:
        return self.get_json(f"{SEC_WWW}/files/company_tickers.json", max_age=max_age)

    def frames(self, concept: str = "EntityPublicFloat", period: str = "CY2025Q2I",
               taxonomy: str = "dei", unit: str = "USD", max_age: float | None = 7 * 86400) -> dict:
        return self.get_json(f"{SEC_DATA}/api/xbrl/frames/{taxonomy}/{concept}/{unit}/{period}.json",
                             max_age=max_age)


# --------------------------------------------------------------------- source

@dataclass(frozen=True)
class FilingRef:
    cik: str
    accession: str
    form: str
    filed_date: str
    report_date: str
    primary_doc: str
    url: str
    items: str = ""


def filings_from_submissions(sub: dict, forms: Iterable[str] = PERIODIC_FORMS,
                             since: str | None = None) -> list[FilingRef]:
    """Turn a submissions JSON (with merged older pages) into FilingRefs.
    Amendments (10-K/A) are excluded; ``forms`` matches exactly."""
    forms = set(forms)
    c = cik10(sub["cik"])
    r = sub.get("filings", {}).get("recent", {})
    out = []
    seen = set()
    for i, acc in enumerate(r.get("accessionNumber", [])):
        form = r["form"][i]
        if form not in forms:
            continue
        filed = r["filingDate"][i]
        if since and filed < since:
            continue
        if acc in seen:
            continue
        seen.add(acc)
        doc = r.get("primaryDocument", [""] * (i + 1))[i]
        url = f"{SEC_WWW}/Archives/edgar/data/{int(c)}/{acc.replace('-', '')}/{doc}"
        items = r.get("items", [""] * (i + 1))[i] or ""
        out.append(FilingRef(c, acc, form, filed, r.get("reportDate", [""] * (i + 1))[i] or "", doc, url, items))
    out.sort(key=lambda f: (f.filed_date, f.accession))
    return out


class Source(Protocol):
    name: str

    def company_tickers(self) -> dict: ...
    def submissions(self, cik) -> dict: ...
    def filings(self, cik, forms: Iterable[str] = PERIODIC_FORMS, since: str | None = None) -> list[FilingRef]: ...
    def document(self, f: FilingRef) -> bytes: ...
    def document_by_accession(self, cik, accession: str) -> bytes | None: ...
    def filing_index(self, cik, accession: str) -> dict | None: ...
    def filing_file(self, cik, accession: str, name: str) -> bytes | None: ...
    def public_float_ranking(self, limit: int = 500) -> list[dict]: ...


def resolve_companies(tickers_json: dict, wanted: Iterable[str]) -> list[tuple[str, str, str]]:
    """Resolve tickers or CIKs to (cik10, ticker, name) via company_tickers.json."""
    by_ticker = {}
    by_cik = {}
    for row in tickers_json.values():
        c = cik10(row["cik_str"])
        by_ticker.setdefault(row["ticker"].upper(), (c, row["ticker"].upper(), row["title"]))
        by_cik.setdefault(c, (c, row["ticker"].upper(), row["title"]))
    out = []
    for w in wanted:
        w = w.strip()
        if not w:
            continue
        if w.isdigit() or w.upper().startswith("CIK"):
            c = cik10(w)
            out.append(by_cik.get(c, (c, "", "")))
        elif w.upper() in by_ticker:
            out.append(by_ticker[w.upper()])
        else:
            raise KeyError(f"unknown ticker {w!r}")
    return out


class EdgarSource:
    name = "edgar"

    def __init__(self, client: EdgarClient | None = None, **kw):
        self.client = client or EdgarClient(**kw)

    def company_tickers(self) -> dict:
        return self.client.company_tickers()

    def submissions(self, cik) -> dict:
        return self.client.submissions(cik)

    def filings(self, cik, forms=PERIODIC_FORMS, since=None) -> list[FilingRef]:
        return filings_from_submissions(self.submissions(cik), forms, since)

    def document(self, f: FilingRef) -> bytes:
        return self.client.document(f.cik, f.accession, f.primary_doc)

    def document_by_accession(self, cik, accession: str) -> bytes | None:
        """Primary document of any filing of the company, located through the
        submissions JSON."""
        sub = self.submissions(cik)
        r = sub.get("filings", {}).get("recent", {})
        for i, acc in enumerate(r.get("accessionNumber", [])):
            if acc == accession:
                doc = r.get("primaryDocument", [""] * (i + 1))[i]
                if not doc:
                    return None
                try:
                    return self.client.document(cik, accession, doc.split("/")[-1] if doc.startswith("xsl") else doc)
                except NotFound:
                    return None
        return None

    def filing_index(self, cik, accession):
        try:
            return self.client.filing_index(cik, accession)
        except NotFound:
            return None

    def filing_file(self, cik, accession, name):
        try:
            return self.client.document(cik, accession, name)
        except NotFound:
            return None

    def public_float_ranking(self, limit: int = 500, period: str = "CY2025Q2I") -> list[dict]:
        data = self.client.frames("EntityPublicFloat", period)
        rows = sorted(data.get("data", []), key=lambda r: (-float(r.get("val") or 0), r.get("cik", 0)))
        out, seen = [], set()
        for r in rows:
            c = cik10(r["cik"])
            if c in seen:
                continue
            seen.add(c)
            out.append({"cik": c, "name": r.get("entityName", ""), "public_float": r.get("val")})
            if len(out) >= limit:
                break
        return out


# default: a fixtures-data directory next to the repository checkout
DEFAULT_FIXTURES = str(Path(__file__).resolve().parents[2] / "fixtures-data")


def fixtures_dir() -> Path | None:
    """Fixtures directory from ``SUBSEQUENCE_FIXTURES`` (or the default path),
    or None when absent."""
    p = Path(os.environ.get("SUBSEQUENCE_FIXTURES", DEFAULT_FIXTURES))
    return p if (p / "manifest.json").exists() else None


class FixtureSource:
    """Reads the offline fixtures layout. Only filings whose primary document is
    present are listed."""

    name = "fixtures"

    def __init__(self, root: str | os.PathLike | None = None):
        root = Path(root) if root else fixtures_dir()
        if root is None or not (Path(root) / "manifest.json").exists():
            raise FileNotFoundError(f"no fixtures manifest under {root}")
        self.root = Path(root)
        with open(self.root / "manifest.json", encoding="utf-8") as f:
            self.manifest = json.load(f)
        self._by_acc = {}
        self._ticker_of = {}
        for m in self.manifest:
            self._by_acc[m["accession"]] = m
            self._ticker_of[cik10(m["cik"])] = m["ticker"]

    def _path(self, rel: str) -> Path:
        rel = rel[len("fixtures/"):] if rel.startswith("fixtures/") else rel
        p = (self.root / rel).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError(f"path escapes fixtures dir: {rel}")
        return p

    def _read_gz(self, p: Path) -> bytes:
        with gzip.open(p, "rb") as f:
            return f.read()

    def company_tickers(self) -> dict:
        return json.loads(self._read_gz(self.root / "company_tickers.json.gz"))

    def submissions(self, cik) -> dict:
        p = self.root / "submissions" / f"CIK{cik10(cik)}.json.gz"
        if not p.exists():
            raise NotFound(str(p))
        return json.loads(self._read_gz(p))

    def ciks(self) -> list[str]:
        return sorted(self._ticker_of)

    def filings(self, cik, forms=PERIODIC_FORMS, since=None) -> list[FilingRef]:
        c = cik10(cik)
        forms = set(forms)
        try:
            from_sub = {f.accession: f for f in filings_from_submissions(self.submissions(c), forms, since)}
        except NotFound:
            from_sub = {}
        out = []
        for m in self.manifest:
            if cik10(m["cik"]) != c or m["form"] not in forms:
                continue
            if since and m["filed"] < since:
                continue
            acc = m["accession"]
            s = from_sub.get(acc)
            doc = m["url"].rsplit("/", 1)[-1]
            out.append(FilingRef(c, acc, m["form"], m["filed"], m.get("report") or (s.report_date if s else ""),
                                 s.primary_doc if s else doc, m["url"], m.get("items") or (s.items if s else "")))
        out.sort(key=lambda f: (f.filed_date, f.accession))
        return out

    def document(self, f: FilingRef) -> bytes:
        m = self._by_acc.get(f.accession)
        if not m:
            raise NotFound(f.accession)
        return self._read_gz(self._path(m["path"]))

    def document_by_accession(self, cik, accession: str) -> bytes | None:
        m = self._by_acc.get(accession)
        if not m or cik10(m["cik"]) != cik10(cik):
            return None
        return self._read_gz(self._path(m["path"]))

    def filing_index(self, cik, accession):
        t = self._ticker_of.get(cik10(cik))
        if not t:
            return None
        p = self.root / "filings" / t / "index" / f"{accession}.json.gz"
        return json.loads(self._read_gz(p)) if p.exists() else None

    def filing_file(self, cik, accession, name):
        return None  # fixtures hold only primary documents and index JSON

    def public_float_ranking(self, limit: int = 500) -> list[dict]:
        # No frames API data in fixtures: fall back to the fixture companies.
        return [{"cik": c, "name": "", "public_float": None} for c in self.ciks()][:limit]


def make_source(kind: str, fixtures: str | None = None, cache_dir: str = "work/http-cache",
                max_rps: float = 5.0) -> Source:
    if kind == "fixtures":
        return FixtureSource(fixtures)
    if kind == "edgar":
        return EdgarSource(EdgarClient(cache_dir=cache_dir, max_rps=max_rps))
    raise ValueError(f"unknown source {kind!r}")
