"""Small text helpers shared by the pipeline: normalisation, hashing, stable ids."""

from __future__ import annotations

import hashlib
import re
import unicodedata

_WS = re.compile(r"\s+")
_QUOTES = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "′": "'",
    "–": "-", "—": "-", "‒": "-", "−": "-", "‐": "-", "‑": "-",
    " ": " ", " ": " ", "​": "", " ": " ", "﻿": "",
    "•": "*", "●": "*", "·": "*",
})


def clean_text(s: str) -> str:
    """Display-safe cleanup: unify whitespace and typographic punctuation."""
    s = unicodedata.normalize("NFKC", s).translate(_QUOTES)
    return _WS.sub(" ", s).strip()


_NORM_PUNCT = re.compile(r"[^a-z0-9$%. ]+")


def normalise(s: str) -> str:
    """Normalised form used for exact-match hashing: lower case, no punctuation
    other than $ % and ., collapsed whitespace."""
    s = clean_text(s).lower()
    s = _NORM_PUNCT.sub(" ", s)
    s = re.sub(r"\.(?!\d)", " ", s)  # keep decimal points only
    return _WS.sub(" ", s).strip()


def norm_hash(s: str) -> str:
    return hashlib.sha1(normalise(s).encode("utf-8")).hexdigest()[:16]


def stable_id(prefix: str, *parts: object) -> str:
    key = "|".join("" if p is None else str(p) for p in parts)
    return prefix + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def cik10(cik: object) -> str:
    s = str(cik).strip()
    if s.upper().startswith("CIK"):
        s = s[3:]
    if not s.isdigit():
        raise ValueError(f"not a CIK: {cik!r}")
    return s.zfill(10)


def dashed_accession(acc: str) -> str:
    a = acc.replace("-", "").strip()
    if len(a) != 18 or not a.isdigit():
        raise ValueError(f"not an accession number: {acc!r}")
    return f"{a[:10]}-{a[10:12]}-{a[12:]}"


def excerpt(s: str, limit: int = 300) -> str:
    s = clean_text(s or "")
    if len(s) <= limit:
        return s
    cut = s[: limit - 1]
    sp = cut.rfind(" ")
    if sp > limit * 0.6:
        cut = cut[:sp]
    return cut.rstrip() + "…"


_ABBREV = (
    "U.S", "U.K", "U.N", "E.U", "Inc", "Co", "Corp", "Ltd", "L.P", "L.L.C", "LLC", "No", "Nos", "et al", "al",
    "Mr", "Ms", "Mrs", "Dr", "St", "v", "vs", "Jan", "Feb", "Mar", "Apr", "Jun", "Jul", "Aug", "Sep", "Sept",
    "Oct", "Nov", "Dec", "Cal", "Fla", "Ill", "Mass", "Tex", "N.Y", "N.J", "D.C", "S.D", "N.D", "E.D", "W.D",
    "C.D", "M.D", "Cir", "Supp", "F", "S.A", "N.V", "B.V", "A.G", "S.p.A", "Sec", "Art", "Ch", "Ct", "Inc.'s",
)
_ABBREV_RE = re.compile(r"\b(?:" + "|".join(re.escape(a) for a in sorted(_ABBREV, key=len, reverse=True)) + r")\.$")
_SPLIT_RE = re.compile(r"(?<=[.;!?])[\"')”]?\s+(?=[A-Z(\"“])")


def sentences(text: str) -> list[str]:
    """Split text into sentences, keeping abbreviations such as 'U.S.',
    'Inc.' and 'No.' inside their sentence."""
    out: list[str] = []
    buf = ""
    pos = 0
    for m in _SPLIT_RE.finditer(text):
        piece = text[pos:m.start()]
        pos = m.end()
        buf = (buf + " " + piece).strip() if buf else piece.strip()
        last = buf.split()[-1] if buf.split() else ""
        if _ABBREV_RE.search(buf) or re.fullmatch(r"(?:[A-Z]\.)+", last) and len(last) <= 4:
            continue
        out.append(buf)
        buf = ""
    tail = text[pos:].strip()
    buf = (buf + " " + tail).strip() if buf else tail
    if buf:
        out.append(buf)
    return out
