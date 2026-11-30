"""Rule 10b5-1 trading-plan monitor (idea 29).

Sources:
- Form 4 ownership XML: reporting owners, transactions, the ``aff10b5One``
  checkbox (on the form since April 2023), footnotes and remarks. Plan adoption
  dates are pulled from footnote/remarks text.
- Item 408(a) of Regulation S-K in 10-Q (Part II Item 5) and 10-K (Item 9B):
  inline XBRL ``ecd:`` facts when tagged, else a text fallback.

Derived records (export envelope, ``record_type: "plan"``):
``adopted`` and ``terminated`` from Item 408 (and from Form 4 footnotes when
no Item 408 record covers the same plan), and ``trade_under_plan`` for each
Form 4 that reports a transaction marked as made under a 10b5-1 plan.

Neutral computed fields: ``days_from_adoption`` on trades, and on the first
trade after an adoption a ``gap_under_90_days`` marker when the reporting
person is an officer or director and the gap is under 90 days. The rule's
cooling-off for officers and directors is the later of 90 days or two business
days after the periodic report for the quarter of adoption (capped at 120
days), so a short gap is a prompt to read the filing, not a finding.

Entry point for the pipeline: ``build_plans``.
"""

from __future__ import annotations

import re
from typing import Iterable

from .feeds_schema import (
    DATE_PATTERN, DocLoader, clean, days_between, duration_days, excerpt, filing_url,
    html_to_text, ix_facts, iter_filings, pad_cik, parse_date, parse_number, parse_xml_root,
    split_sentences, stable_id, write_ndjson,
)

__all__ = ["parse_form4", "parse_item408", "build_plans", "plan_records_from_form4",
           "plan_records_from_item408", "link_trades_to_adoptions", "write_ndjson"]

COOLING_OFF_DAYS = 90
FORM4_FORMS = {"4", "4/A"}
PERIODIC_FORMS = {"10-Q", "10-K", "10-Q/A", "10-K/A", "10-KT", "10-KT/A"}


# ================================================================ Form 4

def _t(el, path: str) -> str | None:
    if el is None:
        return None
    x = el.find(path)
    if x is None:
        return None
    v = x.find("value")
    node = v if v is not None else x
    txt = clean("".join(node.itertext()))
    return txt or None


def _fn_ids(el) -> list[str]:
    if el is None:
        return []
    return sorted({f.get("id") for f in el.iter("footnoteId") if f.get("id")})


def _bool01(s: str | None) -> bool | None:
    if s is None:
        return None
    s = s.strip().lower()
    if s in ("1", "true", "y", "yes"):
        return True
    if s in ("0", "false", "n", "no"):
        return False
    return None


_PLAN_RE = re.compile(r"10b5-?1|10b-5-?1|trading plan|trading arrangement", re.I)
_NOT_PLAN_RE = re.compile(r"not (?:made )?pursuant to (?:a )?(?:rule )?10b5-?1", re.I)
_ADOPT_RE = re.compile(
    r"(?:adopted|entered into|established|put in place|implemented)(?:\s+by\s+(?:the\s+)?"
    r"(?:reporting person|issuer|filer|[A-Z][\w.]*(?:\s+[A-Z][\w.]*){0,3}))?"
    r"(?:\s+(?:on|as of|effective))?\s+(" + DATE_PATTERN + r")", re.I)
_ADOPT_RE2 = re.compile(r"(?:dated|adoption date of|adopted)\s+(?:as of\s+)?(" + DATE_PATTERN + r")", re.I)


def plan_adoption_dates(text: str | None) -> list[str]:
    """Adoption dates stated in footnote/remarks text that mentions a 10b5-1 plan."""
    if not text or not _PLAN_RE.search(text):
        return []
    out = []
    for rx in (_ADOPT_RE, _ADOPT_RE2):
        for m in rx.finditer(text):
            d = parse_date(m.group(1))
            if d and d not in out:
                out.append(d)
    return out


def parse_form4(doc: bytes | str) -> dict | None:
    """Parse a Form 4 / 4/A ownership XML document. Returns None if not one."""
    root = parse_xml_root(doc)
    if root is None:
        return None
    if root.tag != "ownershipDocument":
        root = root.find(".//ownershipDocument")
        if root is None:
            return None
    footnotes = {f.get("id"): clean("".join(f.itertext())) for f in root.iter("footnote")}
    remarks = clean("".join(root.find("remarks").itertext())) if root.find("remarks") is not None else ""
    owners = []
    for ro in root.findall("reportingOwner"):
        rel = ro.find("reportingOwnerRelationship")
        owners.append({
            "cik": (ro.findtext("reportingOwnerId/rptOwnerCik") or "").strip() or None,
            "name": clean(ro.findtext("reportingOwnerId/rptOwnerName")),
            "is_director": bool(_bool01(rel.findtext("isDirector")) if rel is not None else False),
            "is_officer": bool(_bool01(rel.findtext("isOfficer")) if rel is not None else False),
            "is_ten_percent_owner": bool(_bool01(rel.findtext("isTenPercentOwner")) if rel is not None else False),
            "is_other": bool(_bool01(rel.findtext("isOther")) if rel is not None else False),
            "officer_title": clean(rel.findtext("officerTitle")) or None if rel is not None else None,
            "other_text": clean(rel.findtext("otherText")) or None if rel is not None else None,
        })
    aff = root.find("aff10b5One")
    aff10b5one = _bool01(aff.text) if aff is not None and aff.text else None
    txns = []
    for table, tag in (("non_derivative", "nonDerivativeTable/nonDerivativeTransaction"),
                       ("derivative", "derivativeTable/derivativeTransaction")):
        for i, tx in enumerate(root.findall(tag)):
            fids = _fn_ids(tx)
            price_txt = _t(tx, "transactionAmounts/transactionPricePerShare")
            shares_txt = _t(tx, "transactionAmounts/transactionShares")
            fn_text = " ".join(footnotes.get(f, "") for f in fids)
            plan_fn = bool(_PLAN_RE.search(fn_text)) and not _NOT_PLAN_RE.search(fn_text)
            txns.append({
                "table": table,
                "index": i,
                "security": _t(tx, "securityTitle"),
                "date": parse_date(_t(tx, "transactionDate")),
                "deemed_execution_date": parse_date(_t(tx, "deemedExecutionDate")),
                "form_type": (tx.findtext("transactionCoding/transactionFormType") or "").strip() or None,
                "code": (tx.findtext("transactionCoding/transactionCode") or "").strip() or None,
                "equity_swap": _bool01(tx.findtext("transactionCoding/equitySwapInvolved")),
                "shares": parse_number(shares_txt),
                "price": parse_number(price_txt),
                "price_missing": price_txt is None,
                "acquired_disposed": _t(tx, "transactionAmounts/transactionAcquiredDisposedCode"),
                "shares_owned_after": parse_number(_t(tx, "postTransactionAmounts/sharesOwnedFollowingTransaction")),
                "ownership": _t(tx, "ownershipNature/directOrIndirectOwnership"),
                "ownership_nature": _t(tx, "ownershipNature/natureOfOwnership"),
                "conversion_or_exercise_price": parse_number(_t(tx, "conversionOrExercisePrice")),
                "underlying_security": _t(tx, "underlyingSecurity/underlyingSecurityTitle"),
                "underlying_shares": parse_number(_t(tx, "underlyingSecurity/underlyingSecurityShares")),
                "footnote_ids": fids,
                "plan_footnote": plan_fn,
                "plan_adoption_dates": plan_adoption_dates(fn_text) if plan_fn else [],
            })
    doc_type = (root.findtext("documentType") or "").strip()
    remark_dates = plan_adoption_dates(remarks)
    for t in txns:
        t["under_plan"] = bool(aff10b5one) or t["plan_footnote"]
        if t["under_plan"] and not t["plan_adoption_dates"] and remark_dates:
            t["plan_adoption_dates"] = list(remark_dates)
    all_dates = sorted({d for t in txns for d in t["plan_adoption_dates"]} | set(remark_dates)
                       | {d for f in footnotes.values() for d in plan_adoption_dates(f)})
    return {
        "document_type": doc_type,
        "amendment": doc_type.endswith("/A"),
        "date_of_original_submission": parse_date(root.findtext("dateOfOriginalSubmission")),
        "period_of_report": parse_date(root.findtext("periodOfReport")),
        "issuer": {
            "cik": (root.findtext("issuer/issuerCik") or "").strip() or None,
            "name": clean(root.findtext("issuer/issuerName")),
            "symbol": clean(root.findtext("issuer/issuerTradingSymbol")) or None,
        },
        "owners": owners,
        "aff10b5one": aff10b5one,
        "transactions": txns,
        "footnotes": footnotes,
        "remarks": remarks or None,
        "plan_mentioned": bool(_PLAN_RE.search(" ".join(footnotes.values()) + " " + remarks)),
        "plan_adoption_dates": all_dates,
        "signature_date": parse_date(root.findtext("ownerSignature/signatureDate")),
    }


_ENTITY = re.compile(r"\b(?:trust|llc|l\.l\.c|lp|l\.p|inc|corp|corporation|fund|foundation|partners|"
                     r"holdings|company|co|ltd|plc|group|capital|management|associates|bank|n\.a)\b\.?", re.I)


def is_entity_name(name: str) -> bool:
    return bool(_ENTITY.search(name or ""))


def owner_display_name(name: str) -> str:
    """Form 4 names are 'LAST FIRST MIDDLE'; return 'First Middle Last' in title case.
    Entity owners (trusts, funds, companies) keep their order."""
    if is_entity_name(name):
        return " ".join(w.capitalize() if w.isupper() and len(w) > 3 else w for w in clean(name).split())
    toks = clean(name).replace(",", " ").split()
    if len(toks) < 2:
        return clean(name).title()
    suffix = [t for t in toks[1:] if t.upper().strip(".") in ("JR", "SR", "II", "III", "IV")]
    rest = [t for t in toks[1:] if t not in suffix]
    out = " ".join(rest + [toks[0]] + suffix)
    def cap(w: str) -> str:
        if w.upper().strip(".") in ("II", "III", "IV"):
            return w.upper()
        if w.isupper() or w.islower():
            return "-".join(p.capitalize() for p in w.split("-"))
        return w  # already mixed case (McAtee): keep the filer's spelling
    return " ".join(cap(w) for w in out.split())


def owner_role(o: dict) -> str:
    parts = []
    if o.get("officer_title"):
        parts.append(o["officer_title"])
    elif o.get("is_officer"):
        parts.append("Officer")
    if o.get("is_director"):
        parts.append("Director")
    if o.get("is_ten_percent_owner"):
        parts.append("10% owner")
    if o.get("is_other") and o.get("other_text"):
        parts.append(o["other_text"])
    return ", ".join(parts) or "Not stated"


_SUFFIX = {"jr", "sr", "ii", "iii", "iv"}


def person_key(name: str, form4: bool = False) -> str:
    """Matching key 'last|first' (lower case). Form 4 names are LAST FIRST MIDDLE."""
    if is_entity_name(name):
        return "entity|" + re.sub(r"[^a-z0-9]+", " ", clean(name).lower()).strip()
    toks = [t for t in re.findall(r"[A-Za-z][A-Za-z'\-]*", clean(name).lower())
            if t not in _SUFFIX and t not in ("mr", "ms", "mrs", "dr")]
    toks = [t for t in toks if len(t) > 1] or toks
    if not toks:
        return ""
    if form4:
        last, first = toks[0], (toks[1] if len(toks) > 1 else "")
    else:
        last, first = toks[-1], toks[0] if len(toks) > 1 else ""
    return f"{last}|{first}"


# ================================================================ Item 408

def _group_ecd(facts) -> tuple[list[dict], dict]:
    groups: dict[tuple, dict] = {}
    company: dict = {}
    for f in facts:
        if not f["name"].startswith("ecd:"):
            continue
        short = f["name"][4:]
        if not f["dims"]:
            company.setdefault(short, []).append(f)
            continue
        g = groups.setdefault(f["dims"], {"dims": f["dims"], "facts": {}})
        g["facts"].setdefault(short, []).append(f)
    # instant-context amounts share dims with the duration context, so they are
    # already in the same group.
    return list(groups.values()), company


def _first(g, name, key="value"):
    v = g["facts"].get(name)
    return v[0][key] if v else None


_EVENT_KEYS = ("Rule10b51ArrAdoptedFlag", "Rule10b51ArrTrmntdFlag", "NonRule10b51ArrAdoptedFlag",
               "NonRule10b51ArrTrmntdFlag", "TrdArrAdoptionDate", "TrdArrTerminationDate", "TrdArrIndName")


def _axis(g: dict, axis: str) -> str:
    for d in g["dims"]:
        if d.startswith(axis + "="):
            return d.split("=", 1)[1].split(":")[-1]
    return ""


def _norm_member(m: str) -> str:
    return re.sub(r"[^a-z]", "", re.sub(r"[A-Z]\.", "", m).lower())


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _merge_satellites(groups: list[dict]) -> list[dict]:
    """Filers spread one arrangement over several contexts: the plan facts on
    IndividualAxis (+ TradingArrAxis), the share amount on an instant context,
    sometimes split by share class, the text block on yet another member.
    Attach each group without plan facts ("satellite") to the plan group of the
    same individual; with several, the one whose arrangement member shares the
    longest prefix, preferring an adoption. Share amounts are summed."""
    plan = [g for g in groups if any(k in g["facts"] for k in _EVENT_KEYS)]
    sats = [g for g in groups if g not in plan]
    for sat in sats:
        ind = _axis(sat, "ecd:IndividualAxis")
        cands = [g for g in plan if _axis(g, "ecd:IndividualAxis") == ind] or \
            [g for g in plan if ind and _norm_member(_axis(g, "ecd:IndividualAxis")) == _norm_member(ind)]
        if not cands:
            continue
        arr = _axis(sat, "ecd:TradingArrAxis")
        cands.sort(key=lambda g: (-_common_prefix(_axis(g, "ecd:TradingArrAxis"), arr),
                                  0 if "TrdArrAdoptionDate" in g["facts"] or
                                  "Rule10b51ArrAdoptedFlag" in g["facts"] else 1))
        tgt = cands[0]
        for k, v in sat["facts"].items():
            if k == "TrdArrSecuritiesAggAvailAmt":
                tgt["facts"].setdefault(k, [])
                tgt["facts"][k] = tgt["facts"][k] + v
            else:
                tgt["facts"].setdefault(k, v)
    return plan


def _item408_xbrl(facts) -> dict | None:
    ecd = [f for f in facts if f["name"].startswith("ecd:") and (
        "10b51" in f["name"] or f["name"].startswith("ecd:TrdArr") or f["name"] == "ecd:MtrlTermsOfTrdArrTextBlock")]
    if not ecd:
        return None
    groups, company = _group_ecd(ecd)
    groups = _merge_satellites(groups)
    company_text = " ".join(f["text"] for f in company.get("MtrlTermsOfTrdArrTextBlock", []))
    all_names = [n for g in groups for n in [_first(g, "TrdArrIndName", "text")] if n]
    arrangements = []
    for g in groups:
        name = _first(g, "TrdArrIndName", "text")
        if not name and not any(k.startswith("TrdArr") or "10b51" in k for k in g["facts"]):
            continue
        r_adopt = _first(g, "Rule10b51ArrAdoptedFlag")
        r_term = _first(g, "Rule10b51ArrTrmntdFlag")
        n_adopt = _first(g, "NonRule10b51ArrAdoptedFlag")
        n_term = _first(g, "NonRule10b51ArrTrmntdFlag")
        adoption = _first(g, "TrdArrAdoptionDate")
        termination = _first(g, "TrdArrTerminationDate")
        textblock = _first(g, "MtrlTermsOfTrdArrTextBlock", "text") or ""
        if not textblock and name and company_text and name in company_text:
            # one shared text block for all individuals: take this person's segment
            start = company_text.index(name)
            pre = company_text.rfind("On ", 0, start)
            start = pre if 0 <= start - pre <= 40 else start
            ends = [company_text.find(o, start + len(name)) for o in all_names if o != name]
            ends = [e for e in ends if e > start]
            end = min(ends) if ends else len(company_text)
            seg_end = company_text.rfind("On ", start, end)
            textblock = company_text[start: seg_end if seg_end > start + len(name) else end]
        if r_adopt is True or n_adopt is True:
            plan_type = "rule_10b5_1" if r_adopt is True else "non_rule_10b5_1"
        elif r_term is True or n_term is True:
            plan_type = "rule_10b5_1" if r_term is True else "non_rule_10b5_1"
        elif re.search(r"10b5-?1", textblock) and not re.search(r"non-rule 10b5-?1", textblock, re.I):
            plan_type = "rule_10b5_1"
        else:
            plan_type = "unspecified"
        actions = []
        if r_term is True or n_term is True:
            actions.append("terminated")
        if r_adopt is True or n_adopt is True:
            actions.append("adopted")
        if not actions:
            # untagged action: infer from which dates are present
            if adoption:
                actions.append("adopted")
            elif termination:
                actions.append("terminated")
        amt = None
        for f in g["facts"].get("TrdArrSecuritiesAggAvailAmt", []):
            if f.get("value") is not None:
                amt = (amt or 0) + f["value"]
        dur_f = (g["facts"].get("TrdArrDuration") or [None])[0]
        expiration = _first(g, "TrdArrExpirationDate")
        exp_source = "xbrl" if expiration else None
        if not expiration and termination and "terminated" not in actions:
            expiration, exp_source = termination, "xbrl_termination_date_as_scheduled_end"
        if not expiration and textblock:
            em = _EXPIRE.search(textblock)
            if em and parse_date(em.group(1)) != adoption:
                expiration, exp_source = parse_date(em.group(1)), "text_block"
        for action in actions:
            date = termination if action == "terminated" and termination else adoption
            arrangements.append({
                "person": clean(name) or None,
                "title": clean(_first(g, "TrdArrIndTitle", "text")).strip(" ,") or None,
                "action": action,
                "plan_type": plan_type,
                "date": date if (date and re.match(r"\d{4}-", str(date))) else None,
                "adoption_date": adoption if adoption and re.match(r"\d{4}-", str(adoption)) else None,
                "termination_date": termination if termination and re.match(r"\d{4}-", str(termination)) else None,
                "expiration_date": expiration if expiration and re.match(r"\d{4}-", str(expiration)) else None,
                "duration_days": duration_days(dur_f["text"], dur_f["format"]) if dur_f else (
                    days_between(adoption, expiration) if adoption and expiration and
                    re.match(r"\d{4}-", str(adoption)) and re.match(r"\d{4}-", str(expiration)) else None),
                "duration_source": "xbrl" if dur_f else ("computed" if adoption and expiration else None),
                "aggregate_shares": amt,
                "expiration_source": exp_source,
                "text": excerpt(textblock, 300) or None,
                "method": "xbrl",
                # a termination date tagged without a terminated flag on an adoption
                # usually means the plan's scheduled end, not an early termination
                "termination_date_is_scheduled_end": bool(
                    action == "adopted" and termination and r_term is not True and n_term is not True),
            })
    flags = {k: v[0]["value"] for k, v in company.items() if k.endswith("Flag")}
    neg = (not arrangements and bool(flags) and all(v is False for k, v in flags.items()
                                                    if k in ("Rule10b51ArrAdoptedFlag", "Rule10b51ArrTrmntdFlag",
                                                             "NonRule10b51ArrAdoptedFlag", "NonRule10b51ArrTrmntdFlag")))
    return {"method": "xbrl", "arrangements": arrangements, "company_flags": flags,
            "negative_statement": neg}


_SECTION_START = re.compile(r"(?im)^\s*Item\s*(?:5|9B)\s*[.:\-]?\s*Other Information\b")
_SECTION_END = re.compile(r"(?im)^\s*(?:Item\s*(?:6|9C|10)\b|PART\s+III\b|SIGNATURES?\b)")
_NEGATIVE = re.compile(
    r"(?:\bno(?:ne of (?:the company'?s|our|its))?\s+(?:other\s+)?(?:directors?|officers?|"
    r"directors? or (?:executive )?officers?|officers? or directors?|executive officers?)"
    r"[^.]{0,200}?\b(?:adopted|terminated|modified)\b|"
    r"\bdid not (?:adopt|terminate|enter into)[^.]{0,200}?(?:10b5-?1|trading arrangement)|"
    r"there were no (?:other )?(?:rule 10b5-?1 )?trading arrangements[^.]{0,200}?(?:adopted|terminated)|"
    r"\bno (?:other )?(?:rule 10b5-?1 trading arrangements|written trading arrangements|"
    r"pre-existing trading plans)[^.]{0,200}?(?:adopted|terminated|modified))", re.I)
_ACTION = re.compile(r"\b(adopted|adopt(?:ion|s)?|entered into|terminated|termination|terminates|modified)\b", re.I)
_SHARES = re.compile(r"(?:up to|aggregate of|sale of|sell|purchase of)\s+(?:up to\s+|approximately\s+)?"
                     r"([\d,]{2,})\s+(?:shares|of the)", re.I)
_EXPIRE = re.compile(r"(?:terminat\w*|expir\w*|end\w*|until)\s+(?:on\s+)?(?:the earlier of\s+)?"
                     r"(?:the close of (?:market|trading) on\s+)?(?:on\s+)?(" + DATE_PATTERN + r")", re.I)


def item408_section(text: str) -> str | None:
    starts = list(_SECTION_START.finditer(text))
    # the table of contents also lists the heading: use the last occurrence with body text
    for m in reversed(starts):
        end = _SECTION_END.search(text, m.end())
        body = text[m.end(): end.start() if end else min(len(text), m.end() + 20000)]
        if len(body.strip()) > 40:
            return body
    # fallback: a heading anywhere
    m = re.search(r"(?im)^\s*(?:Insider Trading Arrangements|Rule 10b5-1 Trading (?:Plans|Arrangements)|"
                  r"Trading Arrangements)\b.*$", text)
    if m:
        end = _SECTION_END.search(text, m.end())
        return text[m.start(): end.start() if end else m.start() + 8000]
    return None


def _item408_text(text: str) -> dict:
    from .flags import _names_in  # same rule-based person-name finder as 5.02
    sec = item408_section(text)
    if sec is None:
        return {"method": "text", "section_found": False, "arrangements": [], "negative_statement": False}
    arrangements = []
    negative = False
    for s in split_sentences(sec):
        if _NEGATIVE.search(s):
            negative = True
            continue
        if not re.search(r"10b5-?1|trading (?:plan|arrangement)", s, re.I):
            continue
        if re.search(r"repurchase|buyback|the company (?:may|will) (?:purchase|repurchase)", s, re.I):
            continue
        act = _ACTION.search(s)
        names = [n for n in _names_in(s, set()) if n[3]]
        if not act or not names:
            continue
        verb = act.group(1).lower()
        action = "terminated" if verb.startswith("terminat") and not re.search(
            r"terminates on|terminate on|will terminate", s, re.I) else "adopted"
        if verb.startswith("modif"):
            action = "modified"
        nm = names[0]
        appos = re.match(r",\s*(?:the Company'?s |our |its |a |an |the )?(.{3,160}?),\s+(?:entered|adopted|"
                         r"terminated|modified|has|had|who|on)\b", s[nm[1]:]) or \
            re.match(r",\s*(?:the Company'?s |our |its |a |an |the )?([^,]{3,160}),", s[nm[1]:])
        dm = re.search(r"\bOn (" + DATE_PATTERN + r")", s) or re.search(r"\bon (" + DATE_PATTERN + r")", s)
        date = parse_date(dm.group(1)) if dm else None
        sh = _SHARES.search(s)
        # the plan's end date often sits in the next sentence
        tail = sec[sec.find(s):sec.find(s) + len(s) + 400]
        ex = _EXPIRE.search(tail[len(s):] if dm and _EXPIRE.search(s) and
                            parse_date(_EXPIRE.search(s).group(1)) == date else tail)
        exp = parse_date(ex.group(1)) if ex else None
        if exp == date:
            exp = None
        sh2 = sh or _SHARES.search(tail)
        arrangements.append({
            "person": nm[2],
            "title": clean(appos.group(1)) if appos else None,
            "action": action,
            "plan_type": "non_rule_10b5_1" if re.search(r"non-rule 10b5-?1", s, re.I) else
                         ("rule_10b5_1" if re.search(r"10b5-?1", s) else "unspecified"),
            "date": date,
            "adoption_date": date if action == "adopted" else None,
            "termination_date": date if action == "terminated" else None,
            "expiration_date": exp if action == "adopted" else None,
            "duration_days": days_between(date, exp) if action == "adopted" and date and exp else None,
            "aggregate_shares": parse_number(sh2.group(1)) if sh2 else None,
            "expiration_source": "text" if exp else None,
            "text": excerpt(s, 300),
            "method": "text",
            "termination_date_is_scheduled_end": False,
        })
    return {"method": "text", "section_found": True, "arrangements": arrangements,
            "negative_statement": negative and not arrangements,
            "negative_statement_present": negative}


def parse_item408(doc: bytes | str) -> dict:
    """Item 408(a) disclosure from a 10-Q/10-K. Prefers ecd: inline XBRL facts;
    falls back to text in Part II Item 5 / Item 9B.

    Returns {method: xbrl|text|none, arrangements: [...], negative_statement,
    company_flags?, text_check?}. ``negative_statement`` means the filing says
    no director or officer adopted or terminated an arrangement.
    """
    facts = ix_facts(doc, prefixes=("ecd:",))
    x = _item408_xbrl(facts)
    text = html_to_text(doc)
    t = _item408_text(text)
    if x is not None:
        x["text_check"] = {"section_found": t.get("section_found"),
                           "arrangements_found_by_text": len(t["arrangements"]),
                           "negative_statement_in_text": t.get("negative_statement_present", False)}
        if not x["arrangements"] and t.get("negative_statement_present"):
            x["negative_statement"] = True
        return x
    if t["arrangements"] or t.get("negative_statement_present"):
        return t
    return {"method": "none", "arrangements": [], "negative_statement": False,
            "section_found": t.get("section_found", False)}


# ================================================================ records

_HIGH_ROLE = re.compile(r"director|officer|chief|president|vice president|controller|"
                        r"general counsel|secretary|treasurer|chair", re.I)


def _plan_record(cik, company_name, person, role, event, date, row, detail, extra=""):
    acc = row["accessionNumber"]
    return {
        "record_type": "plan",
        "id": stable_id("pln_", cik, acc, event, person_key(person), date, extra),
        "cik": cik,
        "company_name": company_name,
        "person": person,
        "role": role,
        "event": event,
        "date": date,
        "accession": acc,
        "form": row["form"],
        "url": filing_url(cik, acc, row.get("primaryDocument")),
        "detail": detail,
        "excerpt": excerpt(detail.get("text") or ""),
        "review": "rules",
    }


def normalize_plan_records(recs: list[dict]) -> list[dict]:
    """A filing cannot report a termination that has not happened yet. When a
    "terminated" record carries a date after its own filing date, that date is
    the plan's scheduled end: the record becomes an adoption (dated at the
    adoption date) with the end date kept as the expiration, or is left out when
    no adoption date is known or the adoption is already recorded."""
    out, seen = [], set()
    for r in recs:
        if r.get("event") == "adopted":
            seen.add((r.get("cik"), (r.get("detail") or {}).get("person_key"), r.get("date")))
    for r in recs:
        det = r.get("detail") or {}
        filed = det.get("filed") or ""
        if r.get("event") == "terminated" and filed and (r.get("date") or "") > filed:
            adopted = det.get("adoption_date")
            key = (r.get("cik"), det.get("person_key"), adopted)
            if not adopted or adopted > filed or key in seen:
                continue
            seen.add(key)
            det = {**det, "expiration_date": det.get("expiration_date") or r["date"],
                   "expiration_source": det.get("expiration_source") or "termination_date_after_filing",
                   "termination_date": None, "termination_date_is_scheduled_end": True}
            r = {**r, "event": "adopted", "date": adopted, "detail": det}
        out.append(r)
    return out


def plan_records_from_item408(cik, company_name, row, parsed: dict) -> list[dict]:
    cik = pad_cik(cik)
    out = []
    for a in parsed.get("arrangements", []):
        if a["action"] not in ("adopted", "terminated"):
            continue
        person = a["person"] or "Not named"
        date = a["date"] or row.get("reportDate") or row["filingDate"]
        detail = {k: a.get(k) for k in ("plan_type", "adoption_date", "termination_date", "expiration_date",
                                    "duration_days", "aggregate_shares", "expiration_source", "method",
                                    "termination_date_is_scheduled_end", "text")}
        detail.update({"source": "item_408", "period": row.get("reportDate") or None,
                       "filed": row["filingDate"],
                       "date_is_period_end": not a["date"],
                       "person_key": person_key(person)})
        out.append(_plan_record(cik, company_name, person, a["title"], a["action"], date, row, detail,
                                extra=a.get("plan_type", "")))
    return out


def plan_records_from_form4(cik, company_name, row, parsed: dict) -> list[dict]:
    """trade_under_plan records (one per owner per Form 4 with plan transactions)
    and adopted records for adoption dates stated in footnotes."""
    cik = pad_cik(cik)
    out = []
    plan_txns = [t for t in parsed["transactions"] if t["under_plan"]]
    for o in parsed["owners"]:
        person = owner_display_name(o["name"])
        role = owner_role(o)
        pk = person_key(o["name"], form4=True)
        if plan_txns:
            first_date = min(t["date"] for t in plan_txns if t["date"]) if any(t["date"] for t in plan_txns) else None
            adoption_dates = sorted({d for t in plan_txns for d in t["plan_adoption_dates"]})
            detail = {
                "source": "form4",
                "aff10b5one": parsed["aff10b5one"],
                "plan_identified_by": "aff10b5One checkbox" if parsed["aff10b5one"] else "footnote text",
                "adoption_dates_in_filing": adoption_dates,
                "transactions": [{k: t[k] for k in ("table", "security", "date", "code", "shares", "price",
                                                    "acquired_disposed", "ownership", "shares_owned_after")}
                                 for t in plan_txns],
                "amendment": parsed["amendment"],
                "owner_cik": o["cik"],
                "is_officer": o["is_officer"], "is_director": o["is_director"],
                "person_key": pk,
                "text": next((parsed["footnotes"].get(f) for t in plan_txns for f in t["footnote_ids"]
                              if _PLAN_RE.search(parsed["footnotes"].get(f, ""))), None)
                        or parsed.get("remarks") or "Form 4 transaction(s) marked as made under a Rule 10b5-1 plan.",
            }
            out.append(_plan_record(cik, company_name, person, role, "trade_under_plan",
                                    first_date or row["filingDate"], row, detail, extra=o["cik"] or ""))
        for d in parsed["plan_adoption_dates"]:
            src = next((v for v in parsed["footnotes"].values() if d in plan_adoption_dates(v)),
                       parsed.get("remarks") or "")
            out.append(_plan_record(cik, company_name, person, role, "adopted", d, row, {
                "source": "form4_footnote", "plan_type": "rule_10b5_1", "adoption_date": d,
                "person_key": pk, "owner_cik": o["cik"], "text": src}, extra="form4"))
    return out


def link_trades_to_adoptions(records: list[dict]) -> list[dict]:
    """Compute days from adoption to trades and the first trade after each adoption.

    Adoption candidates for a trade: adoption dates stated in the same Form 4,
    else the latest Item 408 / Form 4 adoption on or before the trade date for the
    same person (matched by 'last|first' name key, or by last name when that
    is unique within the company). Also drops Form 4 footnote adoptions that an
    Item 408 adoption already covers (same person and date).
    """
    adoptions: dict[str, list[dict]] = {}
    for r in records:
        if r["event"] == "adopted":
            adoptions.setdefault(r["detail"]["person_key"], []).append(r)
    last_index: dict[str, set[str]] = {}
    for k in adoptions:
        last_index.setdefault(k.split("|")[0], set()).add(k)

    def find_adoptions(pk):
        if pk in adoptions:
            return adoptions[pk]
        last = pk.split("|")[0]
        ks = last_index.get(last, set())
        return adoptions[next(iter(ks))] if len(ks) == 1 else []

    # drop duplicate form4-footnote adoptions
    keep = []
    seen = {(r["detail"]["person_key"], r["date"]) for r in records
            if r["event"] == "adopted" and r["detail"]["source"] == "item_408"}
    for r in records:
        if r["event"] == "adopted" and r["detail"]["source"] == "form4_footnote" and \
                (r["detail"]["person_key"], r["date"]) in seen:
            continue
        keep.append(r)
    records = keep

    trades = sorted([r for r in records if r["event"] == "trade_under_plan"],
                    key=lambda r: (r["date"], r["accession"]))
    first_seen: dict[tuple, str] = {}
    for t in trades:
        d = t["detail"]
        cands = d.get("adoption_dates_in_filing") or []
        adoption = None
        how = None
        if cands:
            prior = [c for c in cands if c <= t["date"]]
            adoption = max(prior) if prior else None
            how = "stated_in_form4"
        if adoption is None:
            prior = [a for a in find_adoptions(d["person_key"]) if a["date"] and a["date"] <= t["date"]]
            if prior:
                a = max(prior, key=lambda a: a["date"])
                adoption, how = a["date"], f"matched_{a['detail']['source']}"
                d["matched_adoption_id"] = a["id"]
        d["adoption_date"] = adoption
        d["adoption_match"] = how
        d["days_from_adoption"] = days_between(adoption, t["date"]) if adoption else None
        key = (d["person_key"], adoption)
        is_first = adoption is not None and key not in first_seen
        if is_first:
            first_seen[key] = t["id"]
        d["first_trade_after_adoption"] = is_first
        insider = bool(d.get("is_officer") or d.get("is_director") or _HIGH_ROLE.search(t.get("role") or ""))
        d["gap_under_90_days"] = bool(is_first and insider and d["days_from_adoption"] is not None
                                      and d["days_from_adoption"] < COOLING_OFF_DAYS)
    # copy first-trade info back to adoption records
    by_id = {r["id"]: r for r in records}
    for t in trades:
        d = t["detail"]
        if d.get("first_trade_after_adoption") and d.get("matched_adoption_id") in by_id:
            a = by_id[d["matched_adoption_id"]]["detail"]
            a["first_trade_date"] = t["date"]
            a["days_to_first_trade"] = d["days_from_adoption"]
            a["gap_under_90_days"] = d["gap_under_90_days"]
    return records


def dedupe_item408(records: list[dict]) -> list[dict]:
    """The same arrangement can be reported twice (a 10-K/A, or a 10-K that repeats
    a quarter). Keep the earliest filing's record per (person, event, date, plan
    type) and list the later accessions in ``detail.also_reported_in``."""
    first: dict[tuple, dict] = {}
    out = []
    for r in sorted(records, key=lambda r: (r.get("detail", {}).get("filed") or "", r["accession"])):
        d = r["detail"]
        if d.get("source") != "item_408" or d.get("date_is_period_end"):
            out.append(r)
            continue
        k = (d["person_key"], r["event"], r["date"], d.get("plan_type"))
        if k in first:
            first[k]["detail"].setdefault("also_reported_in", []).append(r["accession"])
            continue
        first[k] = r
        out.append(r)
    return out


def build_plans(cik, company_name: str, submissions: dict, load_document: DocLoader,
                pages: Iterable[dict] | None = None, since: str | None = None,
                stats: dict | None = None) -> list[dict]:
    """All plan records for one company.

    ``load_document(accession)`` returns the raw primary document: the Form 4
    ownership XML for forms 4 and 4/A, the HTML/iXBRL document for 10-Q/10-K.
    Filings it cannot supply (returns None) are skipped. ``since`` limits by
    filing date. ``stats``, when given, is filled with parse counts.
    """
    cik = pad_cik(cik)
    st = stats if stats is not None else {}
    st.update({"form4_seen": 0, "form4_parsed": 0, "form4_aff10b5one_true": 0,
               "form4_plan_footnote": 0, "form4_adoption_dates": 0,
               "periodic_seen": 0, "periodic_parsed": 0, "item408": []})
    records: list[dict] = []
    for row in iter_filings(submissions, pages):
        if since and row["filingDate"] < since:
            continue
        form = row["form"]
        if form not in FORM4_FORMS and form not in PERIODIC_FORMS:
            continue
        try:
            doc = load_document(row["accessionNumber"])
        except Exception:
            doc = None
        if form in FORM4_FORMS:
            st["form4_seen"] += 1
            if not doc:
                continue
            p = parse_form4(doc)
            if p is None:
                continue
            st["form4_parsed"] += 1
            st["form4_aff10b5one_true"] += 1 if p["aff10b5one"] else 0
            st["form4_plan_footnote"] += 1 if any(t["plan_footnote"] for t in p["transactions"]) else 0
            st["form4_adoption_dates"] += len(p["plan_adoption_dates"])
            records.extend(plan_records_from_form4(cik, company_name, row, p))
        else:
            st["periodic_seen"] += 1
            if not doc:
                continue
            p = parse_item408(doc)
            st["periodic_parsed"] += 1
            st["item408"].append({"accession": row["accessionNumber"], "form": form,
                                  "filed": row["filingDate"], "method": p["method"],
                                  "arrangements": len(p["arrangements"]),
                                  "negative_statement": p.get("negative_statement", False)})
            records.extend(plan_records_from_item408(cik, company_name, row, p))
    records = dedupe_item408(records)
    records = link_trades_to_adoptions(records)
    uniq = {}
    for r in records:
        uniq.setdefault(r["id"], r)
    return sorted(uniq.values(), key=lambda r: (r["date"] or "", r["accession"], r["event"], r["id"]))
