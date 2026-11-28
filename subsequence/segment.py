"""Section segmentation for 10-K and 10-Q primary documents.

Extracts three section kinds as clean paragraph lists:

- ``legal_proceedings``: 10-K Part I Item 3, 10-Q Part II Item 1
- ``risk_factors``: Item 1A (10-K Part I, 10-Q Part II)
- ``contingencies``: the commitments-and-contingencies / legal matters note

The document is flattened into a list of blocks (one per paragraph-level
element or table), with the inline XBRL text-block concepts that cover each
block. Sections are then found by, in order of preference:

- ``ixbrl:<concept>``: inline XBRL text block tags (contingencies only)
- ``item_heading``: an "Item N. Title" heading; when a heading occurs more
  than once (table of contents, page headers) the occurrence with the most
  content before the next heading wins
- ``toc_link``: a table-of-contents link whose target anchor starts the section
- ``note_heading``: a note heading such as "Note 22 - Legal Proceedings"
  (contingencies fallback)
- ``title_heading``: a bare heading "Legal Proceedings" without an item number

A legal-proceedings section that only points elsewhere ("see Note 21") is
recorded with ``xref`` set (the referenced note), so downstream code relies on
the contingencies note for the substance.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

import lxml.html

from .textutil import clean_text

KINDS = ("legal_proceedings", "risk_factors", "contingencies")

BLOCK_TAGS = {
    "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "center",
    "dd", "dt", "pre", "ul", "ol", "section", "article", "body", "font_block",
}
SKIP_TAGS = {"script", "style", "head", "title", "ix:header", "noscript"}

# Preference order for the contingencies note; first concept found wins.
CONTINGENCY_CONCEPTS = (
    "us-gaap:LegalMattersAndContingenciesTextBlock",
    "us-gaap:LossContingencyDisclosures",
    "us-gaap:CommitmentsAndContingenciesDisclosureTextBlock",
    "us-gaap:CommitmentsContingenciesAndGuaranteesTextBlock",
    "us-gaap:ContingenciesDisclosureTextBlock",
)


@dataclass
class Block:
    text: str
    labels: frozenset = frozenset()
    anchors: tuple = ()
    hrefs: tuple = ()
    is_table: bool = False
    bold: bool = False
    page_break: bool = False  # a page break occurs right before this block


@dataclass
class Section:
    kind: str
    paragraphs: list
    method: str
    heading: str = ""
    xref: str | None = None
    start_block: int = -1

    @property
    def text(self) -> str:
        return "\n\n".join(self.paragraphs)

    @property
    def char_len(self) -> int:
        return sum(len(p) for p in self.paragraphs)


@dataclass
class SegmentResult:
    form: str
    sections: dict = field(default_factory=dict)  # kind -> Section
    notes: list = field(default_factory=list)


# ---------------------------------------------------------------- flattening

_BOLD_RE = re.compile(r"font-weight\s*:\s*(bold|[6-9]00)", re.I)
_HIDDEN_RE = re.compile(r"display\s*:\s*none", re.I)
_PB_RE = re.compile(r"page-break-(before|after)\s*:\s*always|break-(before|after)\s*:\s*page", re.I)


class _Flattener:
    def __init__(self, root, cont=None, active=None):
        self.blocks: list[Block] = []
        self._buf: list[str] = []
        self._bold_chars = 0
        self._chars = 0
        self._active: list[str] = list(active or [])
        self._labels: set = set(self._active)
        self._anchors: list = []
        self._hrefs: list = []
        self._pending_break = False
        self._cont = cont if cont is not None else self._continuations(root)

    @staticmethod
    def _continuations(root) -> dict:
        """Map ix:continuation id -> text block concept name."""
        heads = {}
        conts = {}
        for el in root.iter():
            tag = el.tag if isinstance(el.tag, str) else ""
            if tag == "ix:nonnumeric":
                nxt = el.get("continuedat")
                name = el.get("name") or ""
                if nxt and _is_textblock(name):
                    heads[nxt] = name
            elif tag == "ix:continuation":
                conts[el.get("id")] = el.get("continuedat")
        out = {}
        for start, name in heads.items():
            cur, seen = start, set()
            while cur and cur not in seen:
                seen.add(cur)
                out[cur] = name
                cur = conts.get(cur)
        return out

    def flush(self, is_table=False):
        text = clean_text("".join(self._buf))
        if text:
            self.blocks.append(Block(
                text=text,
                labels=frozenset(self._labels),
                anchors=tuple(self._anchors),
                hrefs=tuple(self._hrefs),
                is_table=is_table,
                bold=self._chars > 0 and self._bold_chars >= 0.6 * self._chars,
                page_break=self._pending_break,
            ))
            self._pending_break = False
            self._anchors = []
            self._hrefs = []
        self._buf = []
        self._labels = set(self._active)
        self._bold_chars = 0
        self._chars = 0

    def _add_text(self, s: str, bold: bool):
        if not s:
            return
        self._buf.append(s)
        n = len(s.strip())
        if n:
            self._chars += n
            if bold:
                self._bold_chars += n
            self._labels.update(self._active)

    def walk(self, el, bold=False, in_table=False):
        tag = el.tag if isinstance(el.tag, str) else None
        if tag is None:  # comment / PI
            if el.tail:
                self._add_text(el.tail, bold)
            return
        if tag in SKIP_TAGS:
            if el.tail:
                self._add_text(el.tail, bold)
            return
        style = el.get("style") or ""
        if _HIDDEN_RE.search(style):
            if el.tail:
                self._add_text(el.tail, bold)
            return
        pushed = False
        if tag == "ix:nonnumeric" and _is_textblock(el.get("name") or ""):
            self._active.append(el.get("name"))
            pushed = True
        elif tag == "ix:continuation" and el.get("id") in self._cont:
            self._active.append(self._cont[el.get("id")])
            pushed = True
        if pushed:
            self._labels.update(self._active)
        if _PB_RE.search(style) or tag == "hr":
            if not in_table:
                self.flush()
            self._pending_break = True
        my_bold = bold or tag in ("b", "strong") or bool(_BOLD_RE.search(style)) or tag in ("h1", "h2", "h3", "h4")
        if style and re.search(r"font-weight\s*:\s*(normal|[1-5]00)", style, re.I):
            my_bold = False
        if el.get("id"):
            self._anchors.append(el.get("id"))
        if el.get("name") and tag == "a":
            self._anchors.append(el.get("name"))
        if tag == "a" and (el.get("href") or "").startswith("#"):
            self._hrefs.append(el.get("href")[1:])

        if tag == "table" and not in_table:
            self.flush()
            self._table(el, my_bold)
            self.flush()
        elif tag == "br":
            self._add_text(" ", my_bold)
        else:
            is_block = tag in BLOCK_TAGS and not in_table
            if is_block:
                self.flush()
            if el.text:
                self._add_text(el.text, my_bold)
            for child in el:
                self.walk(child, my_bold, in_table)
            if is_block:
                self.flush()
        if pushed:
            self._active.pop()
        if el.tail:
            self._add_text(el.tail, bold)

    def _table(self, table, bold):
        """One block per table: cells joined by ' | ', rows by newlines.

        Single-cell or text-like tables (used for layout) become ordinary
        blocks, one per row.
        """
        rows = []
        for tr in table.iter("tr"):
            cells = []
            for td in tr:
                if not isinstance(td.tag, str) or td.tag not in ("td", "th"):
                    continue
                sub = _Flattener(None, cont=self._cont, active=self._active)
                sub.walk_children(td, bold)
                sub.flush()
                txt = " ".join(b.text for b in sub.blocks).strip()
                cbold = any(b.bold for b in sub.blocks)
                labels = set()
                for b in sub.blocks:
                    labels |= b.labels
                    self._anchors.extend(b.anchors)
                    self._hrefs.extend(b.hrefs)
                if txt:
                    cells.append((txt, cbold, labels))
            if cells:
                rows.append(cells)
        if not rows:
            return
        ncols = max(len(r) for r in rows)
        textual = ncols <= 2 and not any(
            re.fullmatch(r"[\s$()%.,\-\d]+", c[0]) for r in rows for c in r[1:]
        ) and sum(len(c[0]) for r in rows for c in r) > 200
        if ncols == 1 or textual or _is_heading_row(rows):
            # layout table: each row is its own block
            for cells in rows:
                self._buf = [" ".join(c[0] for c in cells)]
                self._chars = sum(len(c[0]) for c in cells)
                self._bold_chars = sum(len(c[0]) for c in cells if c[1])
                for c in cells:
                    self._labels |= c[2]
                self.flush()
            return
        lines = [" | ".join(c[0] for c in cells) for cells in rows]
        labels = set()
        for cells in rows:
            for c in cells:
                labels |= c[2]
        self._buf = ["\n".join(lines)]
        self._labels |= labels
        text = "\n".join(lines)
        self._chars = len(text)
        self.blocks.append(Block(
            text="\n".join(clean_text(x) for x in lines),
            labels=frozenset(self._labels),
            anchors=tuple(self._anchors), hrefs=tuple(self._hrefs),
            is_table=True, bold=False, page_break=self._pending_break,
        ))
        self._pending_break = False
        self._anchors, self._hrefs, self._buf = [], [], []
        self._labels = set(self._active)

    def walk_children(self, el, bold):
        if el.text:
            self._add_text(el.text, bold)
        for child in el:
            self.walk(child, bold, in_table=False)


def _is_heading_row(rows) -> bool:
    """A table whose single row looks like 'Item 3. | Legal Proceedings'."""
    if len(rows) != 1:
        return False
    joined = " ".join(c[0] for c in rows[0])
    return bool(ITEM_RE.match(joined)) or bool(NOTE_RE.match(joined))


def _is_textblock(name: str) -> bool:
    return name.endswith("TextBlock") or name.endswith("LossContingencyDisclosures")


def flatten(html: bytes | str) -> list[Block]:
    if isinstance(html, str):
        html = html.encode("utf-8")
    root = lxml.html.fromstring(html)
    f = _Flattener(root)
    body = root.find("body")
    f.walk(body if body is not None else root)
    f.flush()
    return _clean_blocks(f.blocks)


# ------------------------------------------------------- headers and footers

_PAGENUM_RE = re.compile(
    r"^(?:page\s*)?(?:[-–—]\s*)?(?:[a-z]{0,2}-?\s?\d{1,3}|[ivxlc]{1,6})(?:\s*[-–—])?$", re.I)
_TOC_RE = re.compile(r"^(?:back to |return to )?(?:table of contents|index|toc)\.?$"
                     r"|^\(?unaudited\)?$|^\((?:dollars|amounts|in)\b[^)]{0,80}\)$", re.I)
_FORM_FOOTER_RE = re.compile(
    r"(?:\b(?:form\s+)?10-?[kq]\b.*\b\d{1,3}\s*$|^\s*\d{1,3}\b.*\b(?:form\s+)?10-?[kq]\b)", re.I)


def _clean_blocks(blocks: list[Block]) -> list[Block]:
    """Drop page numbers, running headers/footers and TOC back-links; rejoin
    paragraphs split by a page break."""
    counts = Counter(_shape(b.text) for b in blocks if len(b.text) < 120 and "\n" not in b.text)
    out: list[Block] = []
    carry_break = False
    for i, b in enumerate(blocks):
        t = b.text
        drop = False
        if _PAGENUM_RE.match(t) or _TOC_RE.match(t):
            drop = True
        elif len(t) < 200 and _CONTINUED_RE.search(t):
            drop = True  # "Item 1A. RISK FACTORS (Continued)" running header
        elif len(t) < 120 and "\n" not in t and _FORM_FOOTER_RE.search(t) and re.search(r"\|", t):
            drop = True  # "Company | 2024 Form 10-K | 45"
        elif len(t) < 100 and "\n" not in t and _near_break(blocks, i) and \
                re.search(r"\b(?:form\s+)?10-?[kq]\b", t, re.I) and not ITEM_RE.match(t) and not t.endswith("."):
            drop = True  # "Company | 2024 Form 10-K" running header
        elif len(t) < 120 and "\n" not in t and counts[_shape(t)] >= 3 and _near_break(blocks, i) and \
                not (ITEM_RE.match(t) and not b.is_table):
            drop = True  # running header or footer
        elif len(t) < 100 and re.match(r"^.{0,60}\|\s*\d{1,3}$", t):
            drop = True
        if drop:
            carry_break = carry_break or b.page_break or True
            continue
        if carry_break and out and _continues(out[-1], b):
            prev = out[-1]
            out[-1] = Block(prev.text + " " + t, prev.labels | b.labels, prev.anchors + b.anchors,
                            prev.hrefs + b.hrefs, False, prev.bold and b.bold, prev.page_break)
            carry_break = False
            continue
        if b.page_break and out and _continues(out[-1], b):
            prev = out[-1]
            out[-1] = Block(prev.text + " " + t, prev.labels | b.labels, prev.anchors + b.anchors,
                            prev.hrefs + b.hrefs, False, prev.bold and b.bold, prev.page_break)
            carry_break = False
            continue
        carry_break = False
        out.append(b)
    return out


_CONTINUED_RE = re.compile(r"[(\[]\s*continued\s*[)\]]\s*$|[-\u2013\u2014,]\s*continued\s*$", re.I)


def _shape(t: str) -> str:
    """Text with digits masked, so 'Page 29' and 'Page 30' count as one footer."""
    return re.sub(r"\d+", "#", t.lower())


def _near_break(blocks, i) -> bool:
    for j in range(max(0, i - 2), min(len(blocks), i + 3)):
        if blocks[j].page_break:
            return True
    return i < 3 or i > len(blocks) - 3


def _continues(prev: Block, nxt: Block) -> bool:
    """True when ``nxt`` looks like the continuation of a paragraph cut by a page break."""
    if prev.is_table or nxt.is_table or prev.bold or nxt.bold:
        return False
    if len(prev.text) < 40:
        return False
    if re.search(r"[.:;!?)\"'\u201d]$", prev.text):
        return False
    if re.match(r"^[a-z(,;]", nxt.text):
        return True
    # a long paragraph cut mid-sentence ("... the U.S. District Court for the
    # Northern District of Texas (the" / "Court) to resolve ..."): join when the
    # cut text ends in a word and the next block reads as running text
    return len(prev.text) >= 200 and bool(re.search(r"[A-Za-z0-9,]$", prev.text)) and \
        len(nxt.text) >= 40 and not ITEM_RE.match(nxt.text) and not NOTE_RE.match(nxt.text) and \
        bool(re.search(r"[.;:]", nxt.text[:300]))


# ------------------------------------------------------------ headings

ITEM_RE = re.compile(
    r"^(?:part\s+(?:i{1,3}|iv)\s*[,.\-:–—]?\s*)?item\s*(\d{1,2}\s*[a-c]?)\b\s*[.:\-–—]*\s*(.*)$",
    re.I | re.S)
PART_RE = re.compile(r"^part\s+(i{1,3}|iv)\b\s*[.:\-–—]?\s*(.{0,80})$", re.I)
NOTE_RE = re.compile(
    r"^(?:note\s+(\d{1,2}|[a-z])\b|(\d{1,2})\s*[.:\-–—])\s*[.:\-–—]*\s*(.*)$", re.I | re.S)
SIGNATURE_RE = re.compile(r"^(signatures?|exhibits?\s+index|exhibit\s+index)\b", re.I)

LEGAL_TITLE = re.compile(r"^legal\s+proceedings\b", re.I)
RISK_TITLE = re.compile(r"^risk\s+factors\b", re.I)
CONT_TITLE = re.compile(
    r"^(?:commitments\s*(?:,|and)\s*contingenc(?:ies|y)(?:\s*(?:,\s*)?and\s+(?:guarantees|other\s+matters|legal\s+proceedings))?"
    r"|contingenc(?:ies|y)(?:\s+and\s+commitments)?"
    r"|guarantees,?\s+commitments\s+and\s+contingencies"
    r"|commitments\s*,\s*guarantees\s+and\s+contingencies"
    r"|legal\s+(?:proceedings|matters)(?:\s+and\s+(?:contingencies|regulatory\s+matters))?"
    r"|litigation(?:\s+and\s+(?:contingencies|regulatory\s+matters|other\s+matters))?"
    r"|other\s+commitments\s+and\s+contingencies)\b",
    re.I)


@dataclass
class _Heading:
    idx: int
    item: str  # e.g. "3", "1A"; "" for part / note / other
    title: str
    kind: str  # item | part | note | signature
    rest: str = ""  # body text that followed the title inside the same block


def _item_headings(blocks: list[Block]) -> list[_Heading]:
    heads = []
    for i, b in enumerate(blocks):
        t = b.text
        if b.is_table and "\n" in t:
            continue
        if len(t) > 400:
            m = ITEM_RE.match(t[:200])
            # long block that starts with "Item 3. Legal Proceedings" and keeps going
            if not m:
                continue
            title = m.group(2)
            if not (LEGAL_TITLE.match(title) or RISK_TITLE.match(title)):
                continue
        m = ITEM_RE.match(t)
        if m:
            item = re.sub(r"\s+", "", m.group(1)).upper()
            title = m.group(2).strip()
            rest = ""
            if not title and i + 1 < len(blocks) and len(blocks[i + 1].text) < 120:
                title = blocks[i + 1].text
            elif len(title) > 120:
                # title and body run together: "Item 3. Legal Proceedings. See Note 9."
                tm = LEGAL_TITLE.match(title) or RISK_TITLE.match(title)
                if tm:
                    rest = title[tm.end():].lstrip(" .:-–—")
                    title = title[:tm.end()]
                elif len(t) > 200:
                    continue
            heads.append(_Heading(i, item, title, "item", rest))
            continue
        m = PART_RE.match(t)
        if m and len(t) < 100:
            heads.append(_Heading(i, "", m.group(1).upper(), "part"))
            continue
        if SIGNATURE_RE.match(t) and len(t) < 60:
            heads.append(_Heading(i, "", t, "signature"))
    return heads


def _section_text_len(blocks, start, end) -> int:
    return sum(len(blocks[j].text) for j in range(start, end))


def _find_item_section(blocks, heads, items: tuple, title_re, form: str, part_required: str | None):
    """Return (start, end, heading, rest) for the best occurrence of an item heading."""
    best = None
    current_part = ""
    for hi, h in enumerate(heads):
        if h.kind == "part":
            current_part = h.title
            continue
        if h.kind != "item" or h.item not in items:
            continue
        if not title_re.match(h.title):
            continue
        if part_required and current_part and current_part != part_required:
            continue
        start = h.idx + 1
        if h.title and blocks[h.idx].text.strip().lower().endswith(h.title.lower()) is False and \
                start < len(blocks) and blocks[start].text == h.title:
            start += 1
        if start < len(blocks) and blocks[start].text == h.title:
            start += 1
        end = len(blocks)
        for h2 in heads[hi + 1:]:
            if h2.idx < start:
                continue
            if h2.kind == "item" and h2.item == h.item and h2.title.lower() == h.title.lower():
                continue  # repeated running header for the same item
            if h2.kind in ("item", "part", "signature"):
                end = h2.idx
                break
        n = _section_text_len(blocks, start, end) + len(h.rest)
        # Ignore candidates that run to the end of document (broken boundaries)
        # unless nothing better exists.
        score = n if end < len(blocks) else n * 0.25
        if best is None or score > best[0]:
            best = (score, start, end, h)
    if best is None:
        return None
    _, start, end, h = best
    return start, end, h


_XREF_RE = re.compile(
    r"(?:\bnote\s+(\d{1,2}[a-z]?|[a-z])\b|incorporated\s+(?:herein\s+)?by\s+reference|\bsee\b|\brefer\b|is\s+(?:included|contained|set\s+forth|described|discussed)\s+in"
    r"|information\s+(?:required|called\s+for)\s+by\s+this\s+item)", re.I)


def _xref(text: str) -> str | None:
    """If a short Item 3 / Item 1 text only points to another part of the
    filing, return the reference (e.g. 'Note 22'); else None."""
    if len(text) > 1500:
        return None
    if not _XREF_RE.search(text):
        return None
    m = re.search(r"\bnote\s+(\d{1,2}[A-Z]?|[A-Z])\b", text, re.I)
    if m:
        return f"Note {m.group(1)}"
    m = re.search(r"(?:\"|“)([^\"”]{3,80})(?:\"|”)", text)
    if m:
        return m.group(1).strip()
    m = re.search(r"\b(?:see|refer to)\s+([^.;]{3,100})", text, re.I)
    if m:
        return m.group(1).strip()
    return "elsewhere in filing"


def _paragraphs(blocks, start, end, rest="") -> list[str]:
    paras = []
    if rest:
        paras.append(rest)
    for j in range(start, end):
        t = blocks[j].text
        if t:
            paras.append(t)
    return paras


def _section_from_label(blocks, concept) -> tuple[int, int] | None:
    idx = [i for i, b in enumerate(blocks) if concept in b.labels]
    if not idx:
        return None
    return idx[0], idx[-1] + 1


def _strip_label_heading(paras: list[str]) -> list[str]:
    """Drop a leading 'Note 22 - Legal Proceedings' heading paragraph."""
    if paras and len(paras[0]) < 120 and (NOTE_RE.match(paras[0]) or CONT_TITLE.match(paras[0])):
        return paras[1:]
    return paras


def _note_headings(blocks: list[Block], form: str) -> list[int]:
    """Indices of blocks that look like a financial-statement note heading."""
    out = []
    for i, b in enumerate(blocks):
        t = b.text
        if len(t) > 140 or b.is_table and "\n" in t:
            continue
        m = NOTE_RE.match(t)
        if m and (b.bold or t.lower().startswith("note")) and m.group(3) and m.group(3)[:1].isupper():
            out.append(i)
    return out


def _find_contingency_by_heading(blocks: list[Block], form: str):
    notes = _note_headings(blocks, form)
    note_set = set(notes)
    item_like = {h.idx for h in _item_headings(blocks)}
    best = None
    for i, b in enumerate(blocks):
        t = b.text
        if len(t) > 140:
            continue
        m = NOTE_RE.match(t)
        title = m.group(3).strip() if m else t
        if not CONT_TITLE.match(title):
            continue
        is_note = i in note_set
        if not (is_note or b.bold):
            continue
        if i in item_like:
            continue
        # section ends at the next note heading (or the next item heading)
        end = len(blocks)
        for j in range(i + 1, len(blocks)):
            if j in note_set or j in item_like:
                end = j
                break
            if not is_note and blocks[j].bold and len(blocks[j].text) < 100 and \
                    _looks_like_peer_heading(blocks[i], blocks[j]):
                end = j
                break
        n = _section_text_len(blocks, i + 1, end)
        if end - i > 400:  # boundary detection failed; cap
            end = i + 400
            n = n * 0.25
        score = n * (2 if is_note else 1)
        if best is None or score > best[0]:
            best = (score, i, end, is_note)
    if best is None or best[0] < 200:
        return None
    _, i, end, is_note = best
    return i, end, ("note_heading" if is_note else "title_heading")


def _looks_like_peer_heading(h: Block, b: Block) -> bool:
    """For un-numbered headings, a later bold short block in ALL CAPS or Title
    Case that is not a sentence ends the section."""
    t = b.text
    if t.endswith(".") and len(t) > 60:
        return False
    if h.text.isupper():
        return t.isupper()
    return False


def segment(html: bytes | str, form: str) -> SegmentResult:
    form = form.upper()
    base = "10-K" if form.startswith("10-K") else "10-Q"
    blocks = flatten(html)
    res = SegmentResult(form=form)
    heads = _item_headings(blocks)

    # ---- legal proceedings
    items = ("3",) if base == "10-K" else ("1",)
    part = "I" if base == "10-K" else "II"
    found = _find_item_section(blocks, heads, items, LEGAL_TITLE, base, part)
    if found is None and base == "10-Q":
        # some 10-Qs number Legal Proceedings oddly; accept any item number in Part II
        found = _find_item_section(blocks, heads, tuple(str(n) for n in range(1, 7)), LEGAL_TITLE, base, "II")
    if found is None:
        found = _find_item_section(blocks, heads, tuple(str(n) for n in range(1, 16)), LEGAL_TITLE, base, None)
    method = "item_heading"
    if found is None:
        tl = _find_by_toc_link(blocks, LEGAL_TITLE)
        if tl:
            found, method = tl, "toc_link"
    if found is None:
        t = _find_bare_title(blocks, LEGAL_TITLE)
        if t:
            found, method = t, "title_heading"
    if found is not None:
        start, end, h = found
        paras = _paragraphs(blocks, start, end, h.rest if h else "")
        text = " ".join(paras)
        sec = Section("legal_proceedings", paras, method, h.title if h else "", None, start)
        sec.xref = _xref(text) if paras else "empty"
        res.sections["legal_proceedings"] = sec

    # ---- risk factors
    items = ("1A",)
    part = "I" if base == "10-K" else "II"
    found = _find_item_section(blocks, heads, items, RISK_TITLE, base, part)
    if found is None:
        found = _find_item_section(blocks, heads, items, RISK_TITLE, base, None)
    method = "item_heading"
    if found is None:
        tl = _find_by_toc_link(blocks, RISK_TITLE)
        if tl:
            found, method = tl, "toc_link"
    if found is None:
        t = _find_bare_title(blocks, RISK_TITLE)
        if t:
            found, method = t, "title_heading"
    if found is not None:
        start, end, h = found
        paras = _paragraphs(blocks, start, end, h.rest if h else "")
        if paras:
            res.sections["risk_factors"] = Section("risk_factors", paras, method,
                                                   h.title if h else "", None, start)

    # ---- contingencies
    for concept in CONTINGENCY_CONCEPTS:
        span = _section_from_label(blocks, concept)
        if span:
            paras = _strip_label_heading(_paragraphs(blocks, *span))
            if sum(len(p) for p in paras) >= 100:
                res.sections["contingencies"] = Section(
                    "contingencies", paras, "ixbrl:" + concept.split(":")[1], "", None, span[0])
                break
    if "contingencies" not in res.sections:
        found = _find_contingency_by_heading(blocks, base)
        if found:
            i, end, method = found
            paras = _paragraphs(blocks, i + 1, end)
            res.sections["contingencies"] = Section("contingencies", paras, method, blocks[i].text, None, i)
    return res


def _find_by_toc_link(blocks, title_re):
    """Follow a table-of-contents link whose label matches the title."""
    anchor_at = {}
    for i, b in enumerate(blocks):
        for a in b.anchors:
            anchor_at.setdefault(a, i)
    for b in blocks:
        if not b.hrefs:
            continue
        txt = re.sub(r"^item\s*\d+[a-c]?\s*[.:\-–—]*\s*", "", b.text, flags=re.I)
        if not title_re.match(txt):
            continue
        for href in b.hrefs:
            i = anchor_at.get(href)
            if i is None:
                continue
            start = i + 1 if len(blocks[i].text) < 120 else i
            end = start
            while end < len(blocks) and end - start < 300:
                t = blocks[end].text
                if end > start and (ITEM_RE.match(t) and len(t) < 150 or SIGNATURE_RE.match(t)):
                    break
                end += 1
            if end > start:
                return start, end, _Heading(i, "", blocks[i].text[:120], "item")
    return None


ITEM_TITLES = re.compile(
    r"^(?:business|risk\s+factors|unresolved\s+staff\s+comments|cybersecurity|properties|legal\s+proceedings"
    r"|mine\s+safety\s+disclosures?|market\s+for\s+(?:the\s+)?registrant.{0,120}|selected\s+financial\s+data|\[?reserved\]?"
    r"|management.s\s+discussion\s+and\s+analysis.{0,120}|quantitative\s+and\s+qualitative\s+disclosures?.{0,60}"
    r"|financial\s+statements(?:\s+and\s+supplementary\s+data)?|controls\s+and\s+procedures|other\s+information"
    r"|changes\s+in\s+and\s+disagreements.{0,120}|unregistered\s+sales\s+of\s+equity\s+securities.{0,80}"
    r"|defaults\s+upon\s+senior\s+securities|exhibits(?:,|\s+and)?.{0,80}|signatures?"
    r"|directors,\s+executive\s+officers.{0,80}|executive\s+compensation)\.?$",
    re.I)


def _find_bare_title(blocks, title_re):
    """Section under a heading without an item number ("LEGAL PROCEEDINGS").
    It ends at the next block that is itself a known item title in the same
    letter case (or an item heading)."""
    best = None
    for i, b in enumerate(blocks):
        t = b.text
        if len(t) >= 60 or not title_re.match(t) or not (b.bold or t.isupper()):
            continue
        if not ITEM_TITLES.match(t):
            continue
        end = i + 1
        while end < len(blocks) and end - i < 2000:
            bt = blocks[end].text
            if len(bt) < 160 and (
                    (ITEM_TITLES.match(bt) and (bt.isupper() == t.isupper()) and (blocks[end].bold or bt.isupper()))
                    or (ITEM_RE.match(bt) and len(bt) < 150) or SIGNATURE_RE.match(bt)):
                break
            end += 1
        if end - i >= 2000:
            continue
        n = _section_text_len(blocks, i + 1, end)
        if best is None or n > best[0]:
            best = (n, i + 1, end, _Heading(i, "", t, "item"))
    if best and best[0] > 0:
        return best[1:]
    return None
