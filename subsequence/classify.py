"""Rules-only triage of change events. No model calls at runtime.

``classify_change`` returns tags, extracted entities and a materiality score
in [0, 1]. Review is always ``"rules"`` here; batch model labels are merged
later (see :mod:`subsequence.labels`).
"""

from __future__ import annotations

import difflib
import re

from .textutil import clean_text

# ------------------------------------------------------------------ agencies
# (canonical short name, regex). Order matters only for display.
AGENCIES: list[tuple[str, str]] = [
    ("DOJ", r"\bDepartment\s+of\s+Justice\b|\bDOJ\b|\bJustice\s+Department\b|\bU\.?S\.?\s+Attorney(?:'s|s)?\s+Offices?\b|\bUnited\s+States\s+Attorney(?:'s|s)?\s+Offices?\b|\bAntitrust\s+Division\b|\bgrand\s+jury\b"),
    ("SEC", r"\bSecurities\s+and\s+Exchange\s+Commission\b|\bSEC\b(?!\s+filings?)"),
    ("FTC", r"\bFederal\s+Trade\s+Commission\b|\bFTC\b"),
    ("CFPB", r"\bConsumer\s+Financial\s+Protection\s+Bureau\b|\bCFPB\b"),
    ("CFTC", r"\bCommodity\s+Futures\s+Trading\s+Commission\b|\bCFTC\b"),
    ("State AG", r"\b(?:State\s+)?Attorneys?\s+General\b|\battorneys?\s+general\s+of\b|\bAG(?:'s)?\s+Office\b"),
    ("FAA", r"\bFederal\s+Aviation\s+Administration\b|\bFAA\b"),
    ("NTSB", r"\bNational\s+Transportation\s+Safety\s+Board\b|\bNTSB\b"),
    ("NHTSA", r"\bNational\s+Highway\s+Traffic\s+Safety\s+Administration\b|\bNHTSA\b"),
    ("EPA", r"\bEnvironmental\s+Protection\s+Agency\b|\bEPA\b"),
    ("FDA", r"\bFood\s+and\s+Drug\s+Administration\b|\bFDA\b"),
    ("HHS-OIG", r"\bOffice\s+of\s+(?:the\s+)?Inspector\s+General\b|\bOIG\b|\bInspector\s+General\b"),
    ("HHS", r"\bDepartment\s+of\s+Health\s+and\s+Human\s+Services\b|\bHHS\b"),
    ("CMS", r"\bCenters\s+for\s+Medicare\s+(?:&|and)\s+Medicaid\s+Services\b|\bCMS\b"),
    ("DoD", r"\bDepartment\s+of\s+Defense\b|\bDoD\b|\bDefense\s+Contract\s+Audit\s+Agency\b|\bDCAA\b"),
    ("Commerce/BIS", r"\bDepartment\s+of\s+Commerce\b|\bBureau\s+of\s+Industry\s+and\s+Security\b|\bBIS\b"),
    ("State Dept", r"\bDepartment\s+of\s+State\b|\bState\s+Department\b|\bDDTC\b|\bDirectorate\s+of\s+Defense\s+Trade\s+Controls\b"),
    ("Treasury/OFAC", r"\bOffice\s+of\s+Foreign\s+Assets\s+Control\b|\bOFAC\b|\bDepartment\s+of\s+(?:the\s+)?Treasury\b|\bFinCEN\b"),
    ("IRS", r"\bInternal\s+Revenue\s+Service\b|\bIRS\b"),
    ("OCC", r"\bOffice\s+of\s+the\s+Comptroller\s+of\s+the\s+Currency\b|\bOCC\b"),
    ("Federal Reserve", r"\bFederal\s+Reserve\b|\bFRB\b"),
    ("FDIC", r"\bFederal\s+Deposit\s+Insurance\s+Corporation\b|\bFDIC\b"),
    ("FINRA", r"\bFINRA\b|\bFinancial\s+Industry\s+Regulatory\s+Authority\b"),
    ("DOL", r"\bDepartment\s+of\s+Labor\b|\bDOL\b"),
    ("EEOC", r"\bEqual\s+Employment\s+Opportunity\s+Commission\b|\bEEOC\b"),
    ("NLRB", r"\bNational\s+Labor\s+Relations\s+Board\b|\bNLRB\b"),
    ("DEA", r"\bDrug\s+Enforcement\s+Administration\b|\bDEA\b"),
    ("FCC", r"\bFederal\s+Communications\s+Commission\b|\bFCC\b"),
    ("FERC", r"\bFederal\s+Energy\s+Regulatory\s+Commission\b|\bFERC\b"),
    ("USDA", r"\bDepartment\s+of\s+Agriculture\b|\bUSDA\b"),
    ("European Commission", r"\bEuropean\s+Commission\b|\bEC\b(?=\s+(?:opened|issued|fined|investigation))"),
    ("ACCC", r"\bAustralian\s+Competition\s+and\s+Consumer\s+Commission\b|\bACCC\b"),
    ("JFTC", r"\bJapan(?:ese)?\s+Fair\s+Trade\s+Commission\b|\bJFTC\b"),
    ("KFTC", r"\bKorea(?:n)?\s+Fair\s+Trade\s+Commission\b|\bKFTC\b"),
    ("CCI", r"\bCompetition\s+Commission\s+of\s+India\b"),
    ("UK CMA", r"\bCompetition\s+and\s+Markets\s+Authority\b|\bCMA\b"),
    ("UK FCA", r"\bFinancial\s+Conduct\s+Authority\b|\bFCA\b"),
    ("USITC", r"\b(?:U\.?S\.?\s+|United\s+States\s+)?International\s+Trade\s+Commission\b|\bU\.?S\.?ITC\b"),
    ("Congress", r"\b(?:Senate|House)\s+(?:Committee|Subcommittee|Permanent\s+Subcommittee)\b|\bcongressional\s+(?:committee|inquiry|investigation)\b"),
]
_AGENCY_RES = [(n, re.compile(p)) for n, p in AGENCIES]

# Inquiry nouns / verbs: what makes a paragraph a government inquiry.
INQUIRY_RE = re.compile(
    r"\bsubpoena(?:s|ed)?\b|\bcivil\s+investigative\s+demands?\b|\bCIDs?\b|\bWells\s+notices?\b"
    r"|\binvestigat(?:ion|ions|ing|ed|e)\b|\binquir(?:y|ies)\b|\brequests?\s+for\s+(?:information|documents|production)\b"
    r"|\b(?:voluntary\s+)?(?:document|information)\s+requests?\b|\bgrand\s+jury\b|\bexamination\s+by\b"
    r"|\breview\s+by\s+the\b|\bdemand\s+letters?\b|\bsought\s+information\b|\bseeking\s+(?:information|documents)\b",
    re.I)
GOV_WORD_RE = re.compile(
    r"\bgovernment(?:al)?\b|\bregulator(?:s|y)?\b|\bauthorit(?:y|ies)\b|\bagenc(?:y|ies)\b|\bprosecutors?\b|\bcommission\b",
    re.I)
GENERIC_RE = re.compile(
    r"\bfrom\s+time\s+to\s+time\b|\bin\s+the\s+ordinary\s+course\b|\broutinely\b|\bvarious\b|\bnumber\s+of\b"
    r"|\bmay\s+(?:become|be)\s+subject\b|\bcould\s+result\b|\bsuch\s+as\b|\bincluding\s+those\b",
    re.I)

CAPTION_RE = re.compile(
    r"\b((?:In\s+re:?\s+[A-Z][\w.&'\-]*(?:\s+[A-Z0-9][\w.&'\-]*){0,6})"
    r"|(?:[A-Z][\w.&'\-]*(?:,?\s+(?:[A-Z][\w.&'\-]*|of|the|and|&)){0,7}\s+v(?:s)?\.\s+[A-Z][\w.&'\-]*(?:,?\s+(?:[A-Z][\w.&'\-]*|of|the|and|&|et\s+al\.)){0,7}))")
CASE_NO_RE = re.compile(
    r"\b(?:No\.|Nos\.|Case\s+No\.|Civil\s+Action\s+No\.|Docket\s+No\.)\s*(\d{1,2}:\d{2}-[a-z]{2}-\d{3,6}(?:-[A-Z]{1,4})*|[\w:\-]*\d[\w:\-]*)",
    re.I)
COURT_RE = re.compile(
    r"\b(?:U\.S\.\s+|United\s+States\s+)?(?:District|Bankruptcy|Superior|Supreme|Circuit|Chancery|Appellate|Federal|Tax)\s+Court\b"
    r"|\bCourt\s+of\s+(?:Appeals|Chancery|Federal\s+Claims|Justice|Common\s+Pleas)\b|\bCircuit\s+Court\b|\bCourt\s+for\s+the\b"
    r"|\b(?:Eastern|Western|Northern|Southern|Central|Middle)\s+District\s+of\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?"
    r"|\bDistrict\s+of\s+(?:Columbia|Delaware|New\s+Jersey|Massachusetts|Minnesota|Maryland|Oregon|Colorado|Arizona)\b"
    r"|\barbitra(?:tion|l\s+tribunal)\b",
    re.I)
LITIGATION_RE = re.compile(
    r"\b(?:class\s+action|lawsuits?|complaints?\s+(?:was|were)\s+filed|filed\s+(?:a\s+)?(?:complaint|suit|lawsuit|petition)"
    r"|plaintiffs?|defendants?|derivative\s+(?:action|lawsuit|complaint)|putative|litigation|verdict|jury|appeal(?:ed|s)?)\b",
    re.I)
AMOUNT_RE = re.compile(
    r"(?:US)?\$\s?\d[\d,]*(?:\.\d+)?(?:\s*(?:million|billion|thousand|trillion|[mb]n?)\b)?"
    r"|\b\d[\d,]*(?:\.\d+)?\s*(?:million|billion)\s+(?:dollars|euros?|pounds)\b",
    re.I)
SETTLEMENT_RE = re.compile(
    r"\bsettle(?:d|s|ment|ments)?\b|\bagreed\s+to\s+pay\b|\bconsent\s+(?:decree|order|judgment)\b"
    r"|\bplea\s+agreement\b|\bpleaded\s+guilty\b|\bguilty\s+plea\b|\b(?:deferred|non)-?\s?prosecution\s+agreement\b"
    r"|\bDPA\b|\bcease[\s-]and[\s-]desist\b",
    re.I)
OUTCOME_RE = re.compile(
    r"\bdismiss(?:ed|al)\b|\bresolv(?:ed|ution\s+of)\b|\breached\s+(?:a\s+)?(?:comprehensive\s+|final\s+|global\s+)?resolution\b|\bconclud(?:ed|es)\s+(?:its|their|the)\s+(?:investigation|inquiry|review)\b"
    r"|\b(?:has|had|have)\s+(?:closed|concluded|ended|terminated)\s+(?:its|their|the)\b|\bclosed\s+(?:its|their|the)\s+(?:investigation|inquiry|matter)\b"
    r"|\bdeclined\s+to\s+(?:pursue|intervene|prosecute|take|bring)\b|\bno\s+(?:further\s+)?(?:enforcement\s+)?action\b"
    r"|\bnot\s+(?:to\s+)?(?:recommend|intend\s+to\s+recommend|pursue)\b|\bdoes\s+not\s+intend\s+to\s+recommend\b"
    r"|\bwithdr(?:ew|awn)\b|\bterminat(?:ed|ion\s+of)\s+(?:the|its)\s+(?:investigation|inquiry)\b|\bacquit(?:ted|tal)\b"
    r"|\bjudgment\s+(?:was\s+)?entered\b|\bfinal\s+approval\b|\bvacated\b|\bwith\s+prejudice\b|\bno\s+longer\s+(?:pending|subject)\b",
    re.I)

DATE_RE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+(?:\d{1,2},\s+)?\d{4}\b"
    r"|\b(?:first|second|third|fourth)\s+quarter\s+of\s+(?:fiscal\s+)?\d{4}\b|\b(?:19|20)\d{2}\b",
    re.I)
NUM_RE = re.compile(r"\d")


def agencies(text: str) -> list[str]:
    return [n for n, r in _AGENCY_RES if r.search(text)]


def amounts(text: str) -> list[str]:
    out = []
    for m in AMOUNT_RE.finditer(text):
        a = re.sub(r"\s+", " ", m.group(0).strip())
        if a not in out:
            out.append(a)
    return out


def captions(text: str) -> list[str]:
    out = []
    for m in CAPTION_RE.finditer(text):
        c = m.group(1).strip(" ,.")
        if len(c) < 8 or c in out:
            continue
        out.append(c)
    return out[:10]


def case_numbers(text: str) -> list[str]:
    out = []
    for m in CASE_NO_RE.finditer(text):
        n = m.group(1).strip(".,;)")
        if len(n) >= 4 and n not in out and not re.fullmatch(r"\d{1,3}", n):
            out.append(n)
    return out[:10]


def courts(text: str) -> list[str]:
    out = []
    for m in COURT_RE.finditer(text):
        c = re.sub(r"\s+", " ", m.group(0).strip())
        if c.lower() not in [x.lower() for x in out]:
            out.append(c)
    return out[:5]


_AGENCY_ANY = "|".join(f"(?:{p})" for _n, p in AGENCIES)
_AGENCY_NEAR_INQUIRY = re.compile(
    rf"(?:{INQUIRY_RE.pattern})[^.;]{{0,60}}?(?:{_AGENCY_ANY})|(?:{_AGENCY_ANY})(?:'s)?[^.;]{{0,40}}?(?:{INQUIRY_RE.pattern})",
    re.I)


def is_government_inquiry(text: str) -> bool:
    if not INQUIRY_RE.search(text):
        return False
    return bool(agencies(text)) or bool(GOV_WORD_RE.search(text))


def specificity(text: str) -> float:
    """0-1: how much a government-inquiry paragraph reads like a specific matter
    rather than generic boilerplate."""
    s = 0.0
    ags = agencies(text)
    if ags:
        s += 0.4
    elif GOV_WORD_RE.search(text):
        s += 0.2
    if ags and _AGENCY_NEAR_INQUIRY.search(text):
        s += 0.15  # "investigation by the SEC", "DOJ subpoena", "requests from the Department of Justice"
    if re.search(r"\b(?:relating|related|regarding|concerning|into|following)\s+(?:to\s+)?(?:the\s+)?"
                 r"(?:[A-Z][a-z]+|\d{3,})", text):
        s += 0.15  # a named subject: "relating to the 737-9 door plug accident"
    if re.search(r"\bas\s+previously\s+disclosed\b|\bunder\s+investigation\s+by\b|\bcontinu(?:es|ing)\s+to\s+cooperate\b",
                 text, re.I):
        s += 0.1
    if re.search(r"\b(?:received|receipt\s+of|issued|served|opened|commenced|began|launched|notified)\b", text, re.I):
        s += 0.2
    if DATE_RE.search(text):
        s += 0.2
    if re.search(r"\b(?:the|a|an)\s+(?:subpoena|civil\s+investigative\s+demand|Wells\s+notice|investigation|inquiry|request)\b",
                 text, re.I):
        s += 0.1
    if CAPTION_RE.search(text) or CASE_NO_RE.search(text):
        s += 0.1
    if GENERIC_RE.search(text) and not re.search(r"\b(?:received|issued|served)\b", text, re.I):
        s -= 0.3
    return max(0.0, min(1.0, s))


def text_tags(text: str) -> set[str]:
    if not text:
        return set()
    t = set()
    if is_government_inquiry(text):
        t.add("government_inquiry")
    if CAPTION_RE.search(text) or CASE_NO_RE.search(text) or COURT_RE.search(text) or LITIGATION_RE.search(text):
        t.add("litigation")
    if AMOUNT_RE.search(text):
        t.add("amount")
    if SETTLEMENT_RE.search(text):
        t.add("settlement")
    if OUTCOME_RE.search(text):
        t.add("outcome_stated")
    return t


def entities(text: str) -> dict:
    return {
        "agencies": agencies(text),
        "amounts": amounts(text),
        "captions": captions(text),
        "case_numbers": case_numbers(text),
        "courts": courts(text),
    }


_TOK = re.compile(r"[\w$%.,'-]+")


def _tokens(s: str) -> list[str]:
    return [t.strip(".,").lower() for t in _TOK.findall(clean_text(s)) if t.strip(".,")]


_MONTHS = {"january", "february", "march", "april", "may", "june", "july", "august", "september",
           "october", "november", "december", "q1", "q2", "q3", "q4", "first", "second", "third", "fourth",
           "quarter", "year", "fiscal", "ended", "months", "three", "six", "nine", "twelve", "as", "of", "at"}


def diff_tokens(old: str, new: str) -> tuple[list[str], list[str]]:
    """(deleted tokens, inserted tokens) between two texts."""
    a, b = _tokens(old), _tokens(new)
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    dele, ins = [], []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op in ("delete", "replace"):
            dele.extend(a[i1:i2])
        if op in ("insert", "replace"):
            ins.extend(b[j1:j2])
    return dele, ins


def _is_date_or_number(tok: str) -> bool:
    return bool(NUM_RE.search(tok)) or tok in _MONTHS


def _phrases(rx, text: str) -> set:
    return {re.sub(r"\s+", " ", m.group(0).lower()) for m in rx.finditer(text or "")}


def _sentence_added_or_removed(old: str, new: str) -> bool:
    """True when a whole sentence (8+ words) appears on one side only."""
    from rapidfuzz import fuzz

    from .textutil import sentences
    a, b = sentences(old), sentences(new)
    for xs, ys in ((a, b), (b, a)):
        for s in xs:
            if len(s.split()) < 8:
                continue
            if not ys or max(fuzz.ratio(s, y) for y in ys) < 75:
                return True
    return False


KIND_WEIGHT = {"legal_proceedings": 1.0, "contingencies": 1.0, "risk_factors": 0.7}
BOILERPLATE_SIMILARITY = 0.92


def classify_change(kind: str, change_type: str, old_text: str | None, new_text: str | None,
                    similarity: float | None) -> dict:
    old_text = old_text or ""
    new_text = new_text or ""
    old_tags = text_tags(old_text)
    new_tags = text_tags(new_text)
    tags = set(old_tags | new_tags)
    ent = entities(new_text or old_text)
    if change_type == "modified" and old_text:
        old_ent = entities(old_text)
        for k in ("agencies", "captions", "case_numbers"):
            ent[k] = sorted(set(ent[k]) | set(old_ent[k]), key=(ent[k] + old_ent[k]).index)
    detail = {}

    if change_type == "modified":
        dele, ins = diff_tokens(old_text, new_text)
        old_amt, new_amt = amounts(old_text), amounts(new_text)
        if set(old_amt) != set(new_amt):
            tags.add("amount_changed")
            detail["amounts_removed"] = [a for a in old_amt if a not in new_amt]
            detail["amounts_added"] = [a for a in new_amt if a not in old_amt]
        changed = dele + ins
        date_or_num_only = bool(changed) and all(_is_date_or_number(t) for t in changed)
        new_outcome = bool(_phrases(OUTCOME_RE, new_text) - _phrases(OUTCOME_RE, old_text))
        if not new_outcome:
            tags.discard("outcome_stated")
        new_settlement = bool(SETTLEMENT_RE.search(" ".join(ins)))
        if "settlement" in tags and not new_settlement and "settlement" in old_tags:
            # settlement language unchanged: keep the tag (topic), it is still a settlement matter
            pass
        tag_change = (new_tags - {"amount"}) != (old_tags - {"amount"})
        if date_or_num_only and "amount_changed" not in tags:
            tags.add("boilerplate")
            detail["boilerplate_reason"] = "date_roll"
        elif date_or_num_only and all(not NUM_RE.search(t) or not re.search(r"\$|million|billion", t) for t in changed) \
                and not detail.get("amounts_added"):
            tags.add("boilerplate")
            detail["boilerplate_reason"] = "number_only"
        elif similarity is not None and similarity >= BOILERPLATE_SIMILARITY and not tag_change \
                and "amount_changed" not in tags and not new_outcome and len(ins) + len(dele) <= 24 \
                and not _sentence_added_or_removed(old_text, new_text):
            tags.add("boilerplate")
            detail["boilerplate_reason"] = "rewording"
        detail["inserted_words"] = len(ins)
        detail["deleted_words"] = len(dele)
    elif change_type == "added":
        if "outcome_stated" in tags:
            pass
    elif change_type == "removed":
        tags.discard("outcome_stated")  # an outcome only counts if it is stated in the newer text

    text = new_text or old_text
    if len(text) < 25 or re.fullmatch(r"[\W\d]*", text):
        tags.add("boilerplate")
        detail.setdefault("boilerplate_reason", "trivial")

    ent["specificity"] = round(specificity(text), 2) if "government_inquiry" in tags else 0.0
    ent.update(detail)
    return {"tags": sorted(tags), "entities": ent, "materiality": materiality(kind, change_type, tags, text,
                                                                               similarity, ent),
            "review": "rules"}


def materiality(kind: str, change_type: str, tags: set, text: str, similarity: float | None, ent: dict) -> float:
    base = {"added": 0.3, "removed": 0.3, "modified": 0.15}[change_type]
    if change_type == "modified" and similarity is not None:
        base += 0.25 * (1 - similarity)
    s = base
    if "government_inquiry" in tags:
        s += 0.15 + 0.2 * ent.get("specificity", 0)
    if "settlement" in tags:
        s += 0.15
    if "outcome_stated" in tags:
        s += 0.15
    if "amount_changed" in tags:
        s += 0.15
    elif "amount" in tags and change_type != "modified":
        s += 0.1
    if "litigation" in tags:
        s += 0.08
    if ent.get("captions") or ent.get("case_numbers"):
        s += 0.05
    n = len(text or "")
    if n < 120:
        s -= 0.1
    s *= KIND_WEIGHT.get(kind, 1.0)
    if "boilerplate" in tags:
        s = min(s, 0.1)
    return round(max(0.0, min(1.0, s)), 3)
