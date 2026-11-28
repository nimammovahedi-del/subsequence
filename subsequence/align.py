"""Paragraph alignment between two versions of the same section.

1. Exact matches on the normalised-text hash (a paragraph that only moved is
   ignored).
2. Remaining paragraphs are paired by fuzzy similarity (rapidfuzz), best pair
   first, one-to-one. Ties break on position so the result is deterministic.
3. Paired paragraphs are ``modified``; unpaired old ones ``removed``; unpaired
   new ones ``added``.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz
from rapidfuzz.process import cdist

from .textutil import normalise

PAIR_THRESHOLD = 60.0  # minimum pairing score (0-100)


@dataclass(frozen=True)
class Change:
    change_type: str  # added | removed | modified
    old_ord: int | None
    new_ord: int | None
    old_text: str | None
    new_text: str | None
    similarity: float | None  # 0-1, for modified only


def align(old: list[str], new: list[str], threshold: float = PAIR_THRESHOLD) -> list[Change]:
    on = [normalise(t) for t in old]
    nn = [normalise(t) for t in new]

    # 1. exact matches (multiset, in order)
    by_hash = defaultdict(list)
    for i, h in enumerate(on):
        by_hash[h].append(i)
    used_old: set[int] = set()
    used_new: set[int] = set()
    for j, h in enumerate(nn):
        lst = by_hash.get(h)
        if lst:
            i = lst.pop(0)
            used_old.add(i)
            used_new.add(j)
    for i, h in enumerate(on):
        if not h:
            used_old.add(i)
    for j, h in enumerate(nn):
        if not h:
            used_new.add(j)

    rest_old = [i for i in range(len(old)) if i not in used_old]
    rest_new = [j for j in range(len(new)) if j not in used_new]

    # 2. fuzzy pairing
    pairs = []
    if rest_old and rest_new:
        a = [on[i] for i in rest_old]
        b = [nn[j] for j in rest_new]
        r = cdist(a, b, scorer=fuzz.ratio, workers=1)
        tso = cdist(a, b, scorer=fuzz.token_sort_ratio, workers=1)
        ts = cdist(a, b, scorer=fuzz.token_set_ratio, workers=1)
        cands = []
        for x, i in enumerate(rest_old):
            for y, j in enumerate(rest_new):
                la, lb = len(on[i]), len(nn[j])
                s = max(float(r[x][y]), float(tso[x][y]))
                if min(la, lb) >= 0.6 * max(la, lb):
                    # token-set similarity only between paragraphs of comparable length,
                    # otherwise any short paragraph is a "subset" of a long one
                    s = max(s, 0.9 * float(ts[x][y]))
                elif min(la, lb) >= 150 and ts[x][y] >= 70:
                    # one paragraph split into several (or merged): the shorter text
                    # appears almost verbatim inside the longer one
                    s = max(s, 0.9 * fuzz.partial_ratio(on[i], nn[j]) if la < lb else
                            0.9 * fuzz.partial_ratio(nn[j], on[i]))
                if s >= threshold:
                    # very short paragraphs need a much closer match
                    if min(len(on[i]), len(nn[j])) < 40 and r[x][y] < 80:
                        continue
                    cands.append((-s, abs(i / max(len(old), 1) - j / max(len(new), 1)), i, j, float(r[x][y])))
        cands.sort()
        for _neg, _dist, i, j, ratio in cands:
            if i in used_old or j in used_new:
                continue
            used_old.add(i)
            used_new.add(j)
            pairs.append((i, j, ratio / 100.0))

    out: list[Change] = []
    for i, j, sim in pairs:
        out.append(Change("modified", i, j, old[i], new[j], round(sim, 4)))
    for i in range(len(old)):
        if i not in used_old:
            out.append(Change("removed", i, None, old[i], None, None))
    for j in range(len(new)):
        if j not in used_new:
            out.append(Change("added", None, j, None, new[j], None))
    out.sort(key=lambda c: (c.new_ord if c.new_ord is not None else (c.old_ord if c.old_ord is not None else 0),
                            {"removed": 0, "modified": 1, "added": 2}[c.change_type],
                            c.old_ord if c.old_ord is not None else -1))
    return out


def exact_matches(old: list[str], new: list[str]) -> dict[int, int]:
    """new index -> old index for paragraphs whose normalised text is identical."""
    by_hash = defaultdict(list)
    for i, t in enumerate(old):
        by_hash[normalise(t)].append(i)
    out = {}
    for j, t in enumerate(new):
        lst = by_hash.get(normalise(t))
        if lst:
            out[j] = lst.pop(0)
    return out


def comparison_pairs(filings: list[dict], kind: str, has_section) -> list[tuple[dict, dict]]:
    """Consecutive (previous, current) filing pairs for one company and kind.

    ``filings`` are dicts with accession/form/filed_date/report_date, sorted
    chronologically. Legal proceedings and contingencies compare with the
    previous filing of any periodic form that has the section; risk factors
    compare a 10-K with the prior 10-K only.
    """
    fl = sorted(filings, key=lambda f: (f["filed_date"], f["report_date"] or "", f["accession"]))
    if kind == "risk_factors":
        fl = [f for f in fl if f["form"].startswith("10-K")]
    fl = [f for f in fl if has_section(f["accession"], kind)]
    return list(zip(fl, fl[1:]))
