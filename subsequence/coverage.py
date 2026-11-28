"""Segmentation coverage report over every 10-K / 10-Q a source holds."""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor

from .edgar import FilingRef, FixtureSource, PERIODIC_FORMS
from .segment import KINDS, segment

_SRC = None


def _init(root):
    global _SRC
    _SRC = FixtureSource(root)


def _one(f: FilingRef) -> dict:
    res = segment(_SRC.document(f), f.form)
    row = {"cik": f.cik, "accession": f.accession, "form": f.form, "filed": f.filed_date}
    for k in KINDS:
        s = res.sections.get(k)
        row[k] = None if s is None else {"method": s.method, "chars": s.char_len,
                                         "paras": len(s.paragraphs), "xref": s.xref,
                                         "head": s.paragraphs[0][:100] if s.paragraphs else ""}
    return row


def run(source: FixtureSource, ciks=None, workers: int | None = None) -> list[dict]:
    tick = {}
    jobs = []
    for c in ciks or source.ciks():
        for f in source.filings(c, PERIODIC_FORMS):
            jobs.append(f)
            tick[f.cik] = source._ticker_of.get(f.cik, f.cik)
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count(), initializer=_init,
                             initargs=(str(source.root),)) as ex:
        rows = list(ex.map(_one, jobs, chunksize=2))
    for r in rows:
        r["ticker"] = tick[r["cik"]]
    rows.sort(key=lambda r: (r["ticker"], r["filed"], r["accession"]))
    return rows


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    tenk = [r for r in rows if r["form"] == "10-K"]
    lp = sum(1 for r in rows if r["legal_proceedings"])
    lp_x = sum(1 for r in rows if r["legal_proceedings"] and r["legal_proceedings"]["xref"])
    ct = sum(1 for r in rows if r["contingencies"])
    rf_k = sum(1 for r in tenk if r["risk_factors"])
    rf_all = sum(1 for r in rows if r["risk_factors"])
    return {
        "filings": n, "ten_k": len(tenk),
        "legal_proceedings": lp, "legal_proceedings_xref": lp_x,
        "contingencies": ct,
        "risk_factors_10k": rf_k, "risk_factors_all": rf_all,
    }


def format_table(rows: list[dict]) -> str:
    def cell(s):
        if not s:
            return "MISSING".ljust(26)
        m = s["method"].replace("ixbrl:", "x:")
        m = m.replace("LegalMattersAndContingenciesTextBlock", "LegalMatters")
        m = m.replace("CommitmentsAndContingenciesDisclosureTextBlock", "CommitContDisc")
        m = m.replace("CommitmentsContingenciesAndGuaranteesTextBlock", "CommitContGuar")
        x = "*" if s.get("xref") else ""
        return f"{s['chars']:>7}{x:1} {m[:17]:17}"
    lines = [f"{'ticker':6} {'form':5} {'filed':10}  {'legal_proceedings':26}{'risk_factors':26}{'contingencies':26}"]
    for r in rows:
        lines.append(f"{r['ticker']:6} {r['form']:5} {r['filed']:10}  "
                     f"{cell(r['legal_proceedings'])}{cell(r['risk_factors'])}{cell(r['contingencies'])}")
    s = summarize(rows)
    n = s["filings"]
    pct = lambda a, b: f"{a}/{b} ({100.0 * a / b:.1f}%)" if b else "0/0"
    lines += [
        "",
        "* = legal proceedings section is a cross-reference to another part of the filing",
        f"legal_proceedings found: {pct(s['legal_proceedings'], n)}; of which cross-reference: {s['legal_proceedings_xref']}",
        f"contingencies found:     {pct(s['contingencies'], n)}",
        f"risk_factors in 10-K:    {pct(s['risk_factors_10k'], s['ten_k'])}",
        f"risk_factors any form:   {pct(s['risk_factors_all'], n)}",
    ]
    return "\n".join(lines)


def rows_from_db(con) -> list[dict]:
    """Coverage rows from the sections table of a built database."""
    rows = []
    for f in con.execute(
            """SELECT f.*, c.ticker FROM filings f JOIN companies c USING(cik)
               WHERE f.form IN ('10-K','10-Q') AND f.segmented=1"""):
        row = {"cik": f["cik"], "accession": f["accession"], "form": f["form"], "filed": f["filed_date"],
               "ticker": f["ticker"] or f["cik"]}
        for k in KINDS:
            s = con.execute("SELECT * FROM sections WHERE accession=? AND kind=?", (f["accession"], k)).fetchone()
            row[k] = None if s is None else {"method": s["method"], "chars": s["char_len"], "xref": s["xref"],
                                             "paras": None, "head": s["text"][:100]}
        rows.append(row)
    rows.sort(key=lambda r: (r["ticker"], r["filed"], r["accession"]))
    return rows
