"""Governance red-flag feed (idea 11).

Rules only, no model. A flag records that a filing of a given kind exists and
what it says; it is not an accusation. Every record carries the accession and
the sec.gov URL of the filing it came from.

Three layers:

1. ``flags_from_submissions``: SEC submissions metadata alone (form type and
   8-K item codes). Works on the whole submissions JSON, plus older pages.
2. ``enrich_flag``: when the primary document is available, parse it
   (NT 10-K/10-Q Part III narrative, 8-K Items 4.01, 4.02, 5.02, and 10-K
   cover-page inline XBRL checkboxes) and add fields to ``detail``. The record
   id does not change, so metadata-only and enriched records upsert cleanly.
3. ``cluster_flags``: a transparent count rule (see ``CLUSTER_RULE``).

Entry point for the pipeline: ``build_flags``.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Iterable

from .feeds_schema import (
    DATE_PATTERN, DocLoader, clean, excerpt, filing_url, html_to_text, ix_facts,
    iter_filings, pad_cik, parse_date, split_sentences, stable_id,
)

# --------------------------------------------------------------- vocabulary

ITEM_FLAGS = {
    "4.01": "auditor_change",
    "4.02": "non_reliance",
    "5.02": "officer_director_change",
    "2.06": "material_impairment",
    "3.01": "delisting_notice",
    "1.05": "cybersecurity_incident",
}
ITEM_TITLES = {
    "1.05": "Material Cybersecurity Incidents",
    "2.06": "Material Impairments",
    "3.01": "Notice of Delisting or Failure to Satisfy a Continued Listing Rule or Standard; Transfer of Listing",
    "4.01": "Changes in Registrant's Certifying Accountant",
    "4.02": "Non-Reliance on Previously Issued Financial Statements or a Related Audit Report or Completed Interim Review",
    "5.02": "Departure of Directors or Certain Officers; Election of Directors; Appointment of Certain Officers; Compensatory Arrangements of Certain Officers",
}
LATE_FORMS = {"NT 10-K", "NT 10-Q", "NT 10-K/A", "NT 10-Q/A"}
AMENDMENT_FORMS = {"10-K/A", "10-Q/A", "10-KT/A", "10-QT/A"}
EIGHT_K_FORMS = {"8-K", "8-K/A"}
ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "10-KT/A"}

FLAG_TYPES = (
    "late_filing_notice", "auditor_change", "non_reliance", "officer_director_change",
    "material_impairment", "delisting_notice", "cybersecurity_incident",
    "periodic_report_amendment", "cover_error_correction", "cover_recovery_analysis",
    "cover_icfr_attestation_absent", "flag_cluster",
)

CLUSTER_WINDOW_DAYS = 365
CLUSTER_MIN_TYPES = 3
CLUSTER_QUIET_DAYS = 90
CLUSTER_COUNTED_TYPES = frozenset({
    "late_filing_notice", "auditor_change", "non_reliance", "material_impairment",
    "delisting_notice", "cybersecurity_incident", "periodic_report_amendment",
    "cover_error_correction", "cover_recovery_analysis", "cover_icfr_attestation_absent",
    "officer_departure_higher_weight",
})
CLUSTER_RULE = (
    "A flag_cluster record is emitted on the date of a flag when the 365 days "
    "ending on that date (inclusive) contain flags of at least 3 distinct counted "
    "types, and no flag_cluster was emitted for the company in the previous 90 days. "
    "Counted types: late_filing_notice, auditor_change, non_reliance, material_impairment, "
    "delisting_notice, cybersecurity_incident, periodic_report_amendment, "
    "cover_error_correction, cover_recovery_analysis, cover_icfr_attestation_absent, and "
    "officer_director_change only when document parsing found a higher-weight departure "
    "(counted as officer_departure_higher_weight). Plain 5.02 filings are not counted."
)


def _flag_id(cik: str, accession: str, flag_type: str, extra: str = "") -> str:
    return stable_id("flg_", cik, accession, flag_type, extra)


def _record(cik, company_name, flag_type, row, detail, excerpt_text, extra=""):
    acc = row["accessionNumber"]
    return {
        "record_type": "flag",
        "id": _flag_id(cik, acc, flag_type, extra),
        "cik": cik,
        "company_name": company_name,
        "flag_type": flag_type,
        "date": row["filingDate"],
        "accession": acc,
        "form": row["form"],
        "url": filing_url(cik, acc, row.get("primaryDocument")),
        "detail": detail,
        "excerpt": excerpt(excerpt_text),
        "review": "rules",
    }


# --------------------------------------------------------------- layer 1

def split_items(items: str | None) -> list[str]:
    return [i.strip() for i in (items or "").split(",") if i.strip()]


def flags_from_submissions(cik, company_name: str, submissions: dict,
                           pages: Iterable[dict] | None = None) -> list[dict]:
    """Flag records from submissions metadata alone (no documents needed)."""
    cik = pad_cik(cik)
    out = []
    for row in iter_filings(submissions, pages):
        form = row["form"]
        rd = row.get("reportDate") or None
        base = {"source": "submissions", "report_date": rd, "amendment": form.endswith("/A")}
        period = rd if rd and rd != row["filingDate"] else "not stated in the submissions index"
        if form in LATE_FORMS:
            d = dict(base, notice_for=form.replace("NT ", "").replace("/A", ""))
            out.append(_record(cik, company_name, "late_filing_notice", row, d,
                               f"{form} (notification of late filing, Form 12b-25) filed "
                               f"{row['filingDate']}; period: {period}."))
        elif form in AMENDMENT_FORMS:
            out.append(_record(cik, company_name, "periodic_report_amendment", row, dict(base),
                               f"{form} filed {row['filingDate']} amending the report for period: {period}."))
        elif form in EIGHT_K_FORMS:
            items = split_items(row.get("items"))
            for item in items:
                ft = ITEM_FLAGS.get(item)
                if not ft:
                    continue
                d = dict(base, item=item, items=items)
                out.append(_record(cik, company_name, ft, row, d,
                                   f"{form} filed {row['filingDate']} reports Item {item} "
                                   f"({ITEM_TITLES[item]})."))
    return out


# --------------------------------------------------------------- 8-K sections

_ITEM_HDR = re.compile(r"(?mi)^\s*Item\s*(\d{1,2}\.\d{2})\b\.?")


def item_section(text: str, item: str) -> str | None:
    """Body text of one 8-K item, from its header to the next item header or the
    signature block."""
    hdrs = list(_ITEM_HDR.finditer(text))
    for i, m in enumerate(hdrs):
        if m.group(1) != item:
            continue
        end = hdrs[i + 1].start() if i + 1 < len(hdrs) else len(text)
        body = text[m.end():end]
        sig = re.search(r"(?m)^\s*SIGNATURES?\b", body)
        if sig:
            body = body[:sig.start()]
        # drop the item title line(s)
        body = re.sub(r"^\s*[^\n]{0,260}?(?:Officers|Accountant|Review|Report|Incidents|"
                      r"Impairments|Listing)\.?\s*\n", "", body, count=1)
        return body.strip()
    return None


# --------------------------------------------------------------- 4.01

_FIRM = re.compile(r"((?:(?:[A-Z][A-Za-z'.-]*|&),?\s+){1,6}?(?:LLP|L\.L\.P\.|LLC|PLLC|P\.C\.|P\.A\.)(?![A-Za-z]))")


def _firms(text: str) -> list[str]:
    seen = []
    for m in _FIRM.finditer(text):
        f = clean(m.group(1)).strip(" ,")
        f = re.sub(r"^(?:The|On|In|And|Of|With|From|By|That|Whereby)\s+", "", f)
        if len(f) > 4 and f not in seen:
            seen.append(f)
    return seen


def parse_item_401(section: str) -> dict:
    t = clean(section)
    low = t.lower()
    out: dict = {"firms_named": _firms(t)}
    if re.search(r"declin\w* to stand for re-?(?:election|appointment)", low):
        out["change_type"] = "declined_to_stand_for_reappointment"
    elif re.search(r"\bresign\w*", low):
        out["change_type"] = "auditor_resigned"
    elif re.search(r"\bdismiss\w*", low):
        out["change_type"] = "auditor_dismissed"
    elif re.search(r"\b(?:engag|appoint|approv)\w*", low):
        out["change_type"] = "new_auditor_engaged"
    else:
        out["change_type"] = "not_determined"
    # former / new auditor: firm closest to the relevant verb
    former = new = None
    for s in split_sentences(t):
        sl = s.lower()
        fs = _firms(s)
        if not fs:
            continue
        if former is None and re.search(r"dismiss|resign|declin|former|predecessor|notif", sl):
            former = fs[0]
        if new is None and re.search(r"engag|appoint|new independent|successor|retain", sl) \
                and not re.search(r"dismiss|resign|declin", sl):
            new = fs[0]
    out["former_auditor"] = former
    out["new_auditor"] = new
    if re.search(r"there (?:were|was|have been|has been) no (?:\(\w+\) )?disagreements?", low) or \
            re.search(r"\bno disagreements?\b", low):
        out["disagreements"] = False
    elif re.search(r"disagreements?", low):
        out["disagreements"] = True if re.search(
            r"(?:there (?:were|was) (?:a |one or more |certain )?disagreements?|"
            r"except for the disagreement)", low) else None
    else:
        out["disagreements"] = None
    mw = bool(re.search(r"material weakness", low))
    out["material_weakness_mentioned"] = mw
    if re.search(r"no (?:other )?[\"']?reportable events?", low) and not re.search(
            r"except (?:for|as)[^.]{0,200}(?:material weakness|reportable event)", low):
        out["reportable_events"] = False
    elif re.search(r"reportable events?", low):
        out["reportable_events"] = True if (mw or re.search(r"except (?:for|as)", low)) else None
    else:
        out["reportable_events"] = None
    out["adverse_or_qualified_opinion"] = (
        False if re.search(r"did not contain an adverse opinion or a disclaimer", low)
        else (True if re.search(r"(?:contained|included) an adverse opinion", low) else None))
    out["letter_from_auditor_exhibit_16"] = bool(re.search(r"exhibit\s+16", low))
    return out


# --------------------------------------------------------------- 4.02

_PERIOD = re.compile(
    r"((?:(?:fiscal|calendar)\s+)?(?:years?|quarters?|quarterly periods?|periods?|"
    r"(?:three|six|nine|twelve)\s+months?|fiscal\s+\d{4})\s+ended\s+"
    r"(?:" + DATE_PATTERN + r"|[A-Z][a-z]+ \d{1,2})(?:(?:,?\s*(?:and|,)\s*)(?:" + DATE_PATTERN +
    r"|\d{4}))*)", re.I)


def parse_item_402(section: str) -> dict:
    t = clean(section)
    low = t.lower()
    periods = []
    for m in _PERIOD.finditer(t):
        p = clean(m.group(1))
        if p not in periods:
            periods.append(p)
    years = sorted({y for y in re.findall(r"\b(20\d{2}|19\d{2})\b", " ".join(periods))})
    out = {
        "periods_affected": periods[:12],
        "years_mentioned_in_periods": years,
        "concluded_by": ("audit_committee" if "audit committee" in low else
                         "board" if re.search(r"board of directors concluded", low) else None),
        "auditor_advised_4_02b": bool(re.search(r"4\.02\(b\)|(?:advised|notified) (?:by )?(?:the company'?s? )?"
                                               r"(?:independent registered public accounting firm|auditor)", low)),
        "restatement_mentioned": bool(re.search(r"restat", low)),
        "material_weakness_mentioned": "material weakness" in low,
        "should_no_longer_be_relied_upon": bool(re.search(r"no longer be relied|should not be relied", low)),
    }
    return out


# --------------------------------------------------------------- 5.02

_DEPART = re.compile(
    r"\b(resignation|resigned|resigns|resign|retirement|retired|retires|retire|"
    r"ceased? (?:to serve|serving|to be|to hold)|will cease|cease to|"
    r"step(?:ping|ped|s)? down|no longer (?:held|holds|hold|serve|serves|be)|"
    r"(?:not|decline\w*) (?:to )?stand for re-?election|would not stand|"
    r"depart(?:ure|ed|s|ing)?|separation|terminated (?:his|her|their) employment|"
    r"(?:his|her) employment (?:with the company )?(?:was |will be )?terminated|"
    r"removed from (?:office|the board)|leave of absence)\b", re.I)
_APPOINT = re.compile(
    r"\b(appointment|appointed|appoint|appoints|(?<!re-)(?<!re)election|elected(?!\s+officers?\b)|elects|named|"
    r"promoted|promotion|hired|nominated|will join|to join)\b", re.I)
_SUCCEED = re.compile(r"\b(succeed|succeeds|succeeding|succeeded|replacing|will replace|replaces)\b", re.I)
_CONDITIONAL = re.compile(
    r"\b(in the event|if (?:he|she|the|mr|ms|his|her)|subject to (?:full |prorated )?repayment|"
    r"provided,? (?:however|that)|upon a termination|would be entitled|in connection with any|"
    r"without [\"']?cause|for [\"']?good reason|change in control|severance)\b", re.I)

_TOK = r"[A-Z][a-z]*[A-Z]?[a-z]+(?:[-'][A-Z]?[a-z]+)?"
_NAME_TOKEN = re.compile(
    r"(?:Mr|Ms|Mrs|Dr|Messrs)\.|" + _TOK + r"|[A-Z]\.|\([A-Z][a-z]+\)|\"[A-Z][a-z]+\"|"
    r"(?:II|III|IV)\b|Jr\.")
_STOP = set("""
The On In As At By For Of And Effective Company Company's Companys Board Directors Director
Chief Executive Officer Officers Financial Accounting Operating Legal President Vice Senior
Corporate Annual Meeting Committee Chair Chairman Chairwoman Secretary Treasurer General Counsel
Controller Item Items Form Report Reports Securities Exchange Commission Act Regulation Group
Corporation Inc LLC LLP Shareholders Stockholders Following Prior Previously There Her His He She
It This That Such Each Upon Pursuant Global Affairs Operations Engineering Sales Worldwide
Business Development Compliance Special Advisor Independent Contractor Agreement Plan Plans
Incentive Compensation Nominating Governance Audit Finance Public Policy Aerospace Safety Total
Rewards Interim Acting Former Attorney Office Southern District Nasdaq Exhibit Press Release
Current Proxy Statement Statements January February March April May June July August September
October November December Mr Ms Mrs Dr Messrs Also In Additionally Accordingly Since With Without
Assistant Principal Executive Strategy Technology Technologies Partner Assurance Capital
Management Human Resources People Diversity Commercial Airplanes Defense Space Security
Division Segment Unit North America International Americas Europe Asia Pacific Holdings Fellow
Under Those These After Before During While Prior Their Its Our We Your Mmes Following
Employment Arrangement Transition Equity Award Awards Units Stock Common Restricted Cash
Exchange Commission's Date Dated Signature Signatures Information Interactive Data File Cover
Page Inline XBRL Agreement Letter Offer Base Salary Bonus Target Grant Deferred Retirement
Savings Health Welfare Benefits Benefit Program Programs Standing Member Members
""".split())
_ORG_SUFFIX = re.compile(r"^\s*,?\s*(?:Corporation|Corp\.?|Inc\.?|Group|LLC|LLP|Ltd\.?|"
                         r"Company|Co\.|Holdings|Capital|Technologies|Partners|Bank|Fund|"
                         r"Airlines|Systems|International|Institute|University|Foundation)\b")

ROLE_CLASSES = [
    ("CEO", re.compile(r"chief executive officer|\bceo\b|principal executive officer", re.I)),
    ("CFO", re.compile(r"chief financial officer|\bcfo\b|principal financial officer", re.I)),
    ("CAO", re.compile(r"chief accounting officer|principal accounting officer|\bcontroller\b", re.I)),
    ("GC", re.compile(r"general counsel|chief legal officer", re.I)),
    ("COO", re.compile(r"chief operating officer|\bcoo\b", re.I)),
    ("chair", re.compile(r"\bchair(?:man|woman|person)?\b(?: of the board)?", re.I)),
    ("director", re.compile(r"\bdirector\b|member of the (?:company'?s )?board|\bthe board\b|"
                            r"board of directors", re.I)),
    ("president", re.compile(r"(?<!vice )(?<!vice-)\bpresident\b", re.I)),
    ("officer", re.compile(r"\bofficer\b|vice president|\bsvp\b|\bevp\b", re.I)),
]
HIGHER_WEIGHT_ROLES = {"CEO", "CFO", "CAO", "GC", "director"}
_ROLE_ORDER = {c: i for i, (c, _) in enumerate(ROLE_CLASSES)}


def _company_core(company_name: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", (company_name or "").lower())
    drop = {"the", "inc", "co", "corp", "corporation", "company", "ltd", "plc", "llc", "holdings",
            "group", "de", "new", "nv", "sa"}
    return [t for t in toks if t not in drop]


def _is_same_company(entity: str, company_name: str) -> bool:
    e = (entity or "").lower()
    if re.match(r"^\s*(?:the )?(?:company|registrant|corporation|board)\b", e):
        return True
    core = _company_core(company_name)
    etoks = [t for t in re.findall(r"[a-z0-9]+", e)
             if t not in {"the", "inc", "co", "corp", "corporation", "company", "ltd", "plc", "llc"}]
    if not core:
        return False
    joined = "".join(etoks)
    return joined == "".join(core) or etoks == core


def _names_in(sentence: str, company_stop: set[str]) -> list[tuple[int, int, str, bool]]:
    """Person-name candidates: (start, end, name, is_full_name)."""
    out = []
    toks = list(_NAME_TOKEN.finditer(sentence))
    i = 0
    while i < len(toks):
        t = toks[i]
        word = t.group(0)
        if word in ("Mr.", "Ms.", "Mrs.", "Dr.", "Messrs."):
            # honorific + surname (possibly multi-token: "Ms. Strader Fruit")
            j = i + 1
            parts = []
            while j < len(toks) and re.fullmatch(_TOK, toks[j].group(0)) and \
                    toks[j].group(0) not in _STOP and toks[j].group(0).lower() not in company_stop and \
                    (j == i + 1 or sentence[toks[j - 1].end():toks[j].start()] == " "):
                parts.append(toks[j])
                j += 1
            if parts and sentence[t.end():parts[0].start()].strip() == "":
                # an honorific followed by a full name ("Mr. Tom Xiao") counts as full
                out.append((t.start(), parts[-1].end(),
                            _strip_possessive(" ".join(p.group(0) for p in parts)), len(parts) >= 2))
                i = j
                continue
            i += 1
            continue
        if not re.fullmatch(_TOK, word) or word in _STOP or word.lower() in company_stop:
            i += 1
            continue
        j = i
        run = []
        while j < len(toks):
            w = toks[j].group(0)
            gap = sentence[toks[j - 1].end():toks[j].start()] if j > i else ""
            if j > i and gap not in (" ", ", ") :
                break
            if j > i and gap == ", " and w not in ("Jr.", "II", "III", "IV"):
                break
            if w in _STOP or w.lower() in company_stop:
                break
            if re.fullmatch(_TOK, w) or re.fullmatch(r"[A-Z]\.|\([A-Z][a-z]+\)|\"[A-Z][a-z]+\"", w) \
                    or (j > i and w in ("Jr.", "II", "III", "IV")):
                run.append(toks[j])
                j += 1
                continue
            break
        full_toks = [r for r in run if re.fullmatch(_TOK, r.group(0))]
        if len(full_toks) >= 2 and re.fullmatch(_TOK, run[-1].group(0)) or \
                (len(full_toks) >= 2 and run[-1].group(0) in ("Jr.", "II", "III", "IV")):
            end = run[-1].end()
            if not _ORG_SUFFIX.match(sentence[end:end + 30]):
                out.append((run[0].start(), end, _strip_possessive(sentence[run[0].start():end]), True))
            i = j
            continue
        i = max(j, i + 1)
    return out


def _strip_possessive(name: str) -> str:
    return re.sub(r"'s$", "", name)


def _surname(name: str) -> str:
    name = _strip_possessive(name)
    toks = [t for t in re.findall(r"[A-Za-z'-]+", name) if t not in ("Jr", "II", "III", "IV")]
    return toks[-1].lower() if toks else name.lower()


_ROLE_INTRO = re.compile(
    r"\b(?:as|most recently as|title of|position of|position as|role of|roles of|serve as|serving as|"
    r"to be|from (?:his|her|their) (?:position|role) as)\s+(?:the |a |an |its |our |"
    r"the Company's |acting |interim )*")
_ROLE_END = re.compile(
    r",\s+(?:effective|succeeding|replacing|to |and (?:will|has|is|was)|who|where|which|"
    r"a role|following|with|in |at |since|until|when)|\.(?:\s|$)|;|\(|\s+effective\b|"
    r"\s+to serve\b|\s+until\b|\s+at which|\s+and as\b|\s+since\b|\s+from\s|"
    r"\s+(?:on|for|in|at|with|after|before|upon|beginning)\s|\s+and (?:will|has|is|was)\b|"
    r",\s+(?:and )?(?:a|an|the)\s+[a-z]|,\s+and\s+[a-z]")
_ORG_WORDS = re.compile(r"\b(?:Group|Corporation|Corp\.?|Inc\.?|LLC|LLP|Ltd\.?|Company|Co\.|"
                        r"Holdings|Capital|Technologies|Partners|Bank|Fund|Airlines|Systems|"
                        r"Institute|University|Foundation|plc|N\.V\.|S\.A\.|AG|SE)\b")


def _role_after(sentence: str, pos: int, company_name: str) -> tuple[str | None, str | None, bool]:
    """(role_class, role_text, external) from a role phrase starting near ``pos``.

    ``external`` is True when the role is "... of <Organisation>" and the
    organisation is not the filer (for example a new hire's previous employer).
    """
    window = sentence[pos:pos + 320]
    for m in _ROLE_INTRO.finditer(window):
        if m.start() > 200:
            break
        res = _role_chunk(window[m.end():], company_name)
        if res[0] is not None:
            return res
    return None, None, False


def _role_chunk(rest: str, company_name: str) -> tuple[str | None, str | None, bool]:
    e = _ROLE_END.search(rest)
    chunk = rest[: e.start()] if e else rest[:160]
    chunk = re.sub(r"^(?:the )?Company'?s\s+", "", clean(chunk).strip(" ,"))
    cls = _role_class(chunk)
    if cls is None:
        return None, None, False
    external = False
    om = re.search(r"\bof\s+((?:the\s+|The\s+)?[A-Z][\w&.'\-]*(?:[ ,]+(?:&\s+)?[A-Z][\w&.'\-]*){0,6})\s*$",
                   chunk)
    if om:
        ent = om.group(1)
        if not _is_same_company(ent, company_name) and not re.match(r"(?:the )?Board", ent, re.I) \
                and _ORG_WORDS.search(ent):
            external = True
    return cls, chunk, external


def _role_class(text: str | None) -> str | None:
    if not text:
        return None
    for cls, rx in ROLE_CLASSES:
        if rx.search(text):
            return cls
    return None


def _effective_date(sentence: str) -> str | None:
    m = re.search(r"\beffective(?: as of| on|,)?\s+(" + DATE_PATTERN + r"|immediately)", sentence, re.I)
    if m:
        return "immediately" if m.group(1).lower() == "immediately" else parse_date(m.group(1))
    m = re.search(r"\b(?:will retire|retire|conclude|resign|depart|step down|cease[sd]?|end)\w*"
                  r"(?: [a-z ]{0,40})? (?:on|as of) (" + DATE_PATTERN + r")", sentence, re.I)
    if m:
        return parse_date(m.group(1))
    m = re.search(r"\bretire\w*(?: from the Company)? in (\d{4})\b", sentence, re.I)
    if m:
        return m.group(1)
    m = re.search(r"\bas of the (?:conclusion|close|end|date) of (?:the )?([^,.;]{0,80})", sentence, re.I)
    if m:
        return clean(m.group(0))
    return None


_REASON_PATTERNS = [
    (re.compile(r"\bretir", re.I), "retirement"),
    (re.compile(r"personal reasons|family reasons|health reasons|health", re.I), "personal_or_health"),
    (re.compile(r"pursue (?:other|another|an?) (?:\w+ )?(?:opportunit|role|position)", re.I),
     "other_opportunity"),
    (re.compile(r"for cause", re.I), "for_cause"),
    (re.compile(r"change in (?:her|his|their) (?:principal )?(?:employment|occupation)", re.I),
     "change_in_principal_employment"),
    (re.compile(r"indict|charged|investigation", re.I), "legal_matter_mentioned"),
]
_NO_DISAGREE = re.compile(r"not (?:the )?(?:due to|the result of|a result of|because of|"
                          r"related to|in connection with) (?:any |a )?disagreements?", re.I)


def _dt_or_none(d: str | None) -> str | None:
    return d if d and re.match(r"\d{4}-\d{2}-\d{2}$", d) else None


def parse_item_502(section: str, company_name: str = "") -> dict:
    """People events in an Item 5.02 section.

    Each event: person, change (departure | departure_from_role | appointment),
    role (text), role_class (CEO|CFO|CAO|GC|COO|chair|director|president|officer),
    effective_date, reason_tags, no_disagreement_stated, higher_weight.
    """
    company_stop = set(_company_core(company_name))
    sentences = split_sentences(section)
    events: dict[tuple, dict] = {}
    fullnames: dict[str, str] = {}  # surname -> full name
    order: list[tuple] = []

    def resolve(name: str, full: bool) -> str:
        sn = _surname(name)
        if full:
            fullnames.setdefault(sn, name)
            return name
        return fullnames.get(sn, name)

    for s in sentences:
        names = _names_in(s, company_stop)
        for (_a, _b, nm, full) in names:
            if full:
                fullnames.setdefault(_surname(nm), nm)
        if not names:
            continue
        cond = bool(_CONDITIONAL.search(s))
        found: list[tuple[str, int, int, str]] = []  # (change, verb_start, verb_end, mode)
        for m in _DEPART.finditer(s):
            if cond:
                break
            found.append(("departure", m.start(), m.end(), m.group(1).lower()))
        for m in _APPOINT.finditer(s):
            found.append(("appointment", m.start(), m.end(), m.group(1).lower()))
        for m in _SUCCEED.finditer(s):
            found.append(("succeed", m.start(), m.end(), m.group(1).lower()))
        found.sort(key=lambda x: x[1])
        sentence_events = []
        for change, vs, ve, verb in found:
            after = [n for n in names if n[0] >= ve and n[0] - ve <= 45]
            before = [n for n in names if n[1] <= vs]
            noun_of = re.match(r"\s+(?:of|by)\s", s[ve:ve + 5])
            passive = re.search(r"\b(?:was|were|has been|have been|will be|is|be|being|been)\s+$",
                                s[max(0, vs - 15):vs])
            targets = []
            if change == "succeed":
                after = [n for n in after if s[ve:n[0]].strip() == ""]
                if after:
                    targets.append(("departure_from_role", after[0]))
                if before and verb in ("succeed", "succeeds", "will replace"):
                    targets.append(("appointment", before[-1]))
            elif change == "appointment":
                if after and not passive and (noun_of or verb not in ("election", "appointment")):
                    targets.append(("appointment", after[0]))
                elif before:
                    targets.append(("appointment", before[-1]))
            else:
                if noun_of and after:
                    targets.append(("departure", after[0]))
                elif before:
                    targets.append(("departure", before[-1]))
                elif after:
                    targets.append(("departure", after[0]))
            for ch, (ns, ne, nm, full) in targets:
                if ch == "departure" and re.search(r"no longer (?:held|holds|hold)|cease\w* to be|will cease to be", s[vs:ve + 10]):
                    ch = "departure_from_role"
                person = resolve(nm, full)
                # role: text after the verb for departures/appointments of the object,
                # else text after the person mention
                rc, rt, external = _role_after(s, ve if (ch != "appointment" or ns >= ve) else ne,
                                               company_name)
                if rc is None:
                    rc, rt, external = _role_after(s, ne, company_name)
                if rc is None:
                    appos = re.match(r",\s*(?:the Company'?s |our |its |a |an |the )?(?:current )?([^,]{3,120})[,.]",
                                     s[ne:])
                    if appos and not re.match(r"(?:former|age\b|\d)", appos.group(1)):
                        rc, rt = _role_class(appos.group(1)), clean(appos.group(1))
                if re.match(r"\s*(?:in )?(?:that|this|such) (?:role|position|capacity)", s[ve:ve + 30]) \
                        and sentence_events:
                    rc, rt = sentence_events[-1]["role_class"], sentence_events[-1]["role"]
                if rc is None and re.search(r"stand for re-?election|from the board", s[vs:ve + 40], re.I):
                    rc, rt = "director", "director (not standing for re-election)" if "stand" in s[vs:ve + 10] else "director"
                if external:
                    continue
                if verb in ("separation",) and re.search(r"\bwith\s+(?!the Company)[A-Z]", s[ve:ve + 40]):
                    continue
                ev = {"person": person, "change": ch, "role": rt, "role_class": rc,
                      "effective_date": _effective_date(s), "sentence": excerpt(s, 300)}
                sentence_events.append(ev)
        for ev in sentence_events:
            key = (_surname(ev["person"]), "appointment" if ev["change"] == "appointment" else "departure")
            if key not in events:
                events[key] = ev
                order.append(key)
            else:
                old = events[key]
                for k in ("role", "role_class", "effective_date"):
                    if not old.get(k) and ev.get(k):
                        old[k] = ev[k]
                if old["role_class"] and ev["role_class"] and \
                        _ROLE_ORDER.get(ev["role_class"], 99) < _ROLE_ORDER.get(old["role_class"], 99):
                    old["role_class"], old["role"] = ev["role_class"], ev["role"]
                if old["change"] == "departure_from_role" and ev["change"] == "departure":
                    old["change"] = "departure"
                if len(fullnames.get(_surname(ev["person"]), "")) > len(old["person"]):
                    old["person"] = fullnames[_surname(ev["person"])]

    # reasons and disagreement statements: any sentence mentioning the surname
    for key in order:
        ev = events[key]
        sn = key[0]
        ev["person"] = fullnames.get(sn, ev["person"])
        tags = []
        nd = False
        if ev["change"] != "appointment":
            rel = []
            for i, s in enumerate(sentences):
                if re.search(r"\b" + re.escape(sn) + r"\b", s, re.I):
                    rel.append(s)
                    if i + 1 < len(sentences) and re.match(
                            r"(?:The|This|Such|Her|His|Their) (?:decision|resignation|retirement|departure|"
                            r"service|term)", sentences[i + 1]):
                        rel.append(sentences[i + 1])
            if not ev.get("effective_date"):
                for s in rel:
                    d = _effective_date(s)
                    if d:
                        ev["effective_date"] = d
                        break
            for s in rel:
                if _NO_DISAGREE.search(s):
                    nd = True
                for rx, tag in _REASON_PATTERNS:
                    if rx.search(s) and tag not in tags:
                        tags.append(tag)
        ev["reason_tags"] = tags
        ev["no_disagreement_stated"] = nd
        ev["higher_weight"] = ev["change"] in ("departure", "departure_from_role") and \
            ev.get("role_class") in HIGHER_WEIGHT_ROLES
    evs = [events[k] for k in order]
    comp_only = not evs and bool(re.search(r"compensat|plan|award|salary|bonus|agreement", section, re.I))
    return {
        "events": evs,
        "departures": sum(1 for e in evs if e["change"] != "appointment"),
        "appointments": sum(1 for e in evs if e["change"] == "appointment"),
        "higher_weight": any(e["higher_weight"] for e in evs),
        "compensatory_arrangement_only": comp_only,
    }


# --------------------------------------------------------------- NT 10-K / 10-Q

def parse_nt(doc: bytes | str) -> dict:
    text = html_to_text(doc)
    period = None
    m = re.search(r"For (?:the )?Period Ended:?\s*(" + DATE_PATTERN + ")", text, re.I)
    if m:
        period = parse_date(m.group(1))
    narrative = ""
    m = re.search(r"(?m)^\s*PART\s+III\b[^\n]*\n(.*?)(?=^\s*PART\s+IV\b|\Z)", text, re.S)
    if not m:
        m = re.search(r"(?mi)^\s*PART\s+III\b[^\n]*\n(.*?)(?=^\s*PART\s+IV\b|\Z)", text, re.S)
    if m:
        narrative = m.group(1)
        narrative = re.sub(r"^\s*State below in reasonable detail.*?(?:prescribed time period|"
                           r"could not be filed[^.]*)\.\s*", "", narrative, flags=re.S | re.I)
        narrative = clean(narrative)
    low = narrative.lower()
    sents = split_sentences(narrative)
    informative = [x for x in sents if not re.search(
        r"\b(?:is|are|was|has been|have been) unable to (?:timely )?file\b|could not be filed", x, re.I)]
    narrative_excerpt = excerpt(" ".join(informative or sents), 300)
    tags = []
    for tag, rx in [
        ("investigation", r"investigat"),
        ("special_committee_or_review", r"special committee|independent review|internal review"),
        ("material_weakness", r"material weakness"),
        ("restatement_or_error_correction", r"restat|error correction|correction of (?:an )?errors?|"
                                            r"immaterial errors?"),
        ("auditor_matter", r"resign\w* as (?:the company'?s )?(?:independent|auditor)|former firm|"
                           r"successor firm|new independent registered|engage\w* (?:a )?new auditor|"
                           r"auditor resign"),
        ("listing_exchange_mentioned", r"nasdaq|new york stock exchange|nyse|listing rule"),
        ("acquisition_or_transaction", r"acquisition|merger|divestiture"),
        ("system_or_staffing", r"(?:erp|system) (?:implementation|conversion)|staffing|personnel"),
    ]:
        if re.search(rx, low):
            tags.append(tag)
    exp = None
    m = re.search(r"(?:expects?|anticipates?|intends?) to file[^.]{0,120}?(?:by|on or before|no later than|"
                  r"within)\s+(" + DATE_PATTERN + ")", narrative, re.I)
    if m:
        exp = parse_date(m.group(1))
    within_ext = bool(re.search(r"within the (?:extension|fifteen|five)[- ](?:calendar[- ]day )?(?:period|days)|"
                                r"fifteen calendar days|five calendar days", low))
    sig = None
    m = re.search(r"significant change in results of operations.*?\?\s*([^\n]{0,40})", text, re.S | re.I)
    if m:
        ans = m.group(1)
        if re.search(r"[☒☑xXþ]\s*Yes", ans):
            sig = True
        elif re.search(r"[☒☑xXþ]\s*No", ans):
            sig = False
    return {
        "period_ended": period,
        "narrative_excerpt": narrative_excerpt,
        "narrative_chars": len(narrative),
        "reason_tags": tags,
        "expected_filing_date": exp,
        "within_extension_period_stated": within_ext,
        "significant_change_in_results_anticipated": sig,
    }


# --------------------------------------------------------------- cover page

COVER_TAGS = ("dei:IcfrAuditorAttestationFlag", "dei:DocumentFinStmtErrorCorrectionFlag",
              "dei:DocumentFinStmtRestatementRecoveryAnalysisFlag", "dei:EntityFilerCategory",
              "dei:DocumentType", "dei:AmendmentFlag", "dei:DocumentPeriodEndDate")


def parse_cover(doc: bytes | str) -> dict:
    """Cover-page dei facts (first, undimensioned occurrence of each)."""
    out: dict = {}
    for f in ix_facts(doc, prefixes=("dei:",)):
        if f["name"] in COVER_TAGS and f["name"] not in out and not f["dims"]:
            out[f["name"]] = {"value": f["value"], "text": f["text"], "format": f["format"]}
    return out


def cover_flags(cik, company_name, row, doc) -> list[dict]:
    cik = pad_cik(cik)
    cov = parse_cover(doc)
    found = {k.split(":")[1]: v["value"] for k, v in cov.items()}
    base = {"source": "document", "cover_facts": found,
            "filer_category": found.get("EntityFilerCategory")}
    out = []
    if found.get("DocumentFinStmtErrorCorrectionFlag") is True:
        out.append(_record(cik, company_name, "cover_error_correction", row, dict(base),
                           f"{row['form']} cover page: the box indicating that the financial statements "
                           f"reflect correction of an error to previously issued financial statements is checked."))
    if found.get("DocumentFinStmtRestatementRecoveryAnalysisFlag") is True:
        out.append(_record(cik, company_name, "cover_recovery_analysis", row, dict(base),
                           f"{row['form']} cover page: the box indicating that error corrections are "
                           f"restatements requiring a recovery analysis of incentive-based compensation "
                           f"(Rule 10D-1) is checked."))
    if found.get("IcfrAuditorAttestationFlag") is False:
        out.append(_record(cik, company_name, "cover_icfr_attestation_absent", row, dict(base),
                           f"{row['form']} cover page: the box for an auditor attestation report on internal "
                           f"control over financial reporting is not checked (filer category: "
                           f"{found.get('EntityFilerCategory') or 'not tagged'}). Non-accelerated filers "
                           f"are not required to include one."))
    return out


# --------------------------------------------------------------- layer 2

def enrich_flag(flag: dict, doc: bytes | str, company_name: str = "") -> dict:
    """Add parsed document fields to a submissions-level flag (same id)."""
    ft = flag["flag_type"]
    detail = dict(flag["detail"])
    text_excerpt = None
    try:
        if ft == "late_filing_notice":
            p = parse_nt(doc)
            detail.update(p)
            text_excerpt = p["narrative_excerpt"]
        elif ft in ("auditor_change", "non_reliance", "officer_director_change"):
            item = detail.get("item")
            text = html_to_text(doc)
            sec = item_section(text, item)
            if sec is None:
                detail["parse_status"] = "item_section_not_found"
            else:
                if ft == "auditor_change":
                    detail.update(parse_item_401(sec))
                elif ft == "non_reliance":
                    detail.update(parse_item_402(sec))
                else:
                    p = parse_item_502(sec, company_name or flag.get("company_name") or "")
                    detail.update(p)
                    if p["events"]:
                        lead = next((e for e in p["events"] if e["higher_weight"]), None) or \
                            next((e for e in p["events"] if e["change"] != "appointment"), None) or \
                            p["events"][0]
                        text_excerpt = lead["sentence"]
                    detail["weight"] = "higher" if p["higher_weight"] else "normal"
                text_excerpt = text_excerpt or excerpt(sec)
                detail["parse_status"] = "parsed"
        else:
            return flag
    except Exception as exc:  # parsing must never stop the feed
        detail["parse_status"] = f"error: {type(exc).__name__}"
    detail["source"] = "submissions+document"
    out = dict(flag, detail=detail)
    if text_excerpt:
        out["excerpt"] = excerpt(text_excerpt)
    return out


# --------------------------------------------------------------- layer 3

def _counted_type(f: dict) -> str | None:
    ft = f["flag_type"]
    if ft == "officer_director_change":
        return "officer_departure_higher_weight" if f["detail"].get("higher_weight") else None
    return ft if ft in CLUSTER_COUNTED_TYPES else None


def cluster_flags(flags: list[dict]) -> list[dict]:
    """Apply CLUSTER_RULE per company. Returns new flag_cluster records."""
    by_cik: dict[str, list[dict]] = {}
    for f in flags:
        if f["flag_type"] != "flag_cluster":
            by_cik.setdefault(f["cik"], []).append(f)
    out = []
    for cik, fl in sorted(by_cik.items()):
        fl = sorted(fl, key=lambda f: (f["date"], f["accession"], f["id"]))
        last_emit = None
        for i, f in enumerate(fl):
            if _counted_type(f) is None:
                continue
            d = _dt.date.fromisoformat(f["date"])
            if last_emit and (d - last_emit).days < CLUSTER_QUIET_DAYS:
                continue
            start = d - _dt.timedelta(days=CLUSTER_WINDOW_DAYS - 1)
            window = [g for g in fl[: i + 1] if _counted_type(g) and
                      start <= _dt.date.fromisoformat(g["date"]) <= d]
            types = sorted({_counted_type(g) for g in window})
            if len(types) < CLUSTER_MIN_TYPES:
                continue
            last_emit = d
            row = {"accessionNumber": f["accession"], "filingDate": f["date"], "form": f["form"],
                   "primaryDocument": None}
            rec = _record(cik, f["company_name"], "flag_cluster", row, {
                "source": "rule",
                "rule": CLUSTER_RULE,
                "window_start": start.isoformat(), "window_end": d.isoformat(),
                "distinct_types": types,
                "flag_ids": [g["id"] for g in window],
                "accessions": sorted({g["accession"] for g in window}),
            }, f"{len(types)} distinct flag types between {start.isoformat()} and {d.isoformat()}: "
               f"{', '.join(types)}.", extra="cluster")
            rec["url"] = f["url"]
            out.append(rec)
    return out


# --------------------------------------------------------------- entry point

def build_flags(cik, company_name: str, submissions: dict,
                load_document: DocLoader | None = None,
                pages: Iterable[dict] | None = None,
                parse_since: str | None = None) -> list[dict]:
    """All flag records for one company.

    ``load_document(accession)`` returns the raw primary document or None.
    Documents are requested only for flags that have a parser (NT notices,
    8-K Items 4.01/4.02/5.02) and for 10-K/10-K/A cover pages, and only for
    filings dated on or after ``parse_since`` when given.
    """
    cik = pad_cik(cik)
    pages = list(pages or [])
    flags = flags_from_submissions(cik, company_name, submissions, pages)
    if load_document is not None:
        cache: dict[str, object] = {}

        def get(acc):
            if acc not in cache:
                try:
                    cache[acc] = load_document(acc)
                except Exception:
                    cache[acc] = None
            return cache[acc]

        enriched = []
        for f in flags:
            if (parse_since and f["date"] < parse_since) or f["flag_type"] not in (
                    "late_filing_notice", "auditor_change", "non_reliance", "officer_director_change"):
                enriched.append(f)
                continue
            doc = get(f["accession"])
            enriched.append(enrich_flag(f, doc, company_name) if doc else f)
        flags = enriched
        for row in iter_filings(submissions, pages):
            if row["form"] not in ANNUAL_FORMS:
                continue
            if parse_since and row["filingDate"] < parse_since:
                continue
            doc = get(row["accessionNumber"])
            if doc:
                flags.extend(cover_flags(cik, company_name, row, doc))
    flags.extend(cluster_flags(flags))
    return sorted(flags, key=lambda f: (f["date"], f["accession"], f["flag_type"], f["id"]))
