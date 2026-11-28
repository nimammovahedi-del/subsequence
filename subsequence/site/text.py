"""Text helpers for the static site: escaping, display names, dates, word
diffs and the fixed wording for statuses. Nothing here changes stored data."""

from __future__ import annotations

import difflib
import html
import re

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTHS_LONG = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December"]

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def clean(s) -> str:
    """Data text as shown on a page: email-like strings are replaced (the
    site never shows an email address)."""
    return _EMAIL.sub("[address removed]", "" if s is None else str(s))


def esc(s) -> str:
    """HTML-escape data for element content and attribute values."""
    return html.escape(clean(s), quote=True)


# ------------------------------------------------------------------ names

# corporate suffixes and short words written in a fixed way
_WORDS = {
    "INC": "Inc", "INC.": "Inc.", "CO": "Co", "CO.": "Co.", "CORP": "Corp", "CORP.": "Corp.",
    "CORPORATION": "Corporation", "COMPANY": "Company", "LTD": "Ltd", "LTD.": "Ltd.", "PLC": "plc",
    "LLC": "LLC", "LP": "LP", "L.P.": "L.P.", "NV": "NV", "N.V.": "N.V.", "SA": "SA", "S.A.": "S.A.",
    "AG": "AG", "SE": "SE", "HOLDINGS": "Holdings", "GROUP": "Group", "THE": "The",
    "OF": "of", "AND": "and", "&": "&",
}
# acronyms and brand spellings that title case would get wrong
_SPECIAL = {
    "CVS": "CVS", "IBM": "IBM", "AT&T": "AT&T", "3M": "3M", "USA": "USA", "US": "US", "UPS": "UPS",
    "HP": "HP", "AMD": "AMD", "AIG": "AIG", "PNC": "PNC", "TJX": "TJX", "ADP": "ADP", "CSX": "CSX",
    "HCA": "HCA", "BNY": "BNY", "CME": "CME", "KLA": "KLA", "EOG": "EOG", "PPG": "PPG", "AES": "AES",
    "JPMORGAN": "JPMorgan", "UNITEDHEALTH": "UnitedHealth", "PAYPAL": "PayPal", "EXXONMOBIL": "ExxonMobil",
    "MCDONALD'S": "McDonald's", "MCDONALDS": "McDonalds", "MASTERCARD": "Mastercard",
}
_STATE_SUFFIX = re.compile(r"\s*[/\\][A-Z]{2,3}[/\\]?\s*$")


def _title_word(w: str) -> str:
    if w in _SPECIAL:
        return _SPECIAL[w]
    if w in _WORDS:
        return _WORDS[w]
    if any(ch.isdigit() for ch in w):
        return w
    # keep hyphenated and dotted parts readable: ARCHER-DANIELS-MIDLAND
    return re.sub(r"[A-Za-z][A-Za-z']*", lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), w)


def display_name(name: str | None) -> str:
    """Readable company name from the stored SEC name: "PFIZER INC" ->
    "Pfizer Inc", "WELLS FARGO & COMPANY/MN" -> "Wells Fargo & Company",
    "CVS HEALTH Corp" -> "CVS Health Corp". Mixed-case names are kept,
    except for all-capital words of four or more letters."""
    s = (name or "").strip()
    s = _STATE_SUFFIX.sub("", s)
    if not s:
        return ""
    words = s.split()
    has_lower = any(ch.islower() for ch in s)
    out = []
    for w in words:
        if not has_lower:
            out.append(_title_word(w))
        elif w.isupper() and len(re.sub(r"[^A-Z]", "", w)) >= 4 and w not in _SPECIAL:
            out.append(_title_word(w))
        else:
            out.append(_SPECIAL.get(w, w))
    return " ".join(out)


_SUFFIXES = re.compile(r"(,?\s+(Inc\.?|Co\.?|Corp\.?|Corporation|Company|Ltd\.?|plc|LLC|Holdings|Group Inc"
                       r"|Group|Com Inc|Com))+$")


def short_name(name: str | None) -> str:
    """Display name without the corporate suffix, for compact lists:
    "Pfizer Inc" -> "Pfizer", "Goldman Sachs Group Inc" -> "Goldman Sachs"."""
    d = display_name(name)
    s = re.sub(r"(\s+(&|and))+$", "", _SUFFIXES.sub("", d)).rstrip(",. ")
    return s or d


# ------------------------------------------------------------------ dates and numbers

def fmt_date(d: str | None) -> str:
    """"2024-03-12" -> "Mar 12, 2024"."""
    if not d:
        return ""
    y, m, dd = d[:10].split("-")
    return f"{MONTHS[int(m) - 1]} {int(dd)}, {y}"


def fmt_month(d: str | None, long: bool = False) -> str:
    """"2024-03-12" -> "Mar 2024" (or "March 2024")."""
    if not d:
        return ""
    y, m = d[:7].split("-")
    return f"{(MONTHS_LONG if long else MONTHS)[int(m) - 1]} {y}"


def num(n: int) -> str:
    return f"{n:,}"


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{num(n)} {one if n == 1 else (many or one + 's')}"


# ------------------------------------------------------------------ statuses

STATUS_LABELS = {
    "mentioned_in_latest": "Mentioned in latest filing",
    "not_in_latest": "Not in latest filing",
    "outcome_stated": "Outcome stated",
}
WENT_QUIET_LABEL = "Went quiet · checked"
STATUS_CLASS = {"mentioned_in_latest": "m", "not_in_latest": "n", "outcome_stated": "o"}


def status_label(status: str, verified_quiet: bool = False) -> str:
    """The only status wording the site uses. "Went quiet · checked" is
    reserved for entries in the verified list of went-quiet.json."""
    if verified_quiet:
        return WENT_QUIET_LABEL
    return STATUS_LABELS.get(status, "Not in latest filing" if status else "")


EVENT_LABELS = {
    "first_mention": "First mention",
    "modified": "Wording changed",
    "last_mention": "Last mention",
    "not_mentioned": "Next filing: no longer mentioned",
}

CHANGE_LABELS = {"added": "Added", "modified": "Reworded", "removed": "No longer in the text"}

SECTION_LABELS = {
    "legal_proceedings": "Legal proceedings",
    "contingencies": "Contingencies note",
    "risk_factors": "Risk factors",
}

FLAG_LABELS = {
    "late_filing_notice": "Late filing notice",
    "auditor_change": "Auditor change",
    "non_reliance": "Non-reliance on past financial statements",
    "officer_director_change": "Officer or director change",
    "material_impairment": "Material impairment",
    "delisting_notice": "Delisting or listing notice",
    "cybersecurity_incident": "Cybersecurity incident",
    "periodic_report_amendment": "Amended annual or quarterly report",
    "cover_error_correction": "Error correction box checked",
    "cover_recovery_analysis": "Recovery analysis box checked",
    "cover_icfr_attestation_absent": "No auditor attestation on internal control",
    "flag_cluster": "Several flag types within a year",
}

PLAN_LABELS = {"adopted": "Plan adopted", "terminated": "Plan terminated", "trade_under_plan": "Trade under a plan"}

MATTER_LABELS = {"investigation": "Investigation", "subpoena": "Subpoena", "litigation": "Litigation",
                 "other": "Other"}


def label(table: dict, key: str | None) -> str:
    if not key:
        return ""
    return table.get(key, key.replace("_", " ").capitalize())


# ------------------------------------------------------------------ diffs

def worddiff(old: str | None, new: str | None) -> str:
    """Word-level diff as escaped HTML: removed words in <del>, added in <ins>."""
    a, b = clean(old).split(), clean(new).split()
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            out.append(html.escape(" ".join(a[i1:i2])))
            continue
        if i2 > i1:
            out.append("<del>" + html.escape(" ".join(a[i1:i2])) + "</del>")
        if j2 > j1:
            out.append("<ins>" + html.escape(" ".join(b[j1:j2])) + "</ins>")
    return " ".join(out)


def trim_diff(old: str | None, new: str | None, context: int = 40) -> str:
    """Word diff of a long paragraph, with long unchanged runs shortened to
    ``context`` words on each side of a change."""
    a, b = clean(old).split(), clean(new).split()
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    out = []
    for k, (op, i1, i2, j1, j2) in enumerate(ops):
        if op == "equal":
            words = a[i1:i2]
            first, last = k == 0, k == len(ops) - 1
            if len(words) > 2 * context + 5 or (first and len(words) > context + 5) or (last and len(words) > context + 5):
                head = [] if first else words[:context]
                tail = [] if last else words[-context:]
                out.append(html.escape(" ".join(head)) + (" … " if head or tail else "…") + html.escape(" ".join(tail)))
            else:
                out.append(html.escape(" ".join(words)))
            continue
        if i2 > i1:
            out.append("<del>" + html.escape(" ".join(a[i1:i2])) + "</del>")
        if j2 > j1:
            out.append("<ins>" + html.escape(" ".join(b[j1:j2])) + "</ins>")
    return " ".join(x for x in out if x)
