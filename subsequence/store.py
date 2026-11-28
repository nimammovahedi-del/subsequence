"""SQLite schema and helpers. All writes are idempotent upserts or
delete-then-insert of derived rows inside one transaction, so reruns are safe."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterable

from .textutil import norm_hash, stable_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS companies (
    cik TEXT PRIMARY KEY CHECK (length(cik) = 10),
    name TEXT NOT NULL DEFAULT '',
    ticker TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS filings (
    accession TEXT PRIMARY KEY,
    cik TEXT NOT NULL REFERENCES companies(cik),
    form TEXT NOT NULL,
    filed_date TEXT NOT NULL,
    report_date TEXT NOT NULL DEFAULT '',
    primary_doc TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    items TEXT NOT NULL DEFAULT '',
    segmented INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS filings_cik ON filings(cik, filed_date);
CREATE TABLE IF NOT EXISTS sections (
    accession TEXT NOT NULL REFERENCES filings(accession),
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    method TEXT NOT NULL,
    char_len INTEGER NOT NULL,
    heading TEXT NOT NULL DEFAULT '',
    xref TEXT,
    PRIMARY KEY (accession, kind)
);
CREATE TABLE IF NOT EXISTS paragraphs (
    id TEXT PRIMARY KEY,
    accession TEXT NOT NULL,
    kind TEXT NOT NULL,
    ord INTEGER NOT NULL,
    text TEXT NOT NULL,
    norm_hash TEXT NOT NULL,
    UNIQUE (accession, kind, ord)
);
CREATE INDEX IF NOT EXISTS paragraphs_hash ON paragraphs(norm_hash);
CREATE TABLE IF NOT EXISTS changes (
    id TEXT PRIMARY KEY,
    cik TEXT NOT NULL,
    kind TEXT NOT NULL,
    from_accession TEXT NOT NULL,
    to_accession TEXT NOT NULL,
    change_type TEXT NOT NULL CHECK (change_type IN ('added', 'removed', 'modified')),
    old_ord INTEGER,
    new_ord INTEGER,
    old_text TEXT,
    new_text TEXT,
    similarity REAL,
    tags TEXT NOT NULL DEFAULT '[]',
    entities TEXT NOT NULL DEFAULT '{}',
    materiality REAL NOT NULL DEFAULT 0,
    review TEXT NOT NULL DEFAULT 'rules'
);
CREATE INDEX IF NOT EXISTS changes_cik ON changes(cik, to_accession);
CREATE TABLE IF NOT EXISTS inquiries (
    id TEXT PRIMARY KEY,
    cik TEXT NOT NULL,
    title TEXT NOT NULL,
    matter_type TEXT NOT NULL,
    agency_or_court TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('mentioned_in_latest', 'not_in_latest', 'outcome_stated')),
    first_accession TEXT NOT NULL,
    last_accession TEXT NOT NULL,
    first_date TEXT NOT NULL,
    last_date TEXT NOT NULL,
    anchor TEXT NOT NULL,
    confidence REAL NOT NULL,
    review TEXT NOT NULL DEFAULT 'rules',
    same_matter_as TEXT,
    outcome_text TEXT
);
CREATE TABLE IF NOT EXISTS inquiry_mentions (
    inquiry_id TEXT NOT NULL,
    accession TEXT NOT NULL,
    paragraph_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    filed_date TEXT NOT NULL,
    change_type TEXT NOT NULL,
    link_score REAL,
    text TEXT NOT NULL,
    PRIMARY KEY (inquiry_id, accession, paragraph_id)
);
CREATE TABLE IF NOT EXISTS exhibit21 (
    cik TEXT NOT NULL,
    fiscal_year INTEGER NOT NULL,
    accession TEXT NOT NULL,
    document TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    text TEXT,
    PRIMARY KEY (cik, fiscal_year, accession)
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    p = Path(path)
    if str(p) != ":memory:":
        p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL") if str(p) != ":memory:" else None
    con.executescript(SCHEMA)
    return con


def set_meta(con, key: str, value) -> None:
    con.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)))


def get_meta(con, key: str, default=None):
    r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else default


def upsert_company(con, cik: str, name: str = "", ticker: str = "") -> None:
    con.execute(
        """INSERT INTO companies(cik, name, ticker) VALUES (?, ?, ?)
           ON CONFLICT(cik) DO UPDATE SET
             name = CASE WHEN excluded.name != '' THEN excluded.name ELSE companies.name END,
             ticker = CASE WHEN excluded.ticker != '' THEN excluded.ticker ELSE companies.ticker END""",
        (cik, name or "", ticker or ""))


def upsert_filing(con, f) -> None:
    con.execute(
        """INSERT INTO filings(accession, cik, form, filed_date, report_date, primary_doc, url, items)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(accession) DO UPDATE SET cik=excluded.cik, form=excluded.form,
             filed_date=excluded.filed_date, report_date=excluded.report_date,
             primary_doc=excluded.primary_doc, url=excluded.url, items=excluded.items""",
        (f.accession, f.cik, f.form, f.filed_date, f.report_date or "", f.primary_doc or "", f.url, f.items or ""))


def paragraph_id(accession: str, kind: str, ord_: int) -> str:
    return stable_id("par_", accession, kind, ord_)


def replace_sections(con, accession: str, sections: dict) -> None:
    """Store the segmenter output for one filing (replacing earlier output)."""
    con.execute("DELETE FROM paragraphs WHERE accession=?", (accession,))
    con.execute("DELETE FROM sections WHERE accession=?", (accession,))
    for kind in sorted(sections):
        s = sections[kind]
        con.execute(
            "INSERT INTO sections(accession, kind, text, method, char_len, heading, xref) VALUES (?,?,?,?,?,?,?)",
            (accession, kind, s.text, s.method, s.char_len, s.heading or "", s.xref))
        con.executemany(
            "INSERT INTO paragraphs(id, accession, kind, ord, text, norm_hash) VALUES (?,?,?,?,?,?)",
            [(paragraph_id(accession, kind, i), accession, kind, i, t, norm_hash(t))
             for i, t in enumerate(s.paragraphs)])
    con.execute("UPDATE filings SET segmented=1 WHERE accession=?", (accession,))


def company_filings(con, cik: str, forms: Iterable[str] = ("10-K", "10-Q")) -> list[sqlite3.Row]:
    forms = list(forms)
    q = f"SELECT * FROM filings WHERE cik=? AND form IN ({','.join('?' * len(forms))}) " \
        "ORDER BY filed_date, report_date, accession"
    return con.execute(q, [cik, *forms]).fetchall()


def section_paragraphs(con, accession: str, kind: str) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM paragraphs WHERE accession=? AND kind=? ORDER BY ord",
                       (accession, kind)).fetchall()


def has_section(con, accession: str, kind: str) -> bool:
    return con.execute("SELECT 1 FROM sections WHERE accession=? AND kind=?", (accession, kind)).fetchone() is not None


def replace_changes(con, cik: str, rows: list[dict]) -> None:
    con.execute("DELETE FROM changes WHERE cik=?", (cik,))
    con.executemany(
        """INSERT INTO changes(id, cik, kind, from_accession, to_accession, change_type, old_ord, new_ord,
             old_text, new_text, similarity, tags, entities, materiality, review)
           VALUES (:id, :cik, :kind, :from_accession, :to_accession, :change_type, :old_ord, :new_ord,
             :old_text, :new_text, :similarity, :tags, :entities, :materiality, :review)""",
        [{**r, "tags": json.dumps(sorted(r.get("tags", []))),
          "entities": json.dumps(r.get("entities", {}), sort_keys=True)} for r in rows])


def replace_inquiries(con, cik: str, threads: list[dict]) -> None:
    ids = [r[0] for r in con.execute("SELECT id FROM inquiries WHERE cik=?", (cik,))]
    con.executemany("DELETE FROM inquiry_mentions WHERE inquiry_id=?", [(i,) for i in ids])
    con.execute("DELETE FROM inquiries WHERE cik=?", (cik,))
    for t in threads:
        con.execute(
            """INSERT INTO inquiries(id, cik, title, matter_type, agency_or_court, status, first_accession,
                 last_accession, first_date, last_date, anchor, confidence, review, same_matter_as, outcome_text)
               VALUES (:id, :cik, :title, :matter_type, :agency_or_court, :status, :first_accession,
                 :last_accession, :first_date, :last_date, :anchor, :confidence, :review, :same_matter_as,
                 :outcome_text)""", {"same_matter_as": None, "outcome_text": None, **t})
        con.executemany(
            """INSERT OR REPLACE INTO inquiry_mentions(inquiry_id, accession, paragraph_id, kind, filed_date,
                 change_type, link_score, text) VALUES (?,?,?,?,?,?,?,?)""",
            [(t["id"], m["accession"], m["paragraph_id"], m["kind"], m["filed_date"], m["change_type"],
              m.get("link_score"), m["text"]) for m in t["mentions"]])


def upsert_exhibit21(con, cik, fiscal_year, accession, document, url, text) -> None:
    con.execute(
        """INSERT INTO exhibit21(cik, fiscal_year, accession, document, url, text) VALUES (?,?,?,?,?,?)
           ON CONFLICT(cik, fiscal_year, accession) DO UPDATE SET document=excluded.document,
             url=excluded.url, text=COALESCE(excluded.text, exhibit21.text)""",
        (cik, fiscal_year, accession, document, url, text))
