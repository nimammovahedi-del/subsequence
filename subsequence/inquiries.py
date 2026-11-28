"""The inquiry ledger: one thread per disclosed government inquiry per company.

Mentions are paragraphs of the legal-proceedings and contingencies sections
that the rules tag as a specific government inquiry. Filings are walked in
order; each mention is linked to the thread whose most recent mention is the
closest match (identical normalised text, or fuzzy text similarity plus
shared agencies and distinctive subject words). Unlinked mentions start a new
thread.

Status wording follows ARCHITECTURE.md: ``mentioned_in_latest``,
``not_in_latest`` or ``outcome_stated``. Never "closed" or "dropped".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from . import store
from .classify import (DATE_RE, GOV_WORD_RE, INQUIRY_RE, OUTCOME_RE, SETTLEMENT_RE, agencies,
                       is_government_inquiry, specificity)
from .textutil import excerpt, normalise, sentences, stable_id

MENTION_KINDS = ("contingencies", "legal_proceedings")
MIN_SPECIFICITY = 0.5
LINK_THRESHOLD = 0.48
MAX_GAP = 4  # filings a thread may be absent and still be relinked

_STOP = set("""
a an and are as at be been being by for from has have had in into is it its of on or our such that the their them
there these this those to was were which while who will with we us company company's companies inc corp corporation
llc ltd co certain other any all also including related relating regarding concerning matter matters information
not no may could would should can cannot predict outcome final reasonable degree certainty currently continues
continue cooperating cooperate respond responding request requests received receive document documents
investigation investigations inquiry inquiries subpoena subpoenas government governmental regulatory authorities
united states u.s department justice securities exchange commission doj sec federal trade office attorney attorneys
general january february march april may june july august september october november december
legal action actions lawsuit lawsuits suit suits claim claims filed filing pending court courts result results
initiated subject multiple various number several connection respect business operations against including
whether there where other others additional further furthermore addition however although because before after
during since through under upon within without about above below between same such each more most than then
been being does done make made provide provided providing seeking sought seek believe believes intend intends
time times date dates period periods year years quarter quarters months ended ending following among among
amount amounts approximately total million billion party parties based basis future potential possible
""".split())



def proper_terms(text: str) -> set[str]:
    """Capitalised (not sentence-initial) words and 3-4 digit numbers: names of
    places, products, flights, programmes."""
    out = set()
    for s in sentences(text):
        toks = re.findall(r"[A-Za-z][A-Za-z0-9&'\-]+|\d{3,4}", s)
        for i, t in enumerate(toks):
            tl = t.lower().strip("'")
            if tl in _STOP or len(tl) < 3 or re.fullmatch(r"(?:19|20)\d\d", tl):
                continue
            if (t[0].isupper() and i > 0) or t.isdigit():
                out.add(tl)
    return out


def keywords(text: str) -> set[str]:
    """Distinctive subject words: capitalised terms and numbers that are not
    agency names or sentence starts, plus longer content words."""
    words = set()
    for s in sentences(text):
        toks = re.findall(r"[A-Za-z][A-Za-z0-9&'\-]+|\d{3,4}", s)
        for i, t in enumerate(toks):
            tl = t.lower().strip("'")
            if tl in _STOP or len(tl) < 3:
                continue
            if re.fullmatch(r"(?:19|20)\d\d", tl):
                continue  # years change every filing
            if (t[0].isupper() and i > 0) or t.isdigit() or len(tl) >= 4:
                words.add(tl)
    return words


# ------------------------------------------------------- subject identity
# What tells one matter from its neighbours is rarely the agency or the
# inquiry vocabulary (most paragraphs of a dense legal note share both) but
# the named subject: a product, a country, a site, a district, a case, the
# date the matter began. These helpers extract those terms; the linker
# requires them to agree with a thread's first mention, not only with its
# previous one.

_MONTH_NAMES = ("january", "february", "march", "april", "may", "june", "july", "august", "september",
                "october", "november", "december")
_EVENT_DATE_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+(?:\d{1,2},\s+)?((?:19|20)\d\d)\b"
    r"|\b(first|second|third|fourth)\s+quarter\s+of\s+(?:fiscal\s+)?((?:19|20)\d\d)\b"
    r"|\b(?:[Ii]n|[Ss]ince|[Bb]eginning\s+in|[Dd]uring)\s+(?:(?:early|mid|late)[-\s]+)?((?:19|20)\d\d)\b")
# words that are capitalised in legal notes without naming a matter
_GENERIC_PROPER = set("""
attorney attorneys general generals district districts court courts office offices department departments state states
united federal civil criminal investigative demand demands act false claims commission commissions division branch
unit company agency agencies eastern western northern southern central middle judicial panel enforcement government
governmental us inc corp ltd llc plc n.a l.p s.a also staff board directors director bureau authority authorities
administration services service section part item note notes chapter class action actions superior supreme circuit
appeals appellate county city town region regional national international public prosecutor prosecutors prosecution
the a an in on of for and or to its their our we his her plaintiffs plaintiff defendants defendant relator relators
ex rel et al v vs complaint complaints order orders statement objections notice notices regulation regulations rule rules
law laws code act's committee subcommittee senate house congress congressional member members ranking chairman
legal proceedings matters matter litigation contingencies investigation investigations inquiry inquiries subpoena
subpoenas request requests information documents program programs practices policy policies business operations
""".split())
_DISTRICT_RE = re.compile(
    r"\b(Northern|Southern|Eastern|Western|Middle|Central)\s+District\s+of\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)"
    r"|\bDistrict\s+of\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)"
    r"|\b([SNEWCM])\.?\s?D\.?\s?(N\.?\s?Y|Cal|Tex|Fla|Ill|Pa|Va|Ga|Ala|La|Mich|Ohio|Wash|Wis|Mo|N\.?\s?C|Ind|Okla|Tenn)\b\.?"
    r"|\b(SDNY|EDNY|NDNY|WDNY|NDCA|EDVA|WDVA|EDPA|NDIL|SDTX|NDAL|USAO-NDAL)\b")
_DIR = {"N": "northern", "S": "southern", "E": "eastern", "W": "western", "C": "central", "M": "middle"}
_ABBR_STATE = {"ny": "new york", "cal": "california", "ca": "california", "tex": "texas", "tx": "texas",
               "fla": "florida", "ill": "illinois", "il": "illinois", "pa": "pennsylvania", "va": "virginia",
               "ga": "georgia", "ala": "alabama", "al": "alabama", "la": "louisiana", "mich": "michigan",
               "ohio": "ohio", "wash": "washington", "wis": "wisconsin", "mo": "missouri", "nc": "north carolina",
               "ind": "indiana", "okla": "oklahoma", "tenn": "tennessee"}
_AMOUNT_TERM_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*(million|billion)?", re.I)
_DOCKET_RE = re.compile(r"\b(?:No\.|Case\s+No\.|Docket\s+No\.)\s*(\d[\w:\-]*\d)|\b(\d{1,2}:\d{2}-[a-z]{2}-\d{3,6})\b"
                        r"|\bCase\s+No\.\s*(\d+\s+of\s+\d{4})", re.I)


def event_dates(text: str) -> list[tuple[int, int]]:
    """Dates of events, in order: (year, month), month 0 when only the year or
    quarter is given (quarters map to their first month)."""
    out = []
    for m in _EVENT_DATE_RE.finditer(text):
        if m.group(1):
            d = (int(m.group(2)), _MONTH_NAMES.index(m.group(1).lower()) + 1)
        elif m.group(3):
            d = (int(m.group(4)), 1 + 3 * ("first", "second", "third", "fourth").index(m.group(3).lower()))
        else:
            d = (int(m.group(5)), 0)
        if d not in out:
            out.append(d)
    return out


def _dates_match(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] == b[0] and (a[1] == b[1] or not a[1] or not b[1])


def _date_in(d: tuple[int, int], ds) -> bool:
    return any(_dates_match(d, x) for x in ds)


def opening_date(text: str) -> tuple[int, int] | None:
    """The date the chunk opens with: the first event date of its first
    sentence that carries one within its first 160 characters ("In March 2017,
    Janssen received ...", "On December 9, 2020, the FTC filed ...")."""
    for s in sentences(text)[:2]:
        ds = event_dates(s[:160])
        if ds:
            return ds[0]
    if re.search(r"\bv\.\s|\bex\s+rel\.", text[:250]):
        ds = event_dates(text[:450])  # a case caption first: "U.S. ex rel. X v. Y (S.D.N.Y.). In December 2019, ..."
        if ds:
            return ds[0]
    return None


def subject_terms(text: str) -> set[str]:
    """Distinguishing subject terms of a text: capitalised words that are not
    sentence-initial, acronyms, product and place names, districts, docket
    numbers and dollar amounts, minus agency names and the capitalised
    vocabulary every legal note shares. Lower case. ``d:`` marks a district,
    ``$`` an amount, ``#`` a docket number."""
    out: set[str] = set()
    t = text
    for m in _DISTRICT_RE.finditer(t):
        if m.group(1):
            d, place = m.group(1).lower(), m.group(2).lower()
        elif m.group(3):
            d, place = "", m.group(3).lower()
        elif m.group(4):
            st = re.sub(r"[\s.]", "", m.group(5)).lower()
            d, place = _DIR[m.group(4)], _ABBR_STATE.get(st, st)
        else:
            g = m.group(6).replace("USAO-", "")
            d, place = _DIR[g[0]], _ABBR_STATE.get(g[2:].lower(), g[2:].lower())
        out.add(f"d:{d} {place}".replace(": ", ":"))
        out.update(w for w in place.split() if len(w) >= 3)  # the place also names the subject
    for m in _AMOUNT_TERM_RE.finditer(t):
        out.add(f"${m.group(1).replace(',', '')}{(m.group(2) or '')[:1].lower()}")
    for m in _DOCKET_RE.finditer(t):
        out.add("#" + (m.group(1) or m.group(2) or m.group(3)).lower())
    t = _DISTRICT_RE.sub(" ", t)
    t = _mask_agencies(t)
    for s in sentences(t):
        toks = re.findall(r"[A-Za-z][A-Za-z0-9&']*[A-Za-z0-9]|\d{3,4}", s)
        for i, tok in enumerate(toks):
            tl = tok.lower().strip("'")
            if tl.endswith("'s"):
                tl = tl[:-2]
            if tok == "AGENCY" or tl in _STOP or tl in _GENERIC_PROPER or len(tl) < 3:
                continue
            if re.fullmatch(r"(?:19|20)\d\d", tl) or tl in _MONTH_NAMES:
                continue
            acronym = len(tok) >= 3 and tok.isupper() and tok.isalpha()
            if acronym or (tok[0].isupper() and i > 0) or tok.isdigit():
                out.add(tl)
    return out


_HEADING_ONLY_RE = re.compile(r"[.;:!?)\"'”]\s*$")


def heading_only(text: str) -> bool:
    """A paragraph that is only a heading or caption, with no sentence of its
    own: "*California Attorney General Lawsuit and Governmental Inquiries",
    "*U.S. Department of Justice Antitrust Division Investigation"."""
    t = text.strip().lstrip("*•-–— ").strip()
    if not t:
        return True
    if len(t) > 220 or _HEADING_ONLY_RE.search(t):
        return False
    words = re.findall(r"[A-Za-z][A-Za-z'\-]*", t)
    if not words:
        return True
    small = {"and", "of", "the", "for", "to", "in", "on", "a", "an", "or", "by", "with", "at", "from", "under"}
    caps = sum(1 for w in words if w[0].isupper() or w.lower() in small)
    return caps >= 0.8 * len(words)


@dataclass
class Mention:
    filing_idx: int
    accession: str
    form: str
    filed_date: str
    url: str
    kind: str
    paragraph_id: str
    text: str  # the matter chunk: one or more sentences of the paragraph
    paragraph: str
    heading: str
    norm: str
    agencies: set
    keywords: set
    specificity: float
    seed: bool  # may start a thread (contains a specific inquiry sentence)
    # subject identity, derived from ``text``
    subj: set = field(default_factory=set, repr=False)
    opening_terms: set = field(default_factory=set, repr=False)
    open_date: tuple | None = None
    dates: list = field(default_factory=list, repr=False)
    words: set = field(default_factory=set, repr=False)

    def __post_init__(self):
        self.subj = subject_terms(self.text)
        ss = [x for x in sentences(self.text) if len(x.split()) >= 6]  # skip run-in headings ("Other Regulatory.")
        self.opening_terms = subject_terms(ss[0]) if ss else set()
        self.open_date = opening_date(self.text)
        self.dates = event_dates(self.text)
        self.words = set(self.norm.split())


@dataclass
class Thread:
    mentions: list = field(default_factory=list)
    link_scores: list = field(default_factory=list)

    @property
    def last(self) -> list[Mention]:
        idx = self.mentions[-1].filing_idx
        return [m for m in self.mentions if m.filing_idx == idx]

    @property
    def last_idx(self) -> int:
        return self.mentions[-1].filing_idx

    @property
    def keywords(self) -> set:
        out = set()
        for m in self.mentions[-4:]:
            out |= m.keywords
        return out

    @property
    def terms(self) -> set:
        out = set()
        for m in self.mentions:
            out |= m.subj
        return out

    @property
    def words(self) -> set:
        out = set()
        for m in self.mentions:
            out |= m.words
        return out

    @property
    def all_dates(self) -> list:
        out = []
        for m in self.mentions:
            out.extend(m.dates)
        return out


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / len(a | b)


def _containment(a: set, b: set) -> float:
    """Share of the smaller set found in the larger one."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _wcos(a: set, b: set, idf: dict) -> float:
    """IDF-weighted cosine between two keyword sets."""
    if not a or not b:
        return 0.0
    shared = sum(idf.get(w, 1.0) ** 2 for w in a & b)
    na = sum(idf.get(w, 1.0) ** 2 for w in a) ** 0.5
    nb = sum(idf.get(w, 1.0) ** 2 for w in b) ** 0.5
    return shared / (na * nb)


def link_score(m: Mention, prev: Mention, thread_kw: set | None = None, idf: dict | None = None,
               subj_ctx: set | None = None, sidf: dict | None = None) -> float:
    """0..1 similarity of a mention to a thread's previous mention: text
    similarity, keyword cosine (with the previous mention, or the thread's
    recent keywords), agency agreement and a shared specific heading.
    ``subj_ctx`` (subject terms of the thread's first and previous mention,
    weighted by ``sidf``) lets a heavily reworded paragraph that still names
    the same site, product or case keep its thread; :func:`same_matter`
    guards against the drift such a lenient score would otherwise allow."""
    if m.norm == prev.norm:
        return 1.0
    idf = idf or {}
    sim = 0.5 * fuzz.ratio(m.norm, prev.norm) / 100 + 0.5 * fuzz.token_set_ratio(m.norm, prev.norm) / 100
    kw = max(_wcos(m.keywords, prev.keywords, idf), 0.9 * _wcos(m.keywords, thread_kw or set(), idf))
    if subj_ctx:
        kw = max(kw, 0.9 * _wcos(m.subj, subj_ctx, sidf or {}))
    if m.agencies and prev.agencies:
        ag = 1.0 if m.agencies & prev.agencies else 0.0
    else:
        ag = 0.5
    s = 0.35 * sim + 0.45 * kw + 0.2 * ag
    if m.heading and m.heading == prev.heading and not _generic_heading(m.heading):
        s += 0.1
    return max(0.0, min(1.0, s))


def idf_table(per_filing: list[list[Mention]]) -> dict:
    import math
    df: dict = {}
    n = 0
    for ms in per_filing:
        for m in ms:
            n += 1
            for w in m.keywords:
                df[w] = df.get(w, 0) + 1
    return {w: math.log((n + 1) / (c + 0.5)) for w, c in df.items()}


_GENERIC_HEADING = re.compile(
    r"^(?:note\s+\d+|\d+\.|legal\s+proceedings|legal\s+matters|litigation(?:\s+and\s+claims)?|commitments|"
    r"contingencies|other(?:\s+legal)?\s+(?:matters|proceedings)|other|general|overview|\(unaudited\)|"
    r"government(?:al)?\s+(?:investigations|inquiries|matters|proceedings)(?:\s+and\s+\w+)?|regulatory\s+matters|"
    r"legal\s+and\s+regulatory\s+matters|claims?)\b", re.I)


def _generic_heading(h: str) -> bool:
    return bool(_GENERIC_HEADING.match(h.strip())) or "unaudited" in h.lower() or not re.search(r"[A-Za-z]{3}", h)


_RUNNING_HEADER = re.compile(r"unaudited|continued|^note\s+\d+\b|^\d+\.?$|^page\s+\d+", re.I)


def _is_heading_paragraph(t: str) -> bool:
    if "\n" in t:
        return False
    if len(t) < 90 and not re.search(r"[.:;]$", t) and not t.startswith("*"):
        return True
    return t.startswith("*") and heading_only(t)  # "*California Attorney General Lawsuit and ..."


def _section_paragraphs_with_heading(rows) -> list[tuple]:
    """(row, heading) where heading is the latest short title-like paragraph
    before it. A generic topic heading ("Other", "GENERAL LITIGATION",
    "GOVERNMENT PROCEEDINGS") ends the scope of the specific heading before
    it, so that paragraphs after it are not attributed to, say, "Opioid
    Litigation"; running headers ("(continued)", "Note 12") change nothing."""
    out = []
    heading = ""
    for r in rows:
        t = r["text"]
        if _is_heading_paragraph(t):
            h = t.lstrip("*").strip()
            if not _RUNNING_HEADER.search(h):
                heading = h
            continue
        out.append((r, heading))
    return out


_LOSS_BOILERPLATE = re.compile(
    r"\b(?:cannot|can\s*not|unable\s+to)\s+(?:reasonably\s+)?(?:estimate|predict)|\brange\s+of\s+(?:possible\s+)?loss"
    r"|\bnot\s+covered\s+by\s+(?:available\s+)?insurance|\bmaterial\s+adverse\s+effect", re.I)


_PRIVATE_RE = re.compile(
    r"\b(?:(?:putative\s+)?class\s+actions?|derivative\s+(?:actions?|complaints?|lawsuits?|suits?|litigation)|"
    r"shareholders?\s+(?:demands?|derivative|suits?|lawsuits?)|special\s+litigation\s+committee|plaintiffs?|"
    r"multidistrict\s+litigation)\b", re.I)


def _private_only(chunk: str) -> bool:
    """Every inquiry sentence of the chunk is about private suits or a board
    committee ("the Board appointed a Special Litigation Committee to
    investigate the allegations"): such a chunk does not start a thread."""
    inq = [x for x in sentences(chunk) if INQUIRY_RE.search(x)]
    return bool(inq) and all(_PRIVATE_RE.search(x) for x in inq)


# formal steps of a government investigation that use none of the inquiry words
_FORMAL_STEP_RE = re.compile(
    r"\bstatements?\s+of\s+objections\b|\bshow\s+cause\s+notices?\b|\b(?:notices?|findings?)\s+of\s+violation\b",
    re.I)


def _inquiry_sentence(s: str) -> bool:
    if _LOSS_BOILERPLATE.search(s):
        return False
    if _FORMAL_STEP_RE.search(s) and (agencies(s) or GOV_WORD_RE.search(s) or _GOV_PARTY_RE.search(s)):
        return specificity(s) >= 0.2
    return bool(INQUIRY_RE.search(s)) and is_government_inquiry(s) and specificity(s) >= 0.2


_ANAPHORA_RE = re.compile(
    r"\b(?:same\s+(?:subject|matters?|issues?|conduct|topics?|practices)|similar\s+(?:subjects?|matters?|issues?|"
    r"requests?|subpoenas?|demands?|CIDs?|inquir(?:y|ies)|investigations?|nature|records|information|topics?)|"
    r"(?:this|that|these|such|both|those)\s+(?:matters?|investigations?|inquir(?:y|ies)|subpoenas?|requests?|CIDs?|"
    r"demands?|reviews?)|records\s+(?:of\s+a\s+)?similar|related\s+(?:requests?|subpoenas?|demands?)|"
    r"(?:also|subsequently|thereafter)\s+(?:served|issued|received)\s+(?:the\s+Company\s+with\s+)?additional)\b", re.I)
# "the investigation", "its inquiry", "closing the investigation": a sentence
# about a matter already introduced
_BACK_REF_RE = re.compile(
    r"\b(?:the|its|their)\s+(?:investigation|inquiry|review|subpoena|CID|civil\s+investigative\s+demand)\b(?!\s+(?:of|into))"
    r"|\b(?:clos(?:e|ed|ing)|conclud(?:e|ed|ing)|terminat(?:e|ed|ing))\s+(?:the|its|their)\s+(?:investigation|inquiry|review)\b",
    re.I)
_MONTHS_ALT = "January|February|March|April|May|June|July|August|September|October|November|December"
# a sentence that opens on a date: how dense notes enumerate separate matters
# ("In March 2016, ...", "Similarly, in September 2020, ...", "And in January 2021, ...")
_DATE_LED_RE = re.compile(
    r"^(?:(?:also|and|similarly|additionally|separately|further(?:more)?|moreover|in\s+addition|"
    r"as\s+(?:another|a\s+further)\s+example|for\s+(?:example|instance))\s*,?\s+)*"
    r"(?:in|on|beginning\s+(?:in|on)|since|during)\s+(?:(?:early|mid|late)[\s-]+)?"
    r"(?:the\s+(?:first|second|third|fourth)\s+quarter\s+of\s+)?(?:" + _MONTHS_ALT + r"|(?:19|20)\d\d)\b", re.I)
_GOV_PARTY_RE = re.compile(
    r"\b(?:Attorneys?\s+General|Department\s+of\s+[A-Z]\w+(?:\s+(?:and|of)\s+[A-Z]\w+)*|[A-Z]\w+\s+Commission|"
    r"Public\s+Prosecut\w+|Prosecutor|Ministry|Directorate|Bureau|Agency|Authority|Regulator)\b")


def _gov_party(s: str) -> bool:
    return bool(agencies(s) or GOV_WORD_RE.search(s) or _GOV_PARTY_RE.search(s))


def _new_enumerated_matter(s: str, cur: list[str]) -> bool:
    """A date-led inquiry sentence that names a party or a subject the chunk so
    far does not, and does not point back at it: the start of the next matter
    in a paragraph that lists several."""
    if not _DATE_LED_RE.match(s) or _ANAPHORA_RE.search(s) or OUTCOME_RE.search(s) or SETTLEMENT_RE.search(s) \
            or _BACK_REF_RE.search(s):
        return False
    if not (INQUIRY_RE.search(s) and _gov_party(s)):
        return False
    body = " ".join(cur)
    novel = subject_terms(s) - subject_terms(body)
    if not novel:
        return False
    s_ags, b_ags = set(agencies(s)), set(agencies(body))
    d = opening_date(s)
    new_party = bool(s_ags) and not s_ags <= b_ags
    new_date = d is not None and not _date_in(d, event_dates(body))
    return new_party or new_date


def chunks(text: str) -> list[tuple[str, bool]]:
    """Split a paragraph into matter chunks. Returns (chunk_text, has_inquiry).

    A new chunk starts at
    - an inquiry sentence that introduces a new event (a date or a named
      subject) whose distinctive words barely overlap with the current chunk;
    - a date-led inquiry sentence naming a new party or subject in a paragraph
      that enumerates matters ("For example, in December 2019, the Attorney
      General for the State of California issued ... Similarly, in September
      2020, the Attorney General for the State of Massachusetts ...");
    - the first government-inquiry sentence after text that names no
      government party at all (private class actions, then "In addition, ...
      became the subject of FTC ... inquiries"), so that private litigation
      does not become the opening of a government-inquiry thread.
    A non-inquiry sentence right before a new chunk that is about the new
    event moves with it. Sentences that point back ("the same subject
    matter", "a similar request") never start a chunk."""
    sents = sentences(text)
    if not sents:
        return []
    groups: list[list[str]] = []
    flags: list[bool] = []
    cur: list[str] = []
    cur_inq = False
    cur_gov = False
    for s in sents:
        inq = _inquiry_sentence(s) or bool(INQUIRY_RE.search(s) and DATE_RE.search(s)
                                           and not _LOSS_BOILERPLATE.search(s))
        kw = keywords(s)
        new_event = False
        carry_ok = True
        if inq and cur and kw:
            body = cur[:-1] if len(cur) > 1 and not _inquiry_sentence(cur[-1]) else cur
            body_kw = set().union(*(keywords(c) for c in body)) if body else set()
            novel = kw - body_kw
            new_event = len(novel) >= 2 and len(novel) >= 0.5 * len(kw) \
                and bool(DATE_RE.search(s) or re.search(r"\b(?:relating|related|regarding|concerning|into)\b", s)) \
                and not (OUTCOME_RE.search(s) or SETTLEMENT_RE.search(s)) \
                and not re.match(r"^(?:The|This|These|That|Such|Those|It|In\s+(?:that|this|these)\s+)\b", s) \
                and not _ANAPHORA_RE.search(s) and not _BACK_REF_RE.search(s) \
                and not re.search(r"\b(?:clos(?:e|ed|ing)|conclud(?:e|ed|ing))\s+(?:the|its)\s+(?:investigation|inquiry)\b", s)
            if not new_event and cur_inq and _new_enumerated_matter(s, cur):
                new_event = True
            if not new_event and not cur_inq and not cur_gov and _gov_party(s) and _inquiry_sentence(s) \
                    and not (OUTCOME_RE.search(s) or SETTLEMENT_RE.search(s)) and _PRIVATE_RE.search(" ".join(cur)):
                new_event, carry_ok = True, False  # private litigation, then the government's inquiry
            if new_event:
                carry = []
                if carry_ok and body is not cur:
                    pk = keywords(cur[-1])
                    if len(pk & novel) >= 2 or (pk & novel and len(pk & novel) >= len(pk & (body_kw - novel))):
                        carry = [cur.pop()]
                groups.append(cur)
                flags.append(cur_inq)
                cur, cur_inq = carry, False
                cur_gov = any(_gov_party(c) for c in cur)
        cur.append(s)
        cur_inq = cur_inq or inq
        cur_gov = cur_gov or _gov_party(s)
    groups.append(cur)
    flags.append(cur_inq)
    return [(" ".join(g), f) for g, f in zip(groups, flags) if g]


def collect_mentions(con, cik: str) -> tuple[list[dict], list[list[Mention]]]:
    filings = [dict(r) for r in store.company_filings(con, cik)]
    filings = [f for f in filings if any(store.has_section(con, f["accession"], k) for k in MENTION_KINDS)]
    per_filing = []
    for fi, f in enumerate(filings):
        seen = set()
        ms = []
        for kind in MENTION_KINDS:
            rows = store.section_paragraphs(con, f["accession"], kind)
            for r, heading in _section_paragraphs_with_heading(rows):
                text = r["text"]
                if r["norm_hash"] in seen or "\n" in text:
                    continue
                seen.add(r["norm_hash"])
                if not (agencies(text) or GOV_WORD_RE.search(text) or INQUIRY_RE.search(text)):
                    continue
                for chunk, has_inq in chunks(text):
                    if sum(ch.isalpha() for ch in chunk) < 0.5 * len(chunk) or heading_only(chunk):
                        continue
                    ag = set(agencies(chunk))
                    spec = specificity(chunk)
                    seed = has_inq and spec >= MIN_SPECIFICITY and bool(ag or GOV_WORD_RE.search(chunk)) \
                        and not _private_only(chunk)
                    if not seed and not (ag or INQUIRY_RE.search(chunk)):
                        continue
                    ms.append(Mention(fi, f["accession"], f["form"], f["filed_date"], f["url"], kind, r["id"],
                                      chunk, text, heading, normalise(chunk), ag, keywords(chunk), spec, seed))
        per_filing.append(ms)
    return filings, per_filing


def subject_idf(per_filing: list[list[Mention]]) -> tuple[dict, set]:
    """IDF of subject terms over the company's distinct mention texts, and the
    set of rare terms (in at most a fifth of them, or in at most two)."""
    import math
    df: dict = {}
    seen = set()
    for ms in per_filing:
        for m in ms:
            if m.norm in seen:
                continue
            seen.add(m.norm)
            for w in m.subj:
                df[w] = df.get(w, 0) + 1
    n = len(seen)
    idf = {w: math.log((n + 1) / (c + 0.5)) for w, c in df.items()}
    rare = {w for w, c in df.items() if c <= max(2, 0.2 * n)}
    return idf, rare


def _containment_w(a: set, b: set, idf: dict) -> float | None:
    """IDF-weighted share of the smaller term set found in the other; None
    when either side has no subject terms."""
    if not a or not b:
        return None
    wa = sum(idf.get(w, 1.0) for w in a)
    wb = sum(idf.get(w, 1.0) for w in b)
    shared = sum(idf.get(w, 1.0) for w in a & b)
    return shared / min(wa, wb) if min(wa, wb) > 0 else 0.0


def _overlap_w(a: set, b: set, idf: dict) -> float:
    """IDF-weighted share of the larger term set found in the other."""
    if not a or not b:
        return 0.0
    wa = sum(idf.get(w, 1.0) for w in a)
    wb = sum(idf.get(w, 1.0) for w in b)
    shared = sum(idf.get(w, 1.0) for w in a & b)
    return shared / max(wa, wb) if max(wa, wb) > 0 else 0.0


def _text_sim(a: str, b: str) -> float:
    return 0.5 * fuzz.ratio(a, b) / 100 + 0.5 * fuzz.token_set_ratio(a, b) / 100


def _present(term: str, terms: set, words: set) -> bool:
    """A subject term is present in a text if the text has it as a subject
    term or, lower-cased, as words ("Antitrust Department" against "antitrust
    violations", "Connecticut Office" against "District of Connecticut")."""
    if term in terms:
        return True
    if term[0] in "$#":
        return False
    if term.startswith("d:"):
        # a district is present only as that district: the Northern District
        # of New York is not the Southern one
        place = " ".join(p for p in term[2:].split() if p not in _DIR.values())
        if any(t.startswith("d:") and t.endswith(place) for t in terms):
            return False
        key = place
    else:
        key = term
    parts = key.split()
    return bool(parts) and all(p in words for p in parts)


def same_matter(m: Mention, t: Thread, idf: dict, rare: set) -> bool:
    """Subject test for linking ``m`` to thread ``t``, on top of the link score.

    The link score compares a mention with the thread's previous mention, so a
    thread can walk from one matter to a neighbouring one that is worded the
    same way (one FCPA request after another, one CID after another). This
    test holds every link to the thread's FIRST mention as well:
    - a mention whose text is identical to one already in the thread is the
      same matter, and so is one nearly identical to the previous mention
      unless it also fails both the date and the novelty test below;
    - otherwise it is refused when it opens on an event date the thread never
      mentions while the thread's opening date is absent from it, unless it
      carries most of the first mention's subject terms and, if either
      opening sentence names a rare subject the other lacks, the two term
      sets largely coincide (a notice of violation after an information
      request at the same site is a new matter);
    - it is refused when its opening sentence names a rare subject the thread
      never names while the first mention's opening sentence names a rare
      subject it lacks (Russia against Mexico), unless the subject terms
      agree for the most part (IDF-weighted containment of at least 0.7);
    - it is refused when it shares almost no subject terms with the first
      mention, unless it is close to the previous mention's text and lacks
      none of the first mention's rare opening terms;
    - it is refused when it carries no date of its own, does not name the
      first mention's opening date and lacks a rare subject of the first
      mention's opening sentence (an undated "continues to engage with the
      agencies" summary after a dated subpoena)."""
    if any(m.norm == x.norm for x in t.mentions):
        return True
    prev_sim = max(_text_sim(m.norm, p.norm) for p in t.last)
    ref = t.mentions[0]
    tdates = t.all_dates
    date_conflict = bool(m.open_date and ref.open_date and not _date_in(m.open_date, tdates)
                         and not _date_in(ref.open_date, m.dates))
    cont = _containment_w(m.subj, ref.subj, idf)
    # what the thread is about: its first mention and its latest filing's
    # mentions (not everything it ever absorbed: one sentence naming three
    # sites would otherwise license all three)
    ctx = [ref] + [x for x in t.last if x is not ref]
    tterms = set().union(*(x.subj for x in ctx))
    twords = set().union(*(x.words for x in ctx))
    m_novel = {w for w in m.opening_terms if w in rare and not _present(w, tterms, twords)}
    r_novel = {w for w in ref.opening_terms if w in rare and not _present(w, m.subj, m.words)}
    novelty = bool(m_novel and r_novel)
    if date_conflict and novelty:
        return False  # even when worded alike: one state AG suit after another
    if prev_sim >= 0.9:
        return True
    if date_conflict and (cont is None or cont < 0.6):
        return False
    if date_conflict and (m_novel or r_novel) and _overlap_w(m.subj, ref.subj, idf) < 0.6:
        return False  # a new event at the same site or under the same statute
    if novelty and (cont is None or cont < 0.7):
        return False
    if cont is not None and cont < 0.1 and (prev_sim < 0.8 or r_novel):
        return False
    if r_novel and not m.open_date and ref.open_date and not _date_in(ref.open_date, m.dates):
        return False  # an undated summary that names neither the first event's date nor its subject
    return True


def link(per_filing: list[list[Mention]]) -> list[Thread]:
    threads: list[Thread] = []
    idf = idf_table(per_filing)
    sidf, rare = subject_idf(per_filing)
    for fi, ms in enumerate(per_filing):
        cands = []
        for mi, m in enumerate(ms):
            for ti, t in enumerate(threads):
                gap = fi - t.last_idx
                if gap < 1 or gap > MAX_GAP + 1:
                    continue
                tkw = t.keywords
                ctx = t.mentions[0].subj | t.mentions[-1].subj
                s = max(link_score(m, p, tkw, idf, ctx, sidf) for p in t.last)
                need = LINK_THRESHOLD + 0.05 * (gap - 1) + (0.0 if m.seed else 0.04)
                if s >= need and same_matter(m, t, sidf, rare):
                    cands.append((-s, mi, ti, s))
        cands.sort()
        used_m, used_t = set(), set()
        assigned = {}
        for _neg, mi, ti, s in cands:
            if mi in used_m or ti in used_t:
                continue
            used_m.add(mi)
            used_t.add(ti)
            assigned[mi] = (ti, s)
        # another chunk of the same matter in the same filing may join a thread
        # that already got one, if the match is strong, it is not a chunk
        # split off the same paragraph (those are separate events by
        # construction) and it does not open on a date the thread never had
        for _neg, mi, ti, s in cands:
            if mi in used_m or s < LINK_THRESHOLD + 0.14:
                continue
            taken = {ms[x].paragraph_id for x, (tt, _s) in assigned.items() if tt == ti}
            if ms[mi].paragraph_id in taken:
                continue
            od = ms[mi].open_date
            if od and not _date_in(od, threads[ti].all_dates):
                continue
            used_m.add(mi)
            assigned[mi] = (ti, s)
        # a thread that found no chunk of its own may share one already linked to
        # another thread (two inquiries later described in one sentence), if
        # the shared chunk names the thread's opening date
        shared = []
        for _neg, mi, ti, s in cands:
            if ti in used_t or mi not in assigned or s < LINK_THRESHOLD + 0.05:
                continue
            ref = threads[ti].mentions[0]
            if ref.open_date and not _date_in(ref.open_date, ms[mi].dates):
                continue
            used_t.add(ti)
            shared.append((ti, mi, s))
        new_by_heading: dict[str, list[int]] = {}
        for mi, m in enumerate(ms):
            if mi in assigned:
                ti, s = assigned[mi]
                threads[ti].mentions.append(m)
                threads[ti].link_scores.append(s)
            elif m.seed:
                key = m.heading if m.heading and not _generic_heading(m.heading) else None
                joined = False
                for k in new_by_heading.get(key, []) if key else []:
                    # same specific heading in the same filing: one matter, unless
                    # the chunks name different agencies (one heading, several
                    # regulators) or fail the subject test (one heading over
                    # several matters, each opening "In <Month Year>, ...")
                    t = threads[k]
                    prev_ags = set().union(*(x.agencies for x in t.mentions))
                    if (not m.agencies or not prev_ags or m.agencies & prev_ags) and _same_heading_matter(m, t, sidf, rare):
                        t.mentions.append(m)
                        joined = True
                        break
                if joined:
                    continue
                threads.append(Thread([m], []))
                if key:
                    new_by_heading.setdefault(key, []).append(len(threads) - 1)
        for ti, mi, s in shared:
            threads[ti].mentions.append(ms[mi])
            threads[ti].link_scores.append(s)
    return threads


def _same_heading_matter(m: Mention, t: Thread, idf: dict, rare: set) -> bool:
    """Two seeds under one specific heading of one filing describe the same
    matter only if neither opens on its own event date and they pass the
    subject test."""
    ref = t.mentions[0]
    if m.open_date and ref.open_date and not _dates_match(m.open_date, ref.open_date) \
            and not _date_in(m.open_date, t.all_dates):
        return False
    return same_matter(m, t, idf, rare)


# ------------------------------------------------------------- description

_CONNECTOR_RE = re.compile(
    r"\b(?:investigations?|inquir(?:y|ies)|subpoenas?|requests?|demands?|review|examination|probe|"
    r"proceedings?|actions?|charges?)\b[^.;]{0,140}?"
    r"\b(?:into|regarding|relating\s+to|related\s+to|concerning|about|focused(?:\s+primarily)?\s+on|"
    r"in\s+connection\s+with|with\s+respect\s+to|following|arising\s+(?:out\s+of|from)|as\s+a\s+result\s+of|"
    r"involving)\s+((?:the\s+)?[^.;()]{4,120})"
    r"|\b(?:investigation|review|examination|audit)\s+of\s+((?:the\s+)?[^.;()]{4,120})",
    re.I)
_AGENCY_MASK = None


def _mask_agencies(s: str) -> str:
    from .classify import _AGENCY_RES
    for _n, r in _AGENCY_RES:
        s = r.sub("AGENCY", s)
    s = re.sub(r"\bU\.S\.(?=\s)", "US", s)
    s = re.sub(r"\b(Inc|Co|Corp|Ltd|No)\.", r"\1", s)
    return re.sub(r"(?:US\s+)?AGENCY(?:\s+(?:Enforcement\s+)?(?:Staff|Division))?", "AGENCY", s)


def _agency_label(ags) -> str:
    order = ["DOJ", "SEC", "FTC", "CFPB", "CFTC", "State AG"]
    ags = sorted(ags, key=lambda a: (order.index(a) if a in order else 99, a))
    return "/".join(ags[:3])


def _matter_type(text: str, ags: set | None = None) -> str:
    if ags and ags <= {"USITC"}:
        return "litigation"  # Section 337 complaints are brought by private parties
    if re.search(r"\bsubpoena|\bcivil\s+investigative\s+demand|\bCIDs?\b", text, re.I):
        return "subpoena"
    if re.search(r"\binvestigat|\binquir|\brequests?\s+for\s+information|\bdocument\s+requests?|\bWells\s+notice", text, re.I):
        return "investigation"
    if re.search(r"\b(?:filed|brought)\s+(?:a\s+)?(?:complaint|suit|lawsuit|action)\b|\blawsuit\b", text, re.I):
        return "litigation"
    return "other"


def _clean_subject(subj: str) -> str:
    subj = re.sub(r"\s+", " ", subj).strip(" ,")
    subj = re.split(r",|\s+(?:and\s+(?:the\s+)?Company|which|that|who|and\s+subsequently|and\s+we|and\s+our|by\s+(?:the\s+)?AGENCY|AGENCY)\b",
                    subj)[0]
    words = [w for w in subj.split() if w != "AGENCY" and not re.fullmatch(r"[_\W]+", w)]
    while words and words[0].lower() in ("the", "a", "an", "certain", "us", "our", "its", "of"):
        words = words[1:]
    return " ".join(words[:10])


def _subject(m: Mention) -> str:
    if m.heading and 6 <= len(m.heading) <= 80 and not _generic_heading(m.heading) \
            and re.search(r"[A-Za-z]{3}", m.heading):
        return m.heading
    for s in sentences(m.text):
        if not agencies(s) and not GOV_WORD_RE.search(s):
            continue
        masked = _mask_agencies(s)
        for mm in _CONNECTOR_RE.finditer(masked):
            subj = _clean_subject(mm.group(1) or mm.group(2))
            if len(subj) >= 4 and not re.fullmatch(r"(?:documents?|information|AGENCY|us|it)", subj, re.I):
                return subj
    kws = sorted(m.keywords, key=lambda k: (-len(k), k))[:4]
    return " ".join(kws)


def _anchor_sentence(m: Mention) -> str:
    for s in sentences(m.text):
        if agencies(s) and INQUIRY_RE.search(s):
            return s
    return sentences(m.text)[0] if m.text else ""


def _outcome_sentence(text: str) -> str | None:
    for s in sentences(text):
        if (OUTCOME_RE.search(s) or SETTLEMENT_RE.search(s)) and (
                agencies(s) or INQUIRY_RE.search(s) or re.search(r"\baudits?\b", s)):
            if re.search(r"\b(?:could|may|might|if)\b", s) and not re.search(
                    r"\b(?:has|had|have|was|were)\b", s):
                continue  # hypothetical
            if re.search(r"\b(?:expected|intended|designed|subject\s+to)\s+(?:to\s+)?(?:resolve|settle|conclude|approval)", s, re.I):
                continue  # not yet an outcome
            if re.search(r"\bseek(?:s|ing)?\b|\bsought\b|\balleg(?:es|ing|ed)\b", s):
                continue  # relief asked for, not granted
            return s
    return None


def _base_form(form: str) -> str:
    return (form or "").split("/")[0].strip().upper()


def describe(t: Thread, cik: str, filings: list[dict]) -> dict:
    first = t.mentions[0]
    last_ms = t.last
    last = last_ms[0]
    ags = set()
    for m in t.mentions:
        ags |= m.agencies
    first_ags = set()
    for m in t.mentions:
        if m.filing_idx == first.filing_idx:
            first_ags |= m.agencies
    first_ags = first_ags or ags
    subject = _subject(first)
    # matter type from the sentence that announced the matter, then the first text
    mt = _matter_type(_anchor_sentence(first) or first.text, ags)
    if mt == "other":
        mt = _matter_type(" ".join(m.text for m in t.mentions[:3]), ags)
    noun = {"subpoena": "subpoena", "investigation": "inquiry", "litigation": "action", "other": "matter"}[mt]
    label = _agency_label(first_ags) or "Government"
    title = f"{label} {noun}: {subject}".strip(" :")
    title = excerpt(title, 120)
    anchor = normalise(_anchor_sentence(first))[:200]
    seen_forms = {_base_form(m.form) for m in t.mentions}
    comparable_later = [f for f in filings[t.last_idx + 1:] if _base_form(f.get("form", "")) in seen_forms]
    outcome = None
    for m in last_ms:
        outcome = outcome or _outcome_sentence(m.text)
    if outcome:
        status = "outcome_stated"
    else:
        # A matter disclosed only in annual reports is not "gone" because a
        # quarterly report came next. Compare only against later filings of a
        # form that has carried this matter before.
        status = "not_in_latest" if comparable_later else "mentioned_in_latest"

    # several chunks of one paragraph in a thread: one mention with the chunks joined
    merged: list[Mention] = []
    for m in t.mentions:
        if merged and merged[-1].paragraph_id == m.paragraph_id and merged[-1].filing_idx == m.filing_idx:
            p = merged[-1]
            merged[-1] = Mention(p.filing_idx, p.accession, p.form, p.filed_date, p.url, p.kind, p.paragraph_id,
                                 p.text + " " + m.text, p.paragraph, p.heading, normalise(p.text + " " + m.text),
                                 p.agencies | m.agencies, p.keywords | m.keywords, max(p.specificity, m.specificity),
                                 p.seed or m.seed)
        else:
            merged.append(m)
    mentions = []
    prev_norms = None
    for m in merged:
        group = [x for x in merged if x.filing_idx == m.filing_idx]
        norms = {x.norm for x in group}
        if m is not group[0]:
            ct = "same_filing"
        elif prev_norms is None:
            ct = "first_mention"
        elif norms == prev_norms:
            ct = "unchanged"
        else:
            ct = "modified"
        if m is group[-1]:
            prev_norms = norms
        mentions.append({"accession": m.accession, "paragraph_id": m.paragraph_id, "kind": m.kind,
                         "filed_date": m.filed_date, "change_type": ct, "text": m.text, "form": m.form,
                         "url": m.url})
    avg_link = sum(t.link_scores) / len(t.link_scores) if t.link_scores else 0.7
    conf = 0.45 * first.specificity + 0.35 * avg_link + 0.2 * (1.0 if len(first_ags) else 0.0)
    if len({m.filing_idx for m in t.mentions}) == 1:
        conf -= 0.1
    tid = stable_id("inq_", cik, first.accession, anchor)
    return {
        "id": tid, "cik": cik, "title": title, "matter_type": mt,
        "agency_or_court": "; ".join(sorted(ags, key=lambda a: _agency_label([a]))),
        "status": status, "first_accession": first.accession, "last_accession": last.accession,
        "first_date": first.filed_date, "last_date": last.filed_date, "anchor": anchor,
        "confidence": round(max(0.05, min(1.0, conf)), 3), "review": "rules",
        "outcome_text": outcome, "mentions": mentions,
        "next_filing": (comparable_later[0] if comparable_later else None),
    }


def build_threads(con, cik: str) -> list[dict]:
    filings, per_filing = collect_mentions(con, cik)
    threads = link(per_filing)
    out = [describe(t, cik, filings) for t in threads]
    # identical ids can only arise from duplicate anchors in one filing; keep the first
    seen, uniq = set(), []
    for d in out:
        if d["id"] in seen:
            continue
        seen.add(d["id"])
        uniq.append(d)
    uniq.sort(key=lambda d: (d["first_date"], d["id"]))
    return uniq


# ------------------------------------------------- labelled, merged threads

ABSENCE_NOTES = ("absent", "reworded_still_present", "merged_into_other_paragraph", "outcome_stated_elsewhere")
# a reviewer found the matter still in the next filing: it did not go quiet
NOT_QUIET_NOTES = {"reworded_still_present", "merged_into_other_paragraph"}


def mention_filings(con, cik: str) -> list[dict]:
    """The company's periodic filings that have a section mentions come from,
    in filing order (the sequence ``collect_mentions`` walks)."""
    return [dict(f) for f in store.company_filings(con, cik)
            if any(store.has_section(con, f["accession"], k) for k in MENTION_KINDS)]


def next_comparable_filing(filings: list[dict], mention_forms, last_accession: str) -> dict | None:
    """First filing after ``last_accession`` of a form that has carried the matter."""
    seen = {_base_form(f) for f in mention_forms}
    accs = [f["accession"] for f in filings]
    if last_accession not in accs:
        return None
    for f in filings[accs.index(last_accession) + 1:]:
        if _base_form(f.get("form", "")) in seen:
            return f
    return None


def _mention_rows(con, inquiry_id: str) -> list[dict]:
    return [dict(m) for m in con.execute(
        """SELECT m.*, f.form, f.url FROM inquiry_mentions m JOIN filings f ON f.accession = m.accession
           WHERE m.inquiry_id=? ORDER BY m.filed_date, m.accession, m.paragraph_id""", (inquiry_id,))]


def _recompute_change_types(ms: list[dict]) -> list[dict]:
    out = []
    prev = None
    i = 0
    while i < len(ms):
        j = i
        while j < len(ms) and ms[j]["accession"] == ms[i]["accession"]:
            j += 1
        group = ms[i:j]
        norms = {normalise(m["text"]) for m in group}
        for k, m in enumerate(group):
            if k:
                ct = "same_filing"
            elif prev is None:
                ct = "first_mention"
            else:
                ct = "unchanged" if norms == prev else "modified"
            out.append({**m, "change_type": ct})
        prev = norms
        i = j
    return out


def _thread_status(ms: list[dict], filings: list[dict]) -> tuple[str, str | None]:
    last_acc = ms[-1]["accession"]
    outcome = None
    for m in ms:
        if m["accession"] == last_acc:
            outcome = outcome or _outcome_sentence(m["text"])
    if outcome:
        return "outcome_stated", outcome
    nxt = next_comparable_filing(filings, [m["form"] for m in ms], last_acc)
    return ("not_in_latest" if nxt else "mentioned_in_latest"), None


def _agency_key(a: str):
    return _agency_label([a])


def resolved_threads(con, cik: str) -> list[dict]:
    """Threads as they are published: rule output with labels applied, groups
    joined by ``same_matter_as`` combined into one thread, dropped threads left
    out. A thread that is not merged keeps its rule status and mentions
    unchanged; a merged one gets the union of mentions and a recomputed status.

    ``same_matter_as`` is followed to the end of the chain within the company;
    a pointer to an unknown id or another company is ignored, and a thread
    whose chain runs into a cycle is not merged. The thread at the end of the chain (the root) gives the id,
    title, matter type, review and confidence. Dropping the root drops the
    whole group; dropping a member removes only its mentions."""
    rows = {r["id"]: dict(r) for r in con.execute("SELECT * FROM inquiries WHERE cik=?", (cik,))}

    def root_of(i):
        seen = [i]
        while True:
            nxt = rows[seen[-1]].get("same_matter_as")
            if not nxt or nxt not in rows:
                return seen[-1]
            if nxt in seen:
                return i  # a cycle: labels contradict each other, merge nothing
            seen.append(nxt)

    groups: dict[str, list[str]] = {}
    for i in sorted(rows):
        groups.setdefault(root_of(i), []).append(i)
    filings = None
    out = []
    for rid in sorted(groups, key=lambda r: (rows[r]["first_date"], r)):
        root = rows[rid]
        if root.get("dropped"):
            continue
        members = [rows[i] for i in groups[rid] if not rows[i].get("dropped")]
        members.sort(key=lambda r: (r["first_date"], r["id"]))
        if len(members) == 1:
            ms = _mention_rows(con, rid)
            t = {**root, "mentions": ms, "merged_from": []}
        else:
            filings = filings if filings is not None else mention_filings(con, cik)
            by_key = {}
            for mem in members:
                for m in _mention_rows(con, mem["id"]):
                    k = (m["accession"], m["paragraph_id"])
                    if k not in by_key or len(m["text"]) > len(by_key[k]["text"]):
                        by_key[k] = m
            ms = sorted(by_key.values(), key=lambda m: (m["filed_date"], m["accession"], m["paragraph_id"]))
            ms = _recompute_change_types(ms)
            status, outcome = _thread_status(ms, filings)
            if root["agency_or_court"] != root.get("rule_agency"):
                agency = root["agency_or_court"]  # labelled
            else:
                ags = {a for mem in members for a in (mem["agency_or_court"] or "").split("; ") if a}
                agency = "; ".join(sorted(ags, key=_agency_key))
            t = {**root, "mentions": ms, "status": status, "outcome_text": outcome, "agency_or_court": agency,
                 "first_accession": ms[0]["accession"], "first_date": ms[0]["filed_date"],
                 "last_accession": ms[-1]["accession"], "last_date": ms[-1]["filed_date"],
                 "merged_from": [m["id"] for m in members if m["id"] != rid]}
        # the absence note of the root, else of the member holding the last mention
        note_src = root if root.get("absence_note") else next(
            (m for m in members if m.get("absence_note") and m["last_accession"] == t["last_accession"]), None)
        note = note_src.get("absence_note") if note_src else None
        evidence = note_src.get("absence_evidence") if note_src else None
        verified = bool(note_src.get("absence_verified")) if note_src else False
        if t["status"] != "not_in_latest":
            note = evidence = None  # the matter is mentioned again; the note is moot
            verified = False
        elif note == "outcome_stated_elsewhere":
            t["status"] = "outcome_stated"
            t["outcome_text"] = evidence or t.get("outcome_text")
        t["absence_note"], t["absence_evidence"] = note, evidence
        # true only when a reviewer read the complete legal sections of the
        # later annual report (a verify packet), not just the closest paragraphs
        t["absence_verified"] = bool(verified and note)
        # Many filers repeat a matter only in the annual report and use 10-Qs
        # for updates, so absence from a 10-Q alone proves little. Record
        # whether a 10-K filed after the last mention also leaves it out.
        filings = filings if filings is not None else mention_filings(con, cik)
        accs = [f["accession"] for f in filings]
        later = filings[accs.index(t["last_accession"]) + 1:] if t["last_accession"] in accs else []
        t["absent_from_later_annual"] = any(_base_form(f.get("form", "")) == "10-K" for f in later)
        out.append(t)
    return out


def went_quiet(t: dict) -> bool:
    """Listed as "went quiet" only when an annual report filed after the last
    mention leaves the matter out, and no label says it is still there."""
    return (t["status"] == "not_in_latest" and t.get("absence_note") not in NOT_QUIET_NOTES
            and t.get("absent_from_later_annual", True))
