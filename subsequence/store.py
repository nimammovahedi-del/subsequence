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
CREATE TABLE IF NOT EXISTS feed_records (
    cik TEXT NOT NULL,
    record_type TEXT NOT NULL,
    seq INTEGER NOT NULL,
    json TEXT NOT NULL,
    PRIMARY KEY (cik, record_type, seq)
);
CREATE TABLE IF NOT EXISTS feed_state (
    cik TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL
);
"""

# Columns added after milestone 1. They are added by ALTER TABLE (never in
# CREATE TABLE) so that new and migrated databases have the same layout.
# rule_* keep the rule output so that labels can be re-applied from scratch.
EXTRA_COLUMNS = (
    ("changes", "rule_tags", "TEXT"),
    ("changes", "rule_materiality", "REAL"),
    ("inquiries", "rule_title", "TEXT"),
    ("inquiries", "rule_matter_type", "TEXT"),
    ("inquiries", "rule_agency", "TEXT"),
    ("inquiries", "dropped", "INTEGER NOT NULL DEFAULT 0"),
    ("inquiries", "absence_note", "TEXT"),
    ("inquiries", "absence_evidence", "TEXT"),
    ("inquiries", "absence_verified", "INTEGER"),
)

# Tables keyed by company, in dependency order, with the SQL that selects one
# company's rows (used by merge). ``{db}`` is the schema name.
COMPANY_TABLES = (
    ("companies", "cik = ?"),
    ("filings", "cik = ?"),
    ("sections", "accession IN (SELECT accession FROM {db}.filings WHERE cik = ?)"),
    ("paragraphs", "accession IN (SELECT accession FROM {db}.filings WHERE cik = ?)"),
    ("changes", "cik = ?"),
    ("inquiries", "cik = ?"),
    ("inquiry_mentions", "inquiry_id IN (SELECT id FROM {db}.inquiries WHERE cik = ?)"),
    ("exhibit21", "cik = ?"),
    ("feed_records", "cik = ?"),
    ("feed_state", "cik = ?"),
)


def connect(path: str | Path) -> sqlite3.Connection:
    p = Path(path)
    if str(p) != ":memory:":
        p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL") if str(p) != ":memory:" else None
    con.executescript(SCHEMA)
    migrate(con)
    return con


def migrate(con, db: str = "main") -> None:
    for table, col, decl in EXTRA_COLUMNS:
        have = {r[1] for r in con.execute(f"PRAGMA {db}.table_info({table})")}
        if col not in have:
            con.execute(f"ALTER TABLE {db}.{table} ADD COLUMN {col} {decl}")
    # rows written before the rule_* columns existed: their current values are
    # the rule output (no labels were applied before this version)
    con.execute(f"UPDATE {db}.changes SET rule_tags=tags, rule_materiality=materiality WHERE rule_tags IS NULL")
    con.execute(f"""UPDATE {db}.inquiries SET rule_title=title, rule_matter_type=matter_type,
                    rule_agency=agency_or_court WHERE rule_title IS NULL""")
    con.commit()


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
             old_text, new_text, similarity, tags, entities, materiality, review, rule_tags, rule_materiality)
           VALUES (:id, :cik, :kind, :from_accession, :to_accession, :change_type, :old_ord, :new_ord,
             :old_text, :new_text, :similarity, :tags, :entities, :materiality, :review, :tags, :materiality)""",
        [{**r, "tags": json.dumps(sorted(r.get("tags", []))),
          "entities": json.dumps(r.get("entities", {}), sort_keys=True)} for r in rows])


def replace_inquiries(con, cik: str, threads: list[dict]) -> None:
    ids = [r[0] for r in con.execute("SELECT id FROM inquiries WHERE cik=?", (cik,))]
    con.executemany("DELETE FROM inquiry_mentions WHERE inquiry_id=?", [(i,) for i in ids])
    con.execute("DELETE FROM inquiries WHERE cik=?", (cik,))
    for t in threads:
        con.execute(
            """INSERT INTO inquiries(id, cik, title, matter_type, agency_or_court, status, first_accession,
                 last_accession, first_date, last_date, anchor, confidence, review, same_matter_as, outcome_text,
                 rule_title, rule_matter_type, rule_agency)
               VALUES (:id, :cik, :title, :matter_type, :agency_or_court, :status, :first_accession,
                 :last_accession, :first_date, :last_date, :anchor, :confidence, :review, :same_matter_as,
                 :outcome_text, :title, :matter_type, :agency_or_court)""", {"same_matter_as": None, "outcome_text": None, **t})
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


def replace_feed_records(con, cik: str, record_type: str, records: list[dict]) -> None:
    """Store one company's flag or plan records (in the order the builder
    returned them), replacing earlier ones."""
    con.execute("DELETE FROM feed_records WHERE cik=? AND record_type=?", (cik, record_type))
    con.executemany("INSERT INTO feed_records(cik, record_type, seq, json) VALUES (?,?,?,?)",
                    [(cik, record_type, i, json.dumps(r, sort_keys=True, ensure_ascii=False))
                     for i, r in enumerate(records)])


def feed_records(con, record_type: str) -> list[dict]:
    return [json.loads(r[0]) for r in con.execute(
        "SELECT json FROM feed_records WHERE record_type=? ORDER BY cik, seq", (record_type,))]


def latest_filing_dates(con) -> dict[str, str]:
    """cik -> filed_date of the newest stored periodic filing."""
    return {r[0]: r[1] for r in con.execute(
        "SELECT cik, MAX(filed_date) FROM filings WHERE form IN ('10-K','10-Q') GROUP BY cik")}


def _columns(con, db: str, table: str) -> list[str]:
    return [r[1] for r in con.execute(f"PRAGMA {db}.table_info({table})")]


def merge_databases(con, paths: Iterable[str | Path]) -> dict:
    """Copy every company from each database in ``paths`` into ``con``.

    A company present in a source replaces all of that company's rows in the
    target (so a later shard or a newer state wins, and nothing stale is
    left). Shards built from one company list are disjoint, so the order of
    ``paths`` does not change the result. ``meta`` keys missing from the
    target are copied from the first source that has them."""
    stats = {"sources": 0, "companies": 0}
    for p in paths:
        p = str(p)
        if not Path(p).exists():
            raise FileNotFoundError(p)
        con.commit()
        con.execute("ATTACH DATABASE ? AS src", (p,))
        try:
            migrate(con, "src")
            have = {r[0] for r in con.execute("SELECT name FROM src.sqlite_master WHERE type='table'")}
            ciks = [r[0] for r in con.execute("SELECT cik FROM src.companies ORDER BY cik")]
            with con:
                for cik in ciks:
                    for table, where in reversed(COMPANY_TABLES):
                        con.execute(f"DELETE FROM main.{table} WHERE {where.format(db='main')}", (cik,))
                    for table, where in COMPANY_TABLES:
                        if table not in have:
                            continue  # written by an older version
                        cols = ",".join(_columns(con, "main", table))
                        con.execute(f"INSERT INTO main.{table}({cols}) SELECT {cols} FROM src.{table} "
                                    f"WHERE {where.format(db='src')}", (cik,))
                con.execute("INSERT OR IGNORE INTO main.meta(key, value) SELECT key, value FROM src.meta")
        finally:
            con.execute("DETACH DATABASE src")
        stats["sources"] += 1
        stats["companies"] += len(ciks)
    return stats
