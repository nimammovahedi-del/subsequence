"""Charts for the static site. Every chart is plain HTML or inline SVG built
from ``SiteData`` at build time; nothing is drawn from made-up numbers and no
chart needs JavaScript to be read. Timelines and bars are HTML so they stay
legible on a phone; only the network is SVG."""

from __future__ import annotations

import math
from collections import Counter

from .data import SiteData
from .text import WENT_QUIET_LABEL, esc, fmt_month, num, plural, short_name, status_label

NET_COMPANIES = 18
NET_AGENCIES = 7
QUARTERS = ["Jan to Mar", "Apr to Jun", "Jul to Sep", "Oct to Dec"]


def agencies(i: dict) -> list[str]:
    """The agencies or courts named for an inquiry ("DOJ;SEC" names two)."""
    return [a.strip() for a in (i.get("agency_or_court") or "").split(";") if a.strip()]


def domain(d: SiteData) -> tuple[int, int]:
    """First year with a filing, and the year after the last one."""
    lo, hi = d.filing_dates
    if not lo:
        return (0, 1)
    return int(lo[:4]), int(hi[:4]) + 1


def pos(date: str, dom: tuple[int, int]) -> float:
    """Where a date falls across the years of ``dom``, 0 to 100."""
    y, m, day = int(date[:4]), int(date[5:7]), int(date[8:10] or 1)
    v = y + (m - 1) / 12 + (day - 1) / 365
    return round(max(0.0, min(100.0, (v - dom[0]) / (dom[1] - dom[0]) * 100)), 2)


def kind(d: SiteData, i: dict) -> str:
    """Display class of an inquiry: q went quiet (checked), n not in latest,
    o outcome stated, m mentioned in latest."""
    if i["id"] in d.verified_ids:
        return "q"
    return {"mentioned_in_latest": "m", "outcome_stated": "o"}.get(i["status"], "n")


KIND_LABEL = {"q": WENT_QUIET_LABEL, "n": status_label("not_in_latest"), "o": status_label("outcome_stated"),
              "m": status_label("mentioned_in_latest")}
KIND_ORDER = {"q": 0, "n": 1, "o": 2, "m": 3}


def _years(dom: tuple[int, int]) -> str:
    return "".join(f"<span>{y}</span>" for y in range(dom[0], dom[1]))


# ------------------------------------------------------------------ timelines

def timeline(d: SiteData, inqs: list[dict], *, labels: bool = True, company: bool = True, links: bool = True,
             select: bool = False, ticks: bool = True, dom: tuple[int, int] | None = None, cls: str = "") -> str:
    """One row per inquiry: a line from the first filing that mentions it to
    the last. Checked went-quiet inquiries are drawn in the accent colour with
    a dashed tail after the last mention. ``labels=False`` gives the dense
    form (thin rows, title on hover)."""
    if not inqs:
        return ""
    dom = dom or domain(d)
    ny = dom[1] - dom[0]
    rows = []
    for k, i in enumerate(inqs):
        a, b = pos(i["first_mentioned"]["filed_date"], dom), pos(i["last_mentioned"]["filed_date"], dom)
        kd = kind(d, i)
        title = (f'{short_name(i["company_name"])}: ' if company else "") + i["title"]
        say = (f'{title}. First mentioned {fmt_month(i["first_mentioned"]["filed_date"])}, last mentioned '
               f'{fmt_month(i["last_mentioned"]["filed_date"])}. {KIND_LABEL[kd]}.')
        bar = f'<i style="left:{a}%;width:{max(b - a, 0.4):.2f}%"></i>'
        if kd == "q" and b < 99:
            bar += f'<u style="left:{b}%"></u>'
        if ticks and labels:
            seen = set()
            for e in i["events"]:
                if e["change_type"] == "not_mentioned":
                    continue
                x = pos(e["date"], dom)
                if x not in seen:
                    seen.add(x)
                    bar += f'<em style="left:{x}%"></em>'
        bar += f'<b style="left:{b}%"></b>'
        track = f'<span class="tk">{bar}</span>'
        if labels:
            co = f'<b>{esc(short_name(i["company_name"]))}</b> ' if company else ""
            inner = (f'<span class="tn">{co}{esc(i["title"])}</span>{track}'
                     f'<span class="te">last {esc(fmt_month(i["last_mentioned"]["filed_date"]))}</span>')
        else:
            inner = f'<span class="vh">{esc(say)}</span>{track}'
        attrs = f'class="tr {kd}" style="--d:{min(k, 60)}" title="{esc(say)}"'
        if select:
            attrs += f' id="{esc(i["id"])}" data-inq="{esc(i["id"])}" data-select="{esc(i["id"])}"'
        if links:
            rows.append(f'<a {attrs} href="/inquiry/{esc(i["id"])}/">{inner}</a>')
        else:
            rows.append(f'<span {attrs}>{inner}</span>')
    lab = '<span class="tn"></span>' if labels else ""
    end = '<span class="te"></span>' if labels else ""
    axis = f'<div class="tr ax" aria-hidden="true">{lab}<span class="tk yrs">{_years(dom)}</span>{end}</div>'
    c = "tl" + ("" if labels else " dense") + (f" {cls}" if cls else "")
    return f'<div class="{c}" style="--y:{ny}">{"".join(rows)}{axis}</div>'


def timeline_legend(quiet: bool = True, ticks: bool = False) -> str:
    out = []
    if quiet:
        out.append('<li><i class="k q"></i>Went quiet, checked against the next annual report</li>')
    out.append('<li><i class="k m"></i>Other inquiries, from first to last mention</li>')
    if ticks:
        out.append('<li><i class="k t"></i>Filing that first mentioned it or changed the wording</li>')
    return f'<ul class="lg">{"".join(out)}</ul>'


def by_quiet_then_recent(d: SiteData, inqs: list[dict]) -> list[dict]:
    """Went-quiet inquiries first, then the rest, each newest last mention first."""
    return sorted(inqs, key=lambda i: (i["id"] not in d.verified_ids, _neg(i["last_mentioned"]["filed_date"]),
                                       i["first_mentioned"]["filed_date"], i["id"]))


def by_end(inqs: list[dict]) -> list[dict]:
    return sorted(inqs, key=lambda i: (i["last_mentioned"]["filed_date"], i["first_mentioned"]["filed_date"], i["id"]))


def _neg(date: str) -> str:
    return "".join(chr(0x7f - ord(ch)) for ch in date)


# ------------------------------------------------------------------ dots, bars, columns

def status_dots(d: SiteData, inqs: list[dict]) -> str:
    """One dot per inquiry, grouped by status, with the count of each."""
    if not inqs:
        return ""
    rows = sorted(inqs, key=lambda i: (KIND_ORDER[kind(d, i)], i["last_mentioned"]["filed_date"], i["id"]))
    dots = "".join(
        f'<a class="dot {kind(d, i)}" href="/inquiry/{esc(i["id"])}/" title="{esc(short_name(i["company_name"]))}: '
        f'{esc(i["title"])}"><span class="vh">{esc(short_name(i["company_name"]))}: {esc(i["title"])}</span></a>'
        for i in rows)
    n = Counter(kind(d, i) for i in inqs)
    legend = "".join(f'<li><i class="dot {k}"></i><span>{esc(KIND_LABEL[k])}</span><b>{num(n[k])}</b></li>'
                     for k in ("q", "n", "o", "m"))
    return f'<div class="dots">{dots}</div><ul class="dotkey">{legend}</ul>'


def agency_bars(d: SiteData, inqs: list[dict], n: int = NET_AGENCIES) -> str:
    """Inquiries per agency (an inquiry that names two counts for both), with
    the checked went-quiet share in the accent colour."""
    tot, quiet = Counter(), Counter()
    for i in inqs:
        for a in agencies(i):
            tot[a] += 1
            if i["id"] in d.verified_ids:
                quiet[a] += 1
    top = sorted(tot.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
    if not top:
        return ""
    mx = top[0][1]
    rows = "".join(
        f'<div class="br"><span class="bl" title="{esc(a)}">{esc(a)}</span><span class="bt">'
        f'<i style="width:{v / mx * 100:.1f}%"></i><b style="width:{quiet[a] / mx * 100:.1f}%"></b></span>'
        f'<span class="bn">{num(v)}</span></div>' for a, v in top)
    return f'<div class="bars">{rows}</div>'


def quarter_columns(dom: tuple[int, int], values: list[int], marks: list[int] | None = None, what: str = "") -> str:
    """One column per calendar quarter. ``marks`` puts an accent dot on a column."""
    if not values or not max(values):
        return ""
    mx = max(values)
    cols = []
    for k, v in enumerate(values):
        y, q = dom[0] + k // 4, k % 4
        m = marks[k] if marks else 0
        tip = f"{QUARTERS[q]} {y}: {num(v)} {what}".strip()
        cols.append(f'<i class="{"m" if m else ""}" style="height:{v / mx * 100:.1f}%;--d:{k}" title="{esc(tip)}"></i>')
    ny = dom[1] - dom[0]
    return (f'<div class="qc" style="--y:{ny}"><div class="qmax">{num(mx)}</div><div class="cols">{"".join(cols)}</div>'
            f'<div class="yrs">{_years(dom)}</div></div>')


def _q(date: str, dom: tuple[int, int]) -> int:
    return (int(date[:4]) - dom[0]) * 4 + (int(date[5:7]) - 1) // 3


def quarters_active(d: SiteData, inqs: list[dict]) -> str:
    """Inquiries between first and last mention in each quarter; a dot marks
    a quarter in which a checked went-quiet inquiry was last mentioned."""
    dom = domain(d)
    nq = (dom[1] - dom[0]) * 4
    lo, hi = d.filing_dates
    last = _q(hi, dom) if hi else -1
    vals, marks = [0] * nq, [0] * nq
    for i in inqs:
        a, b = _q(i["first_mentioned"]["filed_date"], dom), _q(i["last_mentioned"]["filed_date"], dom)
        for k in range(max(a, 0), min(b, nq - 1) + 1):
            vals[k] += 1
        if i["id"] in d.verified_ids and 0 <= b < nq:
            marks[b] += 1
    for k in range(last + 1, nq):
        vals[k] = 0
    return quarter_columns(dom, vals, marks, "inquiries being mentioned")


def quarters_count(d: SiteData, dates: list[str], what: str) -> str:
    """Records per quarter, for the feeds."""
    dom = domain(d)
    nq = (dom[1] - dom[0]) * 4
    vals = [0] * nq
    for dt in dates:
        if dt:
            k = _q(dt, dom)
            if 0 <= k < nq:
                vals[k] += 1
    return quarter_columns(dom, vals, None, what)


def multiples(d: SiteData, n: int = 8) -> str:
    """A small timeline per company, for the companies with the most inquiries."""
    dom = domain(d)
    top = [c for c in sorted(d.index, key=lambda c: (-c["inquiries"], c["name"])) if c["inquiries"]][:n]
    out = []
    for c in top:
        inqs = by_end(d.companies[c["cik"]]["inquiries"])
        nq = sum(1 for i in inqs if i["id"] in d.verified_ids)
        q = f'<em>{num(nq)} went quiet</em>' if nq else ""
        out.append(f'<a class="mini" href="/company/{esc(c["cik"])}/"><span class="mh"><b>{esc(short_name(c["name"]))}</b>'
                   f'{q}<span>{num(len(inqs))}</span></span>'
                   f'{timeline(d, inqs, labels=False, links=False, dom=dom)}</a>')
    return f'<div class="minis">{"".join(out)}</div>' if out else ""


# ------------------------------------------------------------------ network

def network(d: SiteData) -> str:
    """Companies joined to the agencies whose inquiries they disclose. Line
    weight is the number of inquiries; accent lines include one that went
    quiet. Positions are fixed by the data, so every build draws the same
    picture."""
    pair, pq, atot, ctot = Counter(), set(), Counter(), Counter()
    for i in d.inquiries:
        for a in agencies(i):
            pair[(i["cik"], a)] += 1
            atot[a] += 1
            ctot[i["cik"]] += 1
            if i["id"] in d.verified_ids:
                pq.add((i["cik"], a))
    ags = [a for a, _ in sorted(atot.items(), key=lambda kv: (-kv[1], kv[0]))[:NET_AGENCIES]]
    if len(ags) < 2:
        return ""
    linked = {c: sum(v for (cc, a), v in pair.items() if cc == c and a in ags) for c in ctot}
    cos = [c for c in sorted(linked, key=lambda c: (-linked[c], d.name(c))) if linked[c]][:NET_COMPANIES]
    if len(cos) < 3:
        return ""
    W, H = 880, 580
    cx, cy = W / 2, H / 2
    ang = {a: -math.pi / 2 + k * 2 * math.pi / len(ags) for k, a in enumerate(ags)}
    ap = {a: (cx + math.cos(t) * 118, cy + math.sin(t) * 112) for a, t in ang.items()}

    def lean(c):  # the direction of a company's agencies, so that lines cross less
        x = sum(math.cos(ang[a]) * v for (cc, a), v in pair.items() if cc == c and a in ang)
        y = sum(math.sin(ang[a]) * v for (cc, a), v in pair.items() if cc == c and a in ang)
        return math.atan2(y, x) if (abs(x) + abs(y)) > 1e-9 else 0.0

    order = sorted(cos, key=lambda c: (lean(c), d.name(c)))
    cp = {c: (cx + math.cos(-math.pi + (k + .5) * 2 * math.pi / len(order)) * 262,
              cy + math.sin(-math.pi + (k + .5) * 2 * math.pi / len(order)) * 248) for k, c in enumerate(order)}
    aid = {a: f"a{k}" for k, a in enumerate(ags)}
    cid = {c: f"c{k}" for k, c in enumerate(order)}
    lines, nodes = [], []
    k = 0
    for (c, a), v in sorted(pair.items()):
        if c in cp and a in ap:
            (x1, y1), (x2, y2) = cp[c], ap[a]
            q = (c, a) in pq
            lines.append(f'<line class="{"q" if q else ""}" data-a="{cid[c]}" data-b="{aid[a]}" x1="{x1:.1f}" y1="{y1:.1f}" '
                         f'x2="{x2:.1f}" y2="{y2:.1f}" stroke-width="{min(.8 + v * .45, 5):.2f}" pathLength="1" '
                         f'style="--d:{k % 40}"/>')
            k += 1
    for a in ags:
        x, y = ap[a]
        r = 11 + math.sqrt(atot[a]) * 3.6
        nodes.append(f'<g class="ag" data-id="{aid[a]}" data-x="{x:.1f}" data-y="{y:.1f}" transform="translate({x:.1f} {y:.1f})">'
                     f'<title>{esc(a)}: {esc(plural(atot[a], "inquiry", "inquiries"))}</title><circle r="{r:.1f}"/>'
                     f'<text class="n" y="4">{num(atot[a])}</text><text class="l" y="{r + 14:.1f}">{esc(a[:24])}</text></g>')
    for c in order:
        x, y = cp[c]
        right = x >= cx
        name = short_name(d.name(c))
        if len(name) > 24:
            name = name[:23].rstrip() + "…"
        nodes.append(f'<a href="/company/{esc(c)}/"><g class="co" data-id="{cid[c]}" data-x="{x:.1f}" data-y="{y:.1f}" '
                     f'transform="translate({x:.1f} {y:.1f})"><title>{esc(short_name(d.name(c)))}: '
                     f'{esc(plural(ctot[c], "inquiry", "inquiries"))}</title><circle r="5.5"/>'
                     f'<text x="{12 if right else -12}" y="4.5" text-anchor="{"start" if right else "end"}">{esc(name)}</text></g></a>')
    desc = (f"Network of {len(order)} companies and the {len(ags)} agencies named most often in their disclosed "
            "inquiries. Each line joins a company to an agency.")
    return (f'<svg class="net" viewBox="0 0 {W} {H}" role="img" aria-label="{esc(desc)}">'
            f'<g class="ln">{"".join(lines)}</g>{"".join(nodes)}</svg>')
