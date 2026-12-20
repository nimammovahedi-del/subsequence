"""Page builders. Each returns a complete HTML document as a string. All
data passes through ``esc`` (or ``worddiff``/``trim_diff``, which escape);
every count is computed from ``SiteData``."""

from __future__ import annotations

import json
from collections import Counter

from . import charts
from .data import SiteData
from .text import (CHANGE_LABELS, EVENT_LABELS, FLAG_LABELS, MATTER_LABELS, PLAN_LABELS, SECTION_LABELS,
                   STATUS_CLASS, WENT_QUIET_LABEL, display_name, esc, fmt_date, fmt_month, label, num, plural,
                   short_name, status_label, trim_diff)

SEC = "https://www.sec.gov/"

# list caps (pages stay a sensible size; the rest is in the data downloads)
CHANGES_FEED_MAX = 200
FLAGS_PAGE_MAX = 300
PLANS_PAGE_MAX = 300
COMPANY_CHANGES_MAX = 25
COMPANY_DIFFS = 3
COMPANY_FLAGS_MAX = 100
COMPANY_PLANS_MAX = 100
COMPANY_ROWS_OPEN = 25  # rows shown before "show all" on company lists
LANDING_WQ_ROWS = 12
LANDING_GRID_ROWS = 14
LANDING_TL_MAX = 160  # lines in the landing page's all-inquiries timeline

ARROW = ('<svg class="arr" width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" '
         'stroke-width="1.4" aria-hidden="true"><path d="M2 9h13M10 4l5 5-5 5"/></svg>')

ICONS = {
    "inq": '<path d="M4 5h16M4 10h16M4 15h9"/><circle cx="18" cy="17" r="3"/><path d="M20.2 19.2 23 22"/>',
    "diff": '<path d="M5 3h9l5 5v13H5z"/><path d="M9 12h6M12 9v6M9 18h6"/>',
    "flag": '<path d="M5 22V3M5 4h13l-3 4.5 3 4.5H5"/>',
    "plan": '<rect x="3" y="5" width="18" height="16"/><path d="M3 10h18M8 3v4M16 3v4M8 15l3 3 5-6"/>',
}

# (one-word label, address, key the page builders pass as ``active``)
NAV = [("Investigations", "/inquiries/", "Inquiries"), ("Went quiet", "/went-quiet/", "Went quiet"),
       ("Text changes", "/changes/", "Legal text changes"), ("Events", "/flags/", "Governance flags"),
       ("Insider plans", "/plans/", "Trading plans"), ("Companies", "/companies/", "Companies"),
       ("Method", "/how-it-works/", "How it works")]

# Share cards need absolute addresses. Change this when the site moves to its own domain.
SITE_URL = "https://subsequence.pages.dev"

SEARCH_ICON = ('<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
               'aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/></svg>')

_TICKS = "".join(f'<i style="left:{x}%"></i>' for x in (0, 9, 18, 27, 36, 45, 54, 63))

FOOTER = f"""<footer class="sfoot"><div class="wrap">
<div class="sf-grid">
<div class="sf-about"><p>Subsequence reports what companies wrote in their own SEC filings. “No longer mentioned” means the text stopped appearing in the filings; it is not a statement about the status of the matter. Nothing here is legal or investment advice. Subsequence is independent and not affiliated with the SEC.</p></div>
<nav aria-label="Explore"><h2 class="sf-h">Explore</h2><a href="/inquiries/">Investigations</a><a href="/went-quiet/">Went quiet</a><a href="/changes/">Text changes</a><a href="/flags/">Events</a><a href="/plans/">Insider plans</a><a href="/companies/">All companies</a></nav>
<nav aria-label="Sources"><h2 class="sf-h">Sources</h2><a href="https://www.sec.gov/search-filings" rel="noopener">SEC EDGAR filings</a><a href="https://www.sec.gov/files/form10-k.pdf" rel="noopener">Form 10-K</a><a href="https://www.sec.gov/files/form10-q.pdf" rel="noopener">Form 10-Q</a><a href="https://www.sec.gov/files/form8-k.pdf" rel="noopener">Form 8-K</a></nav>
<nav aria-label="About"><h2 class="sf-h">About</h2><a href="/how-it-works/">Method</a><a href="/how-it-works/#corrections">Corrections</a><a href="/data/">Data downloads</a><a href="/legal/">Legal</a></nav>
</div>
<div class="sf-line" aria-hidden="true">{_TICKS}<b></b><span></span></div>
<div class="sf-key" aria-hidden="true"><span>First mention</span><span>Last mention</span><span>No longer mentioned</span></div>
</div>
<div class="sf-word" aria-hidden="true">Sub<b>sequence</b><em>*</em></div>
</footer>"""

DISCLAIMER = ("Subsequence reports what companies wrote in their own SEC filings. “No longer mentioned” "
              "means the text stopped appearing in the filings; it is not a statement about the status of the "
              "matter. Nothing here is legal or investment advice. Every entry links to the filing on sec.gov.")


def icon(k: str) -> str:
    return (f'<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            f'stroke-width="1.4" aria-hidden="true">{ICONS[k]}</svg>')


def logo_svg(light: bool = False, size: int = 28) -> str:
    """The asterisk mark (the fine-print sign): two dark strokes and one accent stroke."""
    k = "#ffffff" if light else "#16181d"
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 32 32" aria-hidden="true" fill="none" stroke-width="3.5">'
            f'<path d="M16 4v24M5.6 10l20.8 12" stroke="{k}"/>'
            f'<path d="M26.4 10L5.6 22" class="logo-accent"/></svg>')


def logo(light: bool = False) -> str:
    return f'<a class="logo" href="/" aria-label="Subsequence">{logo_svg(light)}<span>Sub<b>sequence</b></span></a>'


def favicon_svg() -> str:
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" fill="none" stroke-width="4">'
            '<rect width="32" height="32" fill="#ffffff"/>'
            '<path d="M16 4v24M5.6 10l20.8 12" stroke="#16181d"/>'
            '<path d="M26.4 10L5.6 22" stroke="#d92d20"/></svg>\n')


def sec_link(url: str | None, text: str, cls: str = "f") -> str:
    """Link to a filing on sec.gov. Only sec.gov URLs become links."""
    if url and url.startswith(SEC):
        return f'<a class="{cls}" href="{esc(url)}" rel="noopener">{text}</a>'
    return f"<span>{text}</span>"


def filing_text(f: dict | None) -> str:
    if not f:
        return ""
    return f'{esc(f.get("form", ""))} · {esc(fmt_date(f.get("filed_date")))}'


def filing_link(f: dict | None) -> str:
    return sec_link(f.get("url") if f else None, filing_text(f)) if f else ""


def chip(text: str, cls: str = "") -> str:
    return f'<span class="chip {cls}">{esc(text)}</span>'


def status_chip(i: dict, verified: bool) -> str:
    if verified:
        return chip(WENT_QUIET_LABEL, "q")
    return chip(status_label(i["status"]), STATUS_CLASS.get(i["status"], ""))


def sechead(title: str, text: str = "", tag: str = "h2") -> str:
    p = f"<p>{text}</p>" if text else ""
    return f'<div class="sechead"><{tag}>{title}</{tag}>{p}</div>'


def btn(href: str, text: str, cls: str = "") -> str:
    return f'<a class="btn {cls}" href="{esc(href)}">{text} {ARROW}</a>'


# ------------------------------------------------------------------ layout

class Layout:
    def __init__(self, d: SiteData, asset_version: str = ""):
        self.d = d
        self.v = asset_version

    def page(self, title: str, body: str, active: str = "", description: str = "", path: str = "/") -> str:
        q = f"?v={self.v}" if self.v else ""
        links = "".join(f'<a href="{h}"{" class=\"on\" aria-current=\"page\"" if key == active else ""}>{n}</a>'
                        for n, h, key in NAV)
        desc = description or ("Subsequence tracks what US public companies disclose in SEC filings about "
                               "government inquiries and legal matters, filing by filing.")
        full_title = f"{title} · Subsequence" if title else "Subsequence"
        return f"""<!doctype html>
<html lang="en" class="nojs">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#0f1b33">
<title>{esc(full_title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="icon" href="/favicon-32.png" type="image/png" sizes="32x32">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Subsequence">
<meta property="og:title" content="{esc(full_title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:image" content="{SITE_URL}/og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Subsequence: what public companies tell the SEC about investigations, tracked filing by filing.">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="{SITE_URL}/og.png">
<link rel="preload" href="/assets/fonts/Inter-Regular.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="/assets/fonts/InterDisplay-Light.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="/assets/fonts/JetBrainsMono-Regular.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="/assets/site.css{q}">
<script src="/assets/site.js{q}" defer></script>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="nav"><div class="wrap">{logo()}
<button class="menu" type="button" aria-expanded="false" aria-controls="navlinks"><span>Menu</span><i></i></button>
<nav class="links" id="navlinks" aria-label="Main">{links}<a class="mob-only" href="/data/">Data downloads</a><a class="mob-only" href="/legal/">Legal</a></nav>
<a class="cta" href="/companies/" data-open-search aria-label="Search a company" title="Search a company">{SEARCH_ICON}</a></div></header>
<div class="searchpanel" id="searchpanel" hidden><div class="wrap">{search_form("sp", autofocus=False)}<button type="button" class="close" data-close-search>Close</button></div></div>
<main id="main">
{body}
</main>
{FOOTER}
</body>
</html>
"""


def search_form(idp: str, autofocus: bool = False, examples: list[tuple[str, str]] | None = None) -> str:
    af = " autofocus" if autofocus else ""
    tr = ""
    if examples:
        tr = '<div class="try">Try ' + "".join(f'<a href="{esc(h)}">{esc(n)}</a>' for n, h in examples) + "</div>"
    return f"""<form class="search" action="/companies/" method="get" role="search" data-search>
<label class="vh" for="{idp}-q">Company name, ticker or CIK</label>
<input id="{idp}-q" name="q" type="search" placeholder="Company name or ticker…" autocomplete="off" spellcheck="false"{af} aria-autocomplete="list" aria-controls="{idp}-r">
<button type="submit">Search {ARROW}</button>
<ul class="results" id="{idp}-r" role="listbox" hidden></ul>
</form>{tr}"""


def stats_row(items: list[tuple[str, str]], cls: str = "stats") -> str:
    return f'<div class="{cls}">' + "".join(
        f'<div><div class="num">{esc(n)}</div><p>{esc(t)}</p></div>' for n, t in items) + "</div>"


def company_link(d: SiteData, cik: str, short: bool = False) -> str:
    n = d.name(cik)
    return f'<a class="co" href="/company/{esc(cik)}/">{esc(short_name(n) if short else display_name(n))}</a>'


# ------------------------------------------------------------------ shared parts

def quarter_grid(d: SiteData, inquiries: list[dict]) -> str:
    """Quarter-by-quarter grid: one row per inquiry, squares from first to
    last mention, dashed squares after the last mention for checked
    went-quiet entries."""
    lo, hi = d.filing_dates
    if not lo or not inquiries:
        return ""
    y0, y1 = int(lo[:4]), int(hi[:4])
    nq = (y1 - y0 + 1) * 4
    hi_q = (int(hi[:4]) - y0) * 4 + (int(hi[5:7]) - 1) // 3

    def q(date):
        return (int(date[:4]) - y0) * 4 + (int(date[5:7]) - 1) // 3

    rows = []
    for i in inquiries:
        a, b = q(i["first_mentioned"]["filed_date"]), q(i["last_mentioned"]["filed_date"])
        ev = {q(e["date"]) for e in i["events"] if e["change_type"] != "not_mentioned"}
        quiet = i["id"] in d.verified_ids
        cells = []
        for k in range(nq):
            if k < a or k > hi_q:
                c = ""
            elif k <= b:
                c = "ev" if k in ev else "on"
            else:
                c = "off" if quiet else ""
            cells.append(f'<i class="{c}"></i>' if c else "<i></i>")
        title = f'{short_name(i["company_name"])}: {i["title"]}'
        rows.append(f'<a class="grow" href="/inquiry/{esc(i["id"])}/" title="{esc(title)}" '
                    f'style="--n:{nq}"><span class="vh">{esc(title)}</span>{"".join(cells)}</a>')
    years = "".join(f"<span>{y}</span>" for y in range(y0, y1 + 1))
    return (f'<div class="qgrid"><div class="years" style="--y:{y1 - y0 + 1}">{years}</div>'
            f'<div class="rows">{"".join(rows)}</div>'
            '<ul class="sm legend"><li><i class="ev"></i>Quarter with a filing that first mentioned the inquiry or changed its wording</li>'
            '<li><i class="on"></i>Between the first and last mention</li>'
            '<li><i class="off"></i>After the last mention, for inquiries checked against the next annual report</li></ul></div>')


def mention_squares(i: dict, filings: list[dict]) -> str:
    """One square per filing read for the company."""
    a, b = i["first_mentioned"]["filed_date"], i["last_mentioned"]["filed_date"]
    ev = {e["accession"] for e in i["events"] if e["change_type"] != "not_mentioned"}
    out = []
    for f in filings:
        fd = f["filed_date"]
        if fd < a:
            c = ""
        elif f["accession"] in ev:
            c = "ev"
        elif fd <= b:
            c = "on"
        else:
            c = "off"
        out.append(f'<i class="{c}" title="{esc(f["form"])} {esc(fmt_date(fd))}"></i>')
    return f'<div class="sq" aria-hidden="true" style="--n:{max(len(filings), 1)}">{"".join(out)}</div>'


def status_sentence(d: SiteData, i: dict) -> str:
    """Neutral description of where the matter stands in the filings."""
    lm = i["last_mentioned"]
    last = f'the {esc(lm["form"])} filed {esc(fmt_date(lm["filed_date"]))}'
    cik = i["cik"]
    latest = d.companies[cik]["filings"][-1] if d.companies[cik]["filings"] else None
    if i["id"] in d.verified_ids:
        ann = d.first_annual_after(cik, lm["filed_date"])
        annt = f' (the {esc(ann["form"])} filed {esc(fmt_date(ann["filed_date"]))})' if ann else ""
        return (f"Last mentioned in {last}. A reviewer read the complete legal sections of the next annual "
                f"report{annt} and did not find it. “No longer mentioned” describes the filings, "
                "not the matter.")
    if i["status"] == "mentioned_in_latest":
        return (f"Mentioned in the company’s latest filing, {last}. First mentioned in the "
                f'{esc(i["first_mentioned"]["form"])} filed {esc(fmt_date(i["first_mentioned"]["filed_date"]))}.')
    if i["status"] == "outcome_stated":
        s = f"The filings state an outcome for this matter. Last mentioned in {last}."
        if i.get("absence_evidence"):
            s += f' A reviewer noted: <q class="q">{esc(i["absence_evidence"])}</q>'
        return s
    s = f"Last mentioned in {last}."
    if latest:
        s += f' Not in the latest filing, the {esc(latest["form"])} filed {esc(fmt_date(latest["filed_date"]))}.'
    note = i.get("absence_note")
    if note == "reworded_still_present":
        s += " A reviewer found the matter still described, in other words, in a later filing."
    elif note == "merged_into_other_paragraph":
        s += " A reviewer found it folded into another paragraph of a later filing."
    elif not i.get("absent_from_later_annual"):
        s += (" No annual report has been filed since the last mention. Many companies restate matters only "
              "in the annual report, so this is not on the went-quiet list.")
    else:
        s += " It has not yet been checked against the complete text of the next annual report."
    return s


def event_rows(d: SiteData, i: dict, limit: int | None = None) -> str:
    evs = i["events"] if limit is None else i["events"][:limit]
    out = []
    for e in evs:
        f = d.filing_by_acc.get(e["accession"], {})
        form = f.get("form", "")
        ex = (f'<blockquote class="q">{esc(e["excerpt"])}</blockquote>' if e.get("excerpt")
              else '<p class="sm">The matter does not appear in this filing.</p>')
        out.append(f'<div class="evr" data-rec="event"><div class="sm">{esc(fmt_date(e["date"]))}</div><div>'
                   f'{chip(label(EVENT_LABELS, e["change_type"]), "m")}{ex}'
                   f'{sec_link(e.get("url"), f"Open the {esc(form)} on sec.gov" if form else "Open the filing on sec.gov", "f sm")}'
                   f'</div></div>')
    return "".join(out)


def tag_chips(tags: list[str]) -> str:
    names = {"government_inquiry": "Government inquiry", "litigation": "Litigation", "settlement": "Settlement",
             "amount": "Amount", "amount_changed": "Amount changed", "outcome_stated": "Outcome stated"}
    return "".join(chip(names.get(t, t.replace("_", " ").capitalize()), "t") for t in tags if t != "boilerplate")


# ------------------------------------------------------------------ landing

def chart_card(title: str, body: str, note: str = "", cls: str = "") -> str:
    """A chart in a card with a mono caption above and a plain note below."""
    if not body:
        return ""
    n = f'<p class="cnote">{note}</p>' if note else ""
    return f'<div class="ccard {cls}"><div class="cap">{title}</div>{body}{n}</div>'


TOOLS = [("inq", "Investigations", "/inquiries/",
          "Each subpoena, investigation and civil demand a company discloses, followed from first mention to last."),
         ("diff", "Text changes", "/changes/",
          "Legal proceedings, contingencies and risk factor text compared paragraph by paragraph between filings."),
         ("flag", "Events", "/flags/",
          "Officer, director and auditor changes, restatements and late filings, from 8-K reports and cover pages."),
         ("plan", "Insider plans", "/plans/",
          "Rule 10b5-1 trading plans adopted or terminated by officers and directors, and the trades reported under them.")]


def landing(L: Layout) -> str:
    d = L.d
    t = d.totals()
    by_inq = sorted(d.index, key=lambda c: (-c["inquiries"], c["name"]))
    examples = [(short_name(c["name"]), f'/company/{c["cik"]}/') for c in by_inq[:4] if c["inquiries"]]
    stats = stats_row([
        (num(t["filings"]), "filings read"),
        (num(t["changes"]), "text changes found"),
        (num(t["inquiries"]), "inquiries tracked"),
        (num(t["went_quiet"]), "went quiet, checked"),
    ])
    net = charts.network(d)
    fig = (f'<figure class="netfig">{net}<figcaption>Companies joined to the agencies whose inquiries they disclose. '
           f'Red lines include an inquiry that went quiet.</figcaption></figure>') if net else ""
    hero = f"""<section class="hero"><div class="wrap{" has-net" if net else ""}"><div class="hero-in">
<h1 class="display">What public companies tell the SEC about investigations, <em class="ln">tracked filing by filing.</em></h1>
<p class="lead">Subsequence reads annual and quarterly reports, lines up the legal disclosures, and shows what was added, reworded or no longer mentioned. Every entry links to the filing.</p>
{search_form("hero", examples=examples)}</div>{fig}</div>
<div class="wrap">{stats}</div></section>"""
    tiles = '<div class="tiles">' + "".join(
        f'<a class="tile" href="{h}">{icon(k)}<h3>{n}</h3><p>{esc(x)}</p><div class="more">Open {ARROW}</div></a>'
        for k, n, h, x in TOOLS) + "</div>"
    four = f"""<section class="sec"><div class="wrap">{sechead("Four tools, one set of filings.",
        "Everything comes from documents companies file with the SEC. Nothing is inferred from news reports.")}{tiles}</div></section>"""

    wq = sorted(d.went_quiet, key=lambda i: (i["last_mentioned"]["filed_date"], i["id"]), reverse=True)
    if wq:
        more = btn("/went-quiet/", f"See all {num(len(wq))}") if len(wq) > LANDING_WQ_ROWS else btn("/went-quiet/", "Open the list")
        qbody = (charts.timeline(d, wq[:LANDING_WQ_ROWS], ticks=False)
                 + f'<p class="cnote">Each line runs from the first filing that mentions the inquiry to the last. '
                   f'The dashed part is the time since, with an annual report read in full and no mention found.</p>{more}')
    else:
        qbody = '<p class="note">No inquiry has been checked and listed yet.</p>'
    quiet = f"""<section class="sec"><div class="wrap">{sechead("Inquiries that went quiet.",
        "Disclosed for several filings, then absent from a later annual report.")}{qbody}</div></section>"""

    inqs = d.inquiries
    kn = Counter(charts.kind(d, i) for i in inqs)
    pair = "".join([
        chart_card("Who is asking · red went quiet", charts.agency_bars(d, inqs),
                   "An inquiry that names two agencies counts for both."),
        chart_card("Inquiries being mentioned, by quarter", charts.quarters_active(d, inqs),
                   "A red column is a quarter in which an inquiry that went quiet was last mentioned.", cls="wide"),
    ])
    shape = f"""<section class="sec"><div class="wrap">{sechead("The shape of the record.",
        f"Where {plural(len(inqs), 'inquiry', 'inquiries')} stand in the latest filings, who is asking, and how many are being disclosed at once.")}
<div class="shape"><div class="ccard shape-top"><div class="cap">Where they stand</div>{status_bar(kn)}</div>
<div class="trio two-up">{pair}</div></div>{btn("/inquiries/", "All inquiries")}</div></section>""" if inqs else ""

    minis = charts.multiples(d)
    comp = f"""<section class="sec"><div class="wrap">{sechead("Company by company.",
        "The companies with the most disclosed inquiries. Each line is one inquiry.")}{minis}{btn("/companies/", f"All {plural(len(d.index), 'company', 'companies')}")}</div></section>""" if minis else ""
    return L.page("", hero + four + quiet + shape + comp, description=(
        "Subsequence tracks what US public companies disclose in SEC filings about government inquiries and "
        "legal matters: what was added, reworded or no longer mentioned, with a link to every filing."))


# ------------------------------------------------------------------ companies

def companies_page(L: Layout) -> str:
    d = L.d
    rows = []
    for c in sorted(d.index, key=lambda c: display_name(c["name"]).lower()):
        cik = c["cik"]
        nq = sum(1 for i in d.companies[cik]["inquiries"] if i["id"] in d.verified_ids)
        rows.append(
            f'<tr data-name="{esc(display_name(c["name"]).lower())} {esc((c.get("ticker") or "").lower())} {esc(cik)}">'
            f'<td data-label="Company" class="c"><a href="/company/{esc(cik)}/">{esc(display_name(c["name"]))}</a></td>'
            f'<td data-label="Ticker">{esc(c.get("ticker") or "")}</td><td data-label="CIK" class="mono xm" translate="no">{esc(cik)}</td>'
            f'<td data-label="Filings read" class="n xm">{num(c["filings"])}</td>'
            f'<td data-label="Inquiries" class="n">{num(c["inquiries"])}</td>'
            f'<td data-label="Went quiet" class="n">{num(nq)}</td>'
            f'<td data-label="Text changes" class="n">{num(d.listed_changes(cik))}</td>'
            f'<td data-label="Flags" class="n">{num(len(d.flags_by_cik.get(cik, [])))}</td>'
            f'<td data-label="Plan records" class="n xm">{num(len(d.plans_by_cik.get(cik, [])))}</td>'
            f'<td data-label="Latest filing" class="xm">{esc(fmt_date(c.get("latest_filing")))}</td></tr>')
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Companies</div>
<h1>Companies.</h1><p class="lead">{plural(len(d.index), "company", "companies")} in this build. Search by name, ticker or CIK, or pick one from the list.</p>
<div class="narrow">{search_form("co", autofocus=False)}</div></div></section>
<section class="sec tight"><div class="wrap"><div class="scroll"><table class="tbl stack compact" id="companies" data-page="60"><thead><tr><th>Company</th><th>Ticker</th><th>CIK</th><th class="n">Filings read</th><th class="n">Inquiries</th><th class="n">Went quiet</th><th class="n">Text changes</th><th class="n">Flags</th><th class="n">Plan records</th><th>Latest filing</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div><p class="sm empty" hidden>No company matches.</p></div></section>"""
    return L.page("Companies", body, "Companies")


def _diff_block(d: SiteData, c: dict, name: str) -> str:
    f1, f2 = d.filing_by_acc.get(c["from_accession"]), d.filing_by_acc.get(c["to_accession"])
    head = (f'{esc(name)} · {esc(label(SECTION_LABELS, c["kind"]).lower() if c["kind"] != "risk_factors" else "risk factors")}'
            f' · {filing_link(f1)} compared with {filing_link(f2)}')
    if c["change_type"] == "modified":
        body = trim_diff(c.get("old_text"), c.get("new_text"))
    elif c["change_type"] == "added":
        body = "<ins>" + esc(c.get("new_text")) + "</ins>"
    else:
        body = "<del>" + esc(c.get("old_text")) + "</del>"
    return (f'<div class="diffwrap" data-rec="change"><div class="sm">{head} · {esc(label(CHANGE_LABELS, c["change_type"]))}'
            f'</div><div class="diff q">{body}</div></div>')


def recent_diffs(d: SiteData, cik: str, n: int = COMPANY_DIFFS) -> str:
    recs = [r for r in d.change_records(cik) if "boilerplate" not in (r.get("tags") or [])]
    if not recs:
        return '<p class="note">No changes outside boilerplate were found between this company’s filings.</p>'
    date = lambda r: d.filing_by_acc.get(r["to_accession"], {}).get("filed_date", "")  # noqa: E731
    latest = max(date(r) for r in recs)
    cand = [r for r in recs if date(r) == latest]
    cand.sort(key=lambda r: (r["change_type"] != "modified", -(r.get("materiality") or 0), r["id"]))
    name = short_name(d.name(cik))
    return "".join(_diff_block(d, r, name) for r in cand[:n])


def change_items(d: SiteData, groups: list[dict], cik_of=None, cap: int | None = None) -> tuple[str, int]:
    """Blocks of change index groups (one comparison of one section), newest
    first. Returns (html, items shown)."""
    rows, shown = [], 0
    for g in groups:
        if cap is not None and shown >= cap:
            break
        cik = cik_of(g) if cik_of else g["_cik"]
        f1, f2 = d.filing_by_acc.get(g["from_accession"]), d.filing_by_acc.get(g["to_accession"])
        its = g["items"] if cap is None else g["items"][:cap - shown]
        shown += len(its)
        body = []
        for it in its:
            snip = (f'<p class="q">{esc(it["snippet"])}</p>' if it.get("snippet")
                    else '<p class="sm">Text in the full change file; open the company page to load it.</p>')
            body.append(f'<div class="ci">{chip(label(CHANGE_LABELS, it["change_type"]), "m")}'
                        f'{tag_chips(it.get("tags") or [])}{snip}</div>')
        more = len(g["items"]) - len(its)
        if more > 0:
            body.append(f'<p class="sm">{plural(more, "more change")} in this comparison.</p>')
        co = f'<div class="cn">{company_link(d, cik, True)}</div>' if cik_of is None else ""
        rows.append(
            f'<div class="it" data-rec="change" data-kind="{esc(g["kind"])}"><div class="sm">{esc(fmt_date(f2["filed_date"] if f2 else ""))}</div>'
            f'<div>{co}<div class="sm">{esc(label(SECTION_LABELS, g["kind"]))}</div><div class="sm">{plural(len(g["items"]), "change")}</div></div>'
            f'<div class="cis">{"".join(body)}</div>'
            f'<div class="sm links">{filing_link(f2)}<span>compared with</span>{filing_link(f1)}</div></div>')
    return "".join(rows), shown


def inquiry_table(d: SiteData, inqs: list[dict], filings: list[dict]) -> str:
    rows = []
    for i in inqs:
        v = i["id"] in d.verified_ids
        rows.append(
            f'<tr id="{esc(i["id"])}" data-rec="inquiry" data-inq="{esc(i["id"])}">'
            f'<td data-label="Inquiry" class="ti"><a href="/inquiry/{esc(i["id"])}/" data-select="{esc(i["id"])}">{esc(i["title"])}</a>'
            f'<small>{esc(i.get("agency_or_court") or "")}</small></td>'
            f'<td data-label="Mentions">{mention_squares(i, filings)}<small>{sec_link(i["first_mentioned"]["url"], esc(fmt_date(i["first_mentioned"]["filed_date"])))}'
            f' to {sec_link(i["last_mentioned"]["url"], esc(fmt_date(i["last_mentioned"]["filed_date"])))}</small></td>'
            f'<td data-label="Status">{status_chip(i, v)}</td></tr>')
    lo = filings[0]["filed_date"][:4] if filings else ""
    hi = filings[-1]["filed_date"][:4] if filings else ""
    yr = lo if lo == hi else f"{lo} to {hi}"
    return (f'<table class="tbl stack inq"><thead><tr><th>Inquiry</th><th>Mentions across {plural(len(filings), "filing")}, {yr}</th>'
            f'<th>Status</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'
            '<ul class="sm legend row"><li><i class="ev"></i>First mentioned or wording changed</li><li><i class="on"></i>Between '
            'first and last mention</li><li><i class="off"></i>After the last mention</li></ul>')


def inquiry_panel(d: SiteData, i: dict, hidden: bool) -> str:
    h = " hidden" if hidden else ""
    n = len(i["events"])
    return (f'<div class="inqd" id="d-{esc(i["id"])}"{h}><div class="eyebrow">Selected inquiry</div>'
            f'<h3>{esc(i["title"])}</h3><div class="note">{status_sentence(d, i)}</div>'
            f'<p class="sm span">First mentioned in {filing_link(i["first_mentioned"])}, last mentioned in {filing_link(i["last_mentioned"])}.</p>'
            f'{more(f"Show what the company said, {plural(min(n, 3), "excerpt")}", event_rows(d, i, 3))}'
            f'{btn(f"/inquiry/{i["id"]}/", f"Full timeline, {plural(n, "event")}")}</div>')


def _sort_inquiries(d: SiteData, inqs: list[dict]) -> list[dict]:
    order = {"mentioned_in_latest": 1, "not_in_latest": 2, "outcome_stated": 3}
    return sorted(inqs, key=lambda i: (0 if i["id"] in d.verified_ids else order.get(i["status"], 4),
                                       _neg(i["last_mentioned"]["filed_date"]), i["id"]))


def _neg(date: str) -> str:
    """Sort key for newest first within an ascending sort."""
    return "".join(chr(0x7f - ord(ch)) for ch in date)


def flag_row(d: SiteData, f: dict, company: bool = True) -> str:
    co = f'<td data-label="Company" class="c">{company_link(d, f["cik"], True)}</td>' if company else ""
    det = f.get("detail") or {}
    extra = chip("Senior officer or director departure", "q") if det.get("weight") == "higher" else ""
    return (f'<tr data-rec="flag" data-type="{esc(f["flag_type"])}"><td data-label="Date" class="nw">{esc(fmt_date(f["date"]))}</td>{co}'
            f'<td data-label="Flag">{esc(label(FLAG_LABELS, f["flag_type"]))} {extra}</td>'
            f'<td data-label="What the filing says" class="q">{esc(f.get("excerpt") or "")}</td>'
            f'<td data-label="Filing" class="nw">{sec_link(f.get("url"), esc(f.get("form") or "Filing"))}</td></tr>')


def _shares(x) -> str:
    try:
        return f"{float(x):,.0f}"
    except (TypeError, ValueError):
        return ""


def plan_detail(p: dict) -> str:
    det = p.get("detail") or {}
    bits = []
    if p["event"] == "adopted":
        if det.get("plan_type") == "non_rule_10b5_1":
            bits.append("Non-Rule 10b5-1 arrangement.")
        if det.get("adoption_date"):
            bits.append(f'Adopted {fmt_date(det["adoption_date"])}.')
        if det.get("aggregate_shares"):
            bits.append(f'Up to {_shares(det["aggregate_shares"])} shares.')
        if det.get("expiration_date"):
            bits.append(f'Scheduled to expire {fmt_date(det["expiration_date"])}.')
        if det.get("days_to_first_trade") is not None:
            bits.append(f'First reported trade {det["days_to_first_trade"]} days after adoption.')
    elif p["event"] == "terminated":
        if det.get("termination_date"):
            bits.append(f'Terminated {fmt_date(det["termination_date"])}.')
        if det.get("aggregate_shares"):
            bits.append(f'Plan covered up to {_shares(det["aggregate_shares"])} shares.')
    else:
        tx = det.get("transactions") or []
        sold = sum(float(t.get("shares") or 0) for t in tx if t.get("code") == "S")
        if sold:
            bits.append(f"{_shares(sold)} shares sold.")
        elif tx:
            bits.append(f"{plural(len(tx), 'transaction')} reported.")
        if det.get("adoption_date"):
            bits.append(f'Plan adopted {fmt_date(det["adoption_date"])}.')
        if det.get("days_from_adoption") is not None:
            bits.append(f'{det["days_from_adoption"]} days from adoption.')
    return esc(" ".join(bits))


def plan_row(d: SiteData, p: dict, company: bool = True) -> str:
    det = p.get("detail") or {}
    co = f'<td data-label="Company" class="c">{company_link(d, p["cik"], True)}</td>' if company else ""
    mark = chip("First trade under 90 days after adoption", "q") if det.get("gap_under_90_days") else ""
    return (f'<tr data-rec="plan" data-type="{esc(p["event"])}"><td data-label="Date" class="nw">{esc(fmt_date(p["date"]))}</td>{co}'
            f'<td data-label="Person"><b>{esc(p.get("person") or "")}</b><small>{esc(p.get("role") or "")}</small></td>'
            f'<td data-label="Event">{esc(label(PLAN_LABELS, p["event"]))}</td>'
            f'<td data-label="Detail">{plan_detail(p)} {mark}</td>'
            f'<td data-label="Filing" class="nw">{sec_link(p.get("url"), esc("Form " + p["form"] if p.get("form") in ("4", "4/A") else (p.get("form") or "Filing")))}</td></tr>')


def _collapse(rows: list[str], open_n: int, what: str) -> str:
    """First ``open_n`` rows visible, the rest in a <details> that works without JS."""
    if len(rows) <= open_n:
        return "".join(rows), ""
    return "".join(rows[:open_n]), "".join(rows[open_n:])


KIND_PLAIN = {
    "q": ("No longer mentioned", "Reported for a while, then missing from an annual report that was read in full."),
    "n": ("Not in the latest filing", "Missing from the newest report. Not yet checked against a full annual report."),
    "o": ("Outcome reported", "The company stated an outcome, such as a settlement or a ruling."),
    "m": ("Still being reported", "Described in the company’s latest filing."),
}
KIND_ORDER = ("q", "n", "o", "m")

FLAG_PLAIN = {
    "officer_director_change": "An executive or board member left or joined.",
    "periodic_report_amendment": "A report was refiled with corrections.",
    "late_filing_notice": "The company told the SEC a report would be late.",
    "delisting_notice": "A notice about its stock exchange listing.",
    "material_impairment": "A large write-down of the value of an asset.",
    "non_reliance": "Earlier financial statements should no longer be relied on.",
    "auditor_change": "The company changed its outside auditor.",
    "cybersecurity_incident": "A significant cyber incident was reported.",
    "cover_error_correction": "The report corrects an error in earlier statements.",
    "cover_recovery_analysis": "Executive pay may have to be recovered.",
    "cover_icfr_attestation_absent": "No auditor sign-off on internal controls.",
    "flag_cluster": "Several kinds of flag within one year.",
}
# rarer kinds, drawn in the accent colour
HEAVY_FLAGS = ("non_reliance", "auditor_change", "late_filing_notice", "material_impairment", "delisting_notice",
               "cybersecurity_incident")
STEPS_MAX = 8
COMPARISON_ROWS = 12


def more(summary: str, body: str, open_: bool = False) -> str:
    """Detail a reader can open. Works without JavaScript."""
    if not body:
        return ""
    return f'<details class="more"{" open" if open_ else ""}><summary>{summary}</summary><div class="morein">{body}</div></details>'


def _is(n: int, one: str, many: str) -> str:
    return f"{num(n)} {one if n == 1 else many}"


def inquiry_sentence(name: str, n: dict, total: int, since: str, filings: int) -> str:
    """One plain sentence on a company's inquiries."""
    if not total:
        return (f'<p class="plain">{esc(name)} has not described a government inquiry in the '
                f'{plural(filings, "filing")} read.</p>')
    parts = []
    if n.get("q"):
        parts.append(f'<b class="r">{_is(n["q"], "is", "are")} no longer mentioned</b> in its filings')
    if n.get("o"):
        parts.append(f'{_is(n["o"], "has", "have")} an outcome the company reported')
    if n.get("m"):
        parts.append(f'{_is(n["m"], "is", "are")} still being reported')
    if n.get("n"):
        parts.append(f'{_is(n["n"], "was", "were")} left out of the latest filing')
    tail = (", ".join(parts[:-1]) + " and " + parts[-1]) if len(parts) > 1 else parts[0]
    tail = tail[0].upper() + tail[1:] if not tail.startswith("<b") else tail
    return (f'<p class="plain">{esc(name)} has told investors about <b>'
            f'{plural(total, "government inquiry", "government inquiries")}</b> since {esc(since)}. {tail}.</p>')


def status_bar(n: dict) -> str:
    """One bar split by where the inquiries stand."""
    order = [k for k in KIND_ORDER if n.get(k)]
    if not order:
        return ""
    seg = "".join(f'<i class="{k}" style="flex:{n[k]}"></i>' for k in order)
    key = "".join(f'<div style="flex:{n[k]}"><i class="{k}"></i><b>{num(n[k])}</b>{esc(KIND_PLAIN[k][0])}</div>' for k in order)
    return f'<div class="seg" aria-hidden="true">{seg}</div><div class="segk">{key}</div>'


def kinds_row(c: dict, bars: bool = True) -> str:
    """Added, reworded and removed paragraphs as three numbers."""
    tot = max(sum(c.get(k, 0) for k in ("added", "modified", "removed")), 1)
    items = [("added", "paragraphs added", "New text that was not in the previous filing.", ""),
             ("modified", "paragraphs reworded", "Same subject, different words or amounts.", ""),
             ("removed", "paragraphs removed", "Text in the previous filing that is gone from this one.", " rm")]
    out = []
    for k, cap, text, cls in items:
        bar = f'<div class="bar" style="width:{c.get(k, 0) / tot * 100:.0f}%"></div>' if bars else ""
        out.append(f'<div class="kind{cls}"><b>{num(c.get(k, 0))}</b><span>{cap}</span><p>{text}</p>{bar}</div>')
    return f'<div class="kinds">{"".join(out)}</div>'


def big3(items: list[tuple[str, str, bool]]) -> str:
    return '<div class="big3">' + "".join(
        f'<div{" class=a" if hot else ""}><b>{esc(v)}</b>{esc(t)}</div>' for v, t, hot in items) + "</div>"


def dot_rows(rows: list[tuple[str, list[tuple[str, str]], bool, str]], dom: tuple[int, int], lab: str = "") -> str:
    """One row per label, one dot per dated record. rows: (label html, [(date, title)], accent, href)."""
    if not rows:
        return ""
    out = []
    for lab_html, dots, hot, href in rows:
        bs = "".join(f'<b style="left:{charts.pos(dt, dom)}%" title="{esc(t)}"></b>' for dt, t in dots)
        inner = f'<span class="tn">{lab_html}</span><span class="tk">{bs}</span><span class="te">{num(len(dots))}</span>'
        cls = f'tr{" hot" if hot else ""}'
        out.append(f'<a class="{cls}" href="{esc(href)}">{inner}</a>' if href else f'<span class="{cls}">{inner}</span>')
    years = "".join(f"<span>{y}</span>" for y in range(dom[0], dom[1]))
    axis = f'<div class="tr ax" aria-hidden="true"><span class="tn"></span><span class="tk yrs">{years}</span><span class="te"></span></div>'
    st = f"--y:{dom[1] - dom[0]}" + (f";--lab:{lab}" if lab else "")
    return f'<div class="tl dotrow" style="{st}">{"".join(out)}{axis}</div>'


def _year_before(date: str) -> str:
    return f"{int(date[:4]) - 1}{date[4:]}"


def company_page(L: Layout, cik: str) -> str:
    d = L.d
    b = d.companies[cik]
    c = b["company"]
    name = display_name(c["name"])
    short = short_name(c["name"])
    filings = b["filings"]
    inqs = b["inquiries"]
    nch = sum(v["indexed"] for v in b["change_counts"].values())
    ntot = sum(v["total"] for v in b["change_counts"].values())
    flags = sorted(d.flags_by_cik.get(cik, []), key=lambda f: (f["date"], f["id"]), reverse=True)
    plans = sorted(d.plans_by_cik.get(cik, []), key=lambda p: (p["date"], p["id"]), reverse=True)
    lo, hi = (filings[0]["filed_date"], filings[-1]["filed_date"]) if filings else (None, None)
    y0 = lo[:4] if lo else ""
    cdom = (int(lo[:4]), int(hi[:4]) + 1) if lo else charts.domain(d)
    meta = [f'Ticker {esc(c.get("ticker") or "none")}', f"CIK {esc(cik)}"]
    if filings:
        meta.append(f"{plural(len(filings), 'filing')} read, {esc(fmt_month(lo))} to {esc(fmt_month(hi))}")
        meta.append(f'Latest: {sec_link(filings[-1]["url"], esc(filings[-1]["form"]) + " filed " + esc(fmt_date(hi)))}')

    kn: dict[str, int] = {}
    for i in inqs:
        k = charts.kind(d, i)
        kn[k] = kn.get(k, 0) + 1
    order = [k for k in KIND_ORDER if kn.get(k)]

    # the newest comparison
    fdate = lambda g: d.filing_by_acc.get(g["to_accession"], {}).get("filed_date", "")  # noqa: E731
    groups = sorted(b["changes"], key=lambda g: (fdate(g), g["kind"]), reverse=True)
    latest = fdate(groups[0]) if groups else ""
    lf = d.filing_by_acc.get(groups[0]["to_accession"], {}) if groups else {}
    lc: dict[str, int] = {}
    for g in groups:
        if fdate(g) == latest:
            for it in g["items"]:
                lc[it["change_type"]] = lc.get(it["change_type"], 0) + 1
    lname = f'{esc(lf.get("form", ""))} filed {esc(fmt_date(lf.get("filed_date")))}' if lf else ""

    shown_flags = [f for f in flags if f["flag_type"] != "flag_cluster" and (not lo or f["date"] >= y0)]
    year_flags = [f for f in shown_flags if hi and f["date"] > _year_before(hi)]
    adopted = sum(1 for p in plans if p["event"] == "adopted")
    trades = sum(1 for p in plans if p["event"] == "trade_under_plan")

    asks = f"""<div class="asks">
<a class="ask" href="#inquiries"><div class="cap">Inquiries</div><h2>Who is asking {esc(short)} questions, and what happened next?</h2><div class="viz">{charts.agency_bars(d, inqs, 3) or big3([("0", "inquiries described", False)])}</div><div class="go">See {plural(len(inqs), "inquiry", "inquiries")} {ARROW}</div></a>
<a class="ask" href="#changes"><div class="cap">Changes</div><h2>What did the latest filing change in the legal text?</h2><div class="viz">{big3([(num(lc.get("added", 0)), "added", False), (num(lc.get("modified", 0)), "reworded", False), (num(lc.get("removed", 0)), "removed", True)])}</div><div class="go">{lname or "No comparison yet"} {ARROW}</div></a>
<a class="ask" href="#flags"><div class="cap">Flags</div><h2>Any leadership, auditor or reporting events?</h2><div class="viz">{big3([(num(len(year_flags)), "in the last 12 months", False), (num(len(shown_flags)), f"since {y0}", False)])}</div><div class="go">See the timeline {ARROW}</div></a>
<a class="ask" href="#plans"><div class="cap">Plans</div><h2>Are insiders selling under preset trading plans?</h2><div class="viz">{big3([(num(adopted), "plans adopted", False), (num(trades), "trades reported", False)])}</div><div class="go">See the records {ARROW}</div></a></div>"""

    head = f"""<section class="pagehead co"><div class="wrap"><div class="crumb"><a href="/companies/">Companies</a> / {esc(name)}</div>
<h1>{esc(name)}</h1><div class="meta">{"".join(f"<span>{m}</span>" for m in meta)}</div></div></section>
<section class="sec tight"><div class="wrap">{inquiry_sentence(short, kn, len(inqs), y0, len(filings))}{status_bar(kn)}{asks}</div></section>"""

    if inqs:
        grp = ""
        for k in order:
            rows = [i for i in charts.by_quiet_then_recent(d, inqs) if charts.kind(d, i) == k]
            grp += (f'<div class="grp"><h3 class="gh"><i class="dot {k}"></i>{esc(KIND_PLAIN[k][0])} · {num(len(rows))}'
                    f'<span>{esc(KIND_PLAIN[k][1])}</span></h3>{charts.timeline(d, rows, company=False, select=True, dom=cdom)}</div>')
        shown_first = [i for k in order for i in charts.by_quiet_then_recent(d, inqs) if charts.kind(d, i) == k]
        panels = "".join(inquiry_panel(d, i, n > 0) for n, i in enumerate(shown_first))
        inq_body = (f'<div class="inqgrid"><div class="ccard">{grp}{charts.timeline_legend(quiet=bool(kn.get("q")), ticks=True)}</div>'
                    f'<div class="card panel" data-panels>{panels}</div></div>')
    else:
        inq_body = ('<p class="note">No government inquiry has been identified in this company’s legal '
                    'disclosures so far.</p>')
    inq = f"""<section class="sec" id="inquiries"><div class="wrap">{sechead("Inquiries, and where each one stands.",
        "Each line runs from the first filing that mentions an inquiry to the last. Select one to read what the company said.")}{inq_body}</div></section>"""

    for g in groups:
        g["_cik"] = cik
    items, shown = change_items(d, groups, cik_of=lambda g: cik, cap=COMPANY_CHANGES_MAX)
    counts = " · ".join(f'{label(SECTION_LABELS, k)} {num(v["indexed"])}' for k, v in b["change_counts"].items())
    load = ""
    if b.get("change_files"):
        load = (f'<div class="loadall" data-load-changes="{esc(cik)}" data-name="{esc(short)}">'
                f'<button type="button" class="btn">Load all {num(nch)} changes with full text {ARROW}</button>'
                f'<p class="sm">Loads this company’s change files ({num(ntot)} records including boilerplate) '
                f'from <a href="/data/">the data downloads</a>.</p></div>')
    if groups:
        dates = [fdate(g) for g in groups for _ in g["items"]]
        ch_body = (kinds_row(lc)
                   + chart_card(f"Changes found in every filing since {y0}", charts.quarters_count(d, dates, "changes"), cls="wide")
                   + more("Read the biggest change in the latest filing", recent_diffs(d, cik, 1), True)
                   + more(f"Show the {num(shown)} most recent of {num(nch)} changes with their text",
                          f'<p class="sm">{esc(counts)}. Boilerplate is left out.</p><div class="feed" data-feed>{items}</div>{load}'))
    else:
        ch_body = '<p class="note">No changes found between this company’s filings.</p>'
    ch = f"""<section class="sec" id="changes"><div class="wrap">{sechead("What the latest filing changed.",
        (f"The {lname}, compared with the filing before it. " if lname else "") + "Routine date and numbering updates are left out.")}{ch_body}</div></section>"""

    by: dict[str, list[dict]] = {}
    for f in shown_flags:
        by.setdefault(f["flag_type"], []).append(f)
    rows = [(esc(label(FLAG_LABELS, t)), [(f["date"], fmt_date(f["date"])) for f in fs], t in HEAVY_FLAGS, "")
            for t, fs in sorted(by.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    frows = [flag_row(d, f, company=False) for f in flags[:COMPANY_FLAGS_MAX]]
    a, rest = _collapse(frows, COMPANY_ROWS_OPEN, "flags")
    fnote = (f'<p class="sm">Showing the {num(COMPANY_FLAGS_MAX)} most recent of {num(len(flags))}. All records are in '
             f'<a href="/data/">flags.ndjson.gz</a>.</p>' if len(flags) > COMPANY_FLAGS_MAX else "")
    ftable = (f'<div class="scroll"><table class="tbl stack"><thead><tr><th>Date</th><th>Flag</th><th>What the filing says</th><th>Filing</th></tr></thead>'
              f'<tbody>{a}</tbody>{f"<tbody class=more-rows>{rest}</tbody>" if rest else ""}</table></div>'
              + (f'<button type="button" class="btn ghost" data-more>Show all {num(len(frows))} {ARROW}</button>' if rest else "")
              + fnote) if flags else ""
    fl_body = ((f'<div class="ccard">{dot_rows(rows, cdom)}</div>' if rows else "")
               + more(f"Show {plural(len(flags), 'event')} with what each filing says", ftable)
               ) if flags else '<p class="note">No governance flags for this company.</p>'
    flsec = f"""<section class="sec" id="flags"><div class="wrap">{sechead("Leadership, auditor and reporting events.",
        "Each dot is one filing of that kind. A dot says the filing exists and what it states. It is not an accusation.")}{fl_body}</div></section>"""

    prows = [plan_row(d, p, company=False) for p in plans[:COMPANY_PLANS_MAX]]
    a, rest = _collapse(prows, COMPANY_ROWS_OPEN, "plans")
    pnote = (f'<p class="sm">Showing the {num(COMPANY_PLANS_MAX)} most recent of {num(len(plans))}. All records are in '
             f'<a href="/data/">plans.ndjson.gz</a>.</p>' if len(plans) > COMPANY_PLANS_MAX else "")
    ptable = (f'<div class="scroll"><table class="tbl stack"><thead><tr><th>Date</th><th>Person</th><th>Event</th><th>Detail</th><th>Filing</th></tr></thead>'
              f'<tbody>{a}</tbody>{f"<tbody class=more-rows>{rest}</tbody>" if rest else ""}</table></div>'
              + (f'<button type="button" class="btn ghost" data-more>Show all {num(len(prows))} {ARROW}</button>' if rest else "")
              + pnote) if plans else ""
    if plans:
        pdates = [(p["date"], p["event"]) for p in plans if not lo or p["date"] >= y0]
        prow = [(esc(label(PLAN_LABELS, ev)), [(dt, fmt_date(dt)) for dt, e in pdates if e == ev], False, "")
                for ev in ("adopted", "terminated", "trade_under_plan") if any(e == ev for _, e in pdates)]
        pl_body = (f'<div class="ccard">{dot_rows(prow, cdom)}</div>' if prow else "") + more(f"Show {plural(len(plans), 'plan record')}", ptable)
    else:
        pl_body = '<p class="note">No Rule 10b5-1 plan records for this company.</p>'
    plsec = f"""<section class="sec" id="plans"><div class="wrap">{sechead("Insider trading plans.",
        "Rule 10b5-1 plans let officers and directors sell shares on a preset schedule. Each dot is a plan adopted or terminated, or a trade reported under one.")}{pl_body}</div></section>"""

    frs = []
    for f in reversed(filings):
        secs = f.get("sections") or {}
        found = ", ".join(label(SECTION_LABELS, k) for k in ("legal_proceedings", "contingencies", "risk_factors") if k in secs)
        frs.append(f'<tr><td data-label="Filed" class="nw">{esc(fmt_date(f["filed_date"]))}</td><td data-label="Form">{esc(f["form"])}</td>'
                   f'<td data-label="Period">{esc(fmt_date(f.get("report_date")))}</td><td data-label="Sections read">{esc(found)}</td>'
                   f'<td data-label="Filing" class="nw">{sec_link(f["url"], "Open on sec.gov")}</td></tr>')
    ftab = (f'<div class="scroll"><table class="tbl stack"><thead><tr><th>Filed</th><th>Form</th><th>Period</th><th>Sections read</th><th>Filing</th></tr></thead><tbody>{"".join(frs)}</tbody></table></div>')
    fi = f"""<section class="sec" id="filings"><div class="wrap">{sechead("Where this comes from.",
        f"{plural(len(filings), 'annual or quarterly report')} with a legal proceedings or contingencies section. <a href=\"/api/v1/company/{esc(cik)}.json\">Company data file</a>.")}
{more(f"Show the {plural(len(filings), 'filing')} read", ftab)}</div></section>"""
    return L.page(name, head + inq + ch + flsec + plsec + fi, "Companies",
                  description=f"What {name} has disclosed in SEC filings about government inquiries and legal matters, filing by filing.")


def inquiries_page(L: Layout) -> str:
    d = L.d
    inqs = sorted(d.inquiries, key=lambda i: (display_name(i["company_name"]).lower(), _neg(i["last_mentioned"]["filed_date"]), i["id"]))
    rows = []
    for i in inqs:
        v = i["id"] in d.verified_ids
        st = "went_quiet" if v else i["status"]
        rows.append(
            f'<tr data-rec="inquiry" data-status="{esc(st)}" data-cik="{esc(i["cik"])}">'
            f'<td data-label="Company" class="c">{company_link(d, i["cik"], True)}</td>'
            f'<td data-label="Inquiry"><a href="/inquiry/{esc(i["id"])}/">{esc(i["title"])}</a><small>{esc(i.get("agency_or_court") or "")}</small></td>'
            f'<td data-label="First mentioned">{filing_link(i["first_mentioned"])}</td>'
            f'<td data-label="Last mentioned">{filing_link(i["last_mentioned"])}</td>'
            f'<td data-label="Status">{status_chip(i, v)}</td></tr>')
    counts = {}
    for i in inqs:
        k = "went_quiet" if i["id"] in d.verified_ids else i["status"]
        counts[k] = counts.get(k, 0) + 1
    sopts = [("went_quiet", WENT_QUIET_LABEL), ("mentioned_in_latest", status_label("mentioned_in_latest")),
             ("not_in_latest", status_label("not_in_latest")), ("outcome_stated", status_label("outcome_stated"))]
    so = "".join(f'<option value="{k}">{esc(t)} ({num(counts.get(k, 0))})</option>' for k, t in sopts)
    cos = sorted({i["cik"] for i in inqs}, key=lambda c: display_name(d.name(c)).lower())
    co = "".join(f'<option value="{esc(c)}">{esc(display_name(d.name(c)))}</option>' for c in cos)
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Inquiries</div>
<h1>Inquiries.</h1><p class="lead">{plural(len(inqs), "government inquiry", "government inquiries")} disclosed by {plural(len(cos), "company", "companies")}: subpoenas, investigations and civil demands, each followed from first mention to last.</p></div></section>
<section class="sec tight"><div class="wrap">
<div class="trio two-up">{chart_card(f"{plural(len(inqs), 'inquiry', 'inquiries')} · one dot each", charts.status_dots(d, inqs))}{chart_card("By agency · red went quiet", charts.agency_bars(d, inqs, 8), "An inquiry that names two agencies counts for both.")}</div>
<div class="filters" data-filter="inqtable"><label>Status <select data-key="status"><option value="">All statuses</option>{so}</select></label>
<label>Company <select data-key="cik"><option value="">All companies</option>{co}</select></label><span class="sm count" aria-live="polite"></span></div>
<table class="tbl stack compact" id="inqtable" data-page="60"><thead><tr><th>Company</th><th>Inquiry</th><th>First mentioned</th><th>Last mentioned</th><th>Status</th></tr></thead><tbody>{"".join(rows)}</tbody></table>
<p class="sm">“{esc(status_label("not_in_latest"))}” is literal: the latest filing does not contain the matter. Many companies restate matters only in the annual report, so a matter can be missing from a quarterly report and still be live. <a href="/how-it-works/">How statuses are set</a>.</p></div></section>"""
    return L.page("Inquiries", body, "Inquiries")


def _span(a: str, b: str) -> str:
    m = (int(b[:4]) - int(a[:4])) * 12 + int(b[5:7]) - int(a[5:7])
    if m < 1:
        return ""
    if m < 24:
        return plural(m, "month")
    y, r = divmod(m, 12)
    return f"{y} years" + (f" and {plural(r, 'month')}" if r else "")


def inquiry_plain(d: SiteData, i: dict, k: str) -> str:
    """The inquiry's history in one or two plain sentences."""
    name = esc(short_name(i["company_name"]))
    fm, lm = i["first_mentioned"]["filed_date"], i["last_mentioned"]["filed_date"]
    first = f'{name} first told investors about this in <b>{esc(fmt_month(fm, True))}</b>'
    span = _span(fm, lm)
    kept = f" and kept reporting it for {span}" if span else ""
    if k == "q":
        ann = d.first_annual_after(i["cik"], lm)
        end = (f'<b class="r">Its {esc(fmt_month(ann["filed_date"], True))} annual report no longer mentions it.</b>' if ann
               else '<b class="r">A later annual report no longer mentions it.</b>')
        return f'<p class="plain">{first}{kept}. {end}</p>'
    if k == "m":
        return f'<p class="plain">{first} and <b>still describes it</b> in its latest filing, from {esc(fmt_month(lm, True))}.</p>'
    if k == "o":
        return (f'<p class="plain">{first}{kept}. <b>The filings state an outcome</b>, and the last mention was in '
                f'{esc(fmt_month(lm, True))}.</p>')
    return (f'<p class="plain">{first}{kept}. The last mention was in {esc(fmt_month(lm, True))}, and it is '
            f'<b>not in the latest filing</b>.</p>')


def _steps(d: SiteData, i: dict, evs: list[dict], k: str) -> str:
    def step(date: str, text: str, cls: str = "") -> str:
        return f'<div class="step{cls}"><b>{esc(date)}</b><span>{esc(text)}</span></div>'
    out = []
    for n, e in enumerate(evs):
        last = n == len(evs) - 1
        text = "Last mention" if last and len(evs) > 1 and k != "m" else "First mention" if n == 0 else "Wording changed"
        out.append(step(fmt_month(e["date"]), text, " last" if last else ""))
    if len(out) > STEPS_MAX:
        cut = len(out) - STEPS_MAX + 1
        out = out[:3] + [step("…", f"{plural(cut, 'more change')} in wording", " gap")] + out[3 + cut:]
    if k == "q":
        ann = d.first_annual_after(i["cik"], i["last_mentioned"]["filed_date"])
        if ann:
            out.append(step(fmt_month(ann["filed_date"]), "Annual report read in full. Not found.", " q"))
    elif k == "n":
        fs = d.companies[i["cik"]]["filings"]
        if fs:
            out.append(step(fmt_month(fs[-1]["filed_date"]), "Not in the latest filing.", " q"))
    return f'<div class="steps">{"".join(out)}</div>'


def _wording_rows(d: SiteData, evs: list[dict]) -> list[str]:
    rows = []
    for n, e in enumerate(evs):
        f = d.filing_by_acc.get(e["accession"], {})
        prev = evs[n - 1].get("excerpt") if n else None
        if n == 0:
            what, body = "What it first said", f'<div class="diff q">{esc(e.get("excerpt") or "")}</div>'
        elif e.get("excerpt") == prev:
            what, body = "No change in wording", '<p class="sm">Same wording as the filing before.</p>'
        else:
            what, body = "What changed", f'<div class="diff q">{trim_diff(prev, e.get("excerpt"), 12)}</div>'
        form = esc(f.get("form") or "Filing")
        rows.append(f'<div class="wc" data-rec="event"><div class="wd">{esc(fmt_date(e["date"]))}<span>{what}</span>'
                    f'<span>{sec_link(e.get("url"), f"{form} on sec.gov")}</span></div>{body}</div>')
    return rows


QUIET_CHART_MAX = 30  # lines drawn before the rest go behind an openable row

QUIET_RULES = """<ol>
<li>The latest filing of a form that has carried the matter leaves it out.</li>
<li>An annual report (10-K) filed after the last mention also leaves it out. Many companies restate matters only in the annual report, so absence from a quarterly report alone is not enough.</li>
<li>No reviewer found the matter still present in other words, folded into another paragraph, or with an outcome stated.</li>
<li>A reviewer read the complete legal proceedings and contingencies sections of that annual report and recorded that the matter is absent.</li></ol>"""


def inquiry_page(L: Layout, i: dict) -> str:
    d = L.d
    k = charts.kind(d, i)
    name = display_name(i["company_name"])
    evs = [e for e in i["events"] if e["change_type"] != "not_mentioned" and e.get("excerpt")]
    merged = (f'<p class="sm">Combined from {plural(len(i["merged_from"]) + 1, "thread")} that a reviewer found to be '
              f'the same matter.</p>' if i.get("merged_from") else "")
    review = ("Reviewed in a batch labelling pass." if i.get("review") == "model"
              else "Built by rules; not yet reviewed.")
    who = esc((i.get("agency_or_court") or "Not named").replace(";", " and"))
    fm, lm = i["first_mentioned"], i["last_mentioned"]
    facts = f"""<div class="facts4" data-rec="inquiry"><div><span>Who is asking</span><b>{who}</b></div>
<div><span>First mentioned</span><b>{esc(fmt_month(fm["filed_date"], True))}</b><small>{filing_link(fm)}</small></div>
<div><span>Last mentioned in</span><b>{esc(fmt_month(lm["filed_date"], True))}</b><small>{filing_link(lm)}</small></div>
<div><span>Wording</span><b>{plural(len(evs), "version")} across its filings</b></div></div>"""
    rows = _wording_rows(d, evs)
    if len(rows) > 7:
        mid = len(rows) - 5
        wc = rows[0] + more(f"Show {plural(mid, 'earlier change')} in wording", "".join(rows[1:1 + mid])) + "".join(rows[1 + mid:])
    else:
        wc = "".join(rows)
    how = f'<div class="note">{status_sentence(d, i)}</div>' + (QUIET_RULES if k == "q" else "") + \
        '<p class="sm">The status describes the filings. It says nothing about the state of the inquiry itself. <a href="/how-it-works/">How statuses are set</a>.</p>'
    dl = "".join(f"<div><dt>{a}</dt><dd>{b}</dd></div>" for a, b in [
        ("Company", company_link(d, i["cik"])), ("Type", esc(label(MATTER_LABELS, i.get("matter_type")))),
        ("Status", status_chip(i, k == "q")), ("Review", esc(review)),
        ("Record id", f'<span class="mono">{esc(i["id"])}</span>')])
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/inquiries/">Inquiries</a> / <a href="/company/{esc(i["cik"])}/">{esc(name)}</a></div>
<span class="pill {k}">{esc(KIND_PLAIN[k][0])}</span><h1 class="h1s">{esc(i["title"])}</h1></div></section>
<section class="sec tight"><div class="wrap">{inquiry_plain(d, i, k)}{facts}</div></section>
<section class="sec"><div class="wrap">{sechead("The story in the filings.", "Each step is a filing that first mentioned the inquiry or changed how it was described.")}
<div class="ccard">{_steps(d, i, evs, k)}</div>
{more("How this status was set" if k != "q" else "What “no longer mentioned” means, and how this was checked", how)}</div></section>
<section class="sec"><div class="wrap">{sechead("How the wording changed.", "Words the company removed are struck through. Words it added are highlighted.")}{merged}
<div class="wcs">{wc}</div>{more("Record details", f'<dl class="facts">{dl}</dl>')}</div></section>"""
    return L.page(f'{i["title"]} ({short_name(i["company_name"])})', body, "Inquiries",
                  description=f'{name}: {i["title"]}. Every mention in SEC filings, with links to each filing.')


def went_quiet_page(L: Layout) -> str:
    d = L.d
    wq = sorted(d.went_quiet, key=lambda i: (i["last_mentioned"]["filed_date"], i["id"]), reverse=True)
    rows = []
    for i in wq:
        ann = d.first_annual_after(i["cik"], i["last_mentioned"]["filed_date"])
        rows.append(
            f'<tr data-rec="inquiry"><td data-label="Company" class="c">{company_link(d, i["cik"], True)}</td>'
            f'<td data-label="Inquiry"><a href="/inquiry/{esc(i["id"])}/">{esc(i["title"])}</a><small>{esc(i.get("agency_or_court") or "")}</small></td>'
            f'<td data-label="First mentioned">{filing_link(i["first_mentioned"])}</td>'
            f'<td data-label="Last mentioned in">{filing_link(i["last_mentioned"])}</td>'
            f'<td data-label="Checked against">{filing_link(ann) if ann else ""}</td>'
            f'<td data-label="Status">{chip(WENT_QUIET_LABEL, "q")}</td></tr>')
    table = (f'<table class="tbl stack"><thead><tr><th>Company</th><th>Inquiry</th><th>First mentioned</th><th>Last mentioned in</th>'
             f'<th>Annual report checked</th><th>Status</th></tr></thead><tbody>{"".join(rows)}</tbody></table>') if rows else ""
    ncos = len({i["cik"] for i in wq})
    plain = (f'<p class="plain"><b class="r">{plural(len(wq), "inquiry", "inquiries")}</b> at {plural(ncos, "company", "companies")} '
             f'{"was" if len(wq) == 1 else "were"} reported for a while and then left out of the filings, with no outcome stated.</p>'
             if wq else '<p class="note">No inquiry has passed all four checks yet.</p>')
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Went quiet</div>
<h1>Inquiries that went quiet.</h1><p class="lead">A company told investors about an inquiry, then stopped mentioning it. Each one here was checked by reading the complete legal sections of the next annual report.</p></div></section>
<section class="sec tight"><div class="wrap">{plain}{chart_card("First mention to last mention · dashed since" + (f" · the {QUIET_CHART_MAX} most recent" if len(wq) > QUIET_CHART_MAX else ""), charts.timeline(d, wq[:QUIET_CHART_MAX], ticks=False), "Select a line to read what the company said.", cls="wide") if wq else ""}
{more(f"Show the other {num(len(wq) - QUIET_CHART_MAX)} on the chart", charts.timeline(d, wq[QUIET_CHART_MAX:], ticks=False)) if len(wq) > QUIET_CHART_MAX else ""}
{more(f"Show {plural(len(wq), 'inquiry', 'inquiries')} as a table, with links to each filing", table)}
{more("What it takes to be listed", QUIET_RULES + '<p class="sm">“No longer mentioned” is a fact about the filings. It says nothing about the state of the inquiry itself. Matters that pass the first three rules but have not had the fourth check are not shown here. <a href="/how-it-works/">How it works</a>.</p>', True)}</div></section>"""
    return L.page("Went quiet", body, "Went quiet")


# ------------------------------------------------------------------ feeds

def _months_back(date: str, n: int) -> str:
    y, m = int(date[:4]), int(date[5:7]) - n
    while m < 1:
        y, m = y - 1, m + 12
    return f"{y}-{m:02d}-01"


def stacked_quarters(d: SiteData, recs: list[tuple[str, str]]) -> str:
    """Quarter columns split into reworded, added and removed. recs: (date, change type)."""
    dom = charts.domain(d)
    cols = [{} for _ in range((dom[1] - dom[0]) * 4)]
    for dt, t in recs:
        if dt and dom[0] <= int(dt[:4]) < dom[1]:
            c = cols[charts._q(dt, dom)]
            c[t] = c.get(t, 0) + 1
    mx = max((sum(c.values()) for c in cols), default=0) or 1
    bars = "".join("<div>" + "".join(f'<i class="{cl}" style="height:{c.get(t, 0) / mx * 100:.1f}%"></i>'
                                     for t, cl in (("removed", "r"), ("added", "a"), ("modified", "m")) if c.get(t)) + "</div>"
                   for c in cols)
    years = "".join(f"<span>{y}</span>" for y in range(dom[0], dom[1]))
    return (f'<div class="qc" style="--y:{dom[1] - dom[0]}"><div class="stk" role="img" aria-label="Changes per quarter by kind">{bars}</div>'
            f'<div class="yrs" aria-hidden="true">{years}</div></div>'
            '<ul class="lg"><li><i class="sw r"></i>Removed</li><li><i class="sw a"></i>Added</li><li><i class="sw m"></i>Reworded</li></ul>')


def _glyph(c: dict) -> str:
    t = sum(c.values())
    seg = "".join(f'<i class="{cl}" style="flex:{c[k]}"></i>' for k, cl in (("modified", "m"), ("added", "a"), ("removed", "r")) if c.get(k))
    return f'<div class="glyph" style="width:{min(140, 20 + t * 9)}px">{seg}</div>'


def changes_page(L: Layout) -> str:
    d = L.d
    groups = []
    for cik, b in d.companies.items():
        for g in b["changes"]:
            groups.append({**g, "_cik": cik})
    date = lambda g: d.filing_by_acc.get(g["to_accession"], {}).get("filed_date", "")  # noqa: E731
    groups.sort(key=lambda g: (date(g), g["_cik"], g["kind"]), reverse=True)
    total = sum(len(g["items"]) for g in groups)
    items, shown = change_items(d, groups, cap=CHANGES_FEED_MAX)
    kinds = "".join(f'<option value="{k}">{esc(v)}</option>' for k, v in SECTION_LABELS.items())
    tot: dict[str, int] = {}
    recs = []
    for g in groups:
        for it in g["items"]:
            tot[it["change_type"]] = tot.get(it["change_type"], 0) + 1
            recs.append((date(g), it["change_type"]))
    charts_row = ""
    if groups:
        cut = _months_back(date(groups[0]), 6)
        by: dict[str, list[int]] = {}
        for g in groups:
            if date(g) >= cut:
                v = by.setdefault(g["_cik"], [0, 0])
                v[0] += len(g["items"])
                v[1] += sum(1 for it in g["items"] if it["change_type"] == "removed")
        top = sorted(by.items(), key=lambda kv: (-kv[1][0], kv[0]))[:7]
        m2 = top[0][1][0] or 1
        bars = '<div class="bars">' + "".join(
            f'<a class="br" href="/company/{esc(c)}/#changes"><span class="bl">{esc(short_name(d.name(c)))}</span><span class="bt">'
            f'<i style="width:{v[0] / m2 * 100:.0f}%"></i><b style="width:{v[1] / m2 * 100:.0f}%"></b></span>'
            f'<span class="bn">{num(v[0])}</span></a>' for c, v in top) + "</div>"
        charts_row = (f'<div class="trio wide-left">{chart_card("Changes per quarter, by kind", stacked_quarters(d, recs), "Annual reports arrive early in the year, so those columns are taller.")}'
                      f'{chart_card(f"Most changes since {fmt_month(cut)} · red removed", bars)}</div>')
    rows = []
    for g in groups[:COMPARISON_ROWS]:
        c: dict[str, int] = {}
        for it in g["items"]:
            c[it["change_type"]] = c.get(it["change_type"], 0) + 1
        topit = max(g["items"], key=lambda it: it.get("materiality") or 0) if g["items"] else {}
        f2 = d.filing_by_acc.get(g["to_accession"])
        rows.append(f'<div class="fr" data-rec="change"><small>{esc(fmt_date(date(g)))}</small><div><b>{company_link(d, g["_cik"], True)}</b>'
                    f'<small>{esc(label(SECTION_LABELS, g["kind"]))} · {filing_link(f2)}</small></div><p class="q">{esc(topit.get("snippet") or "")}</p>'
                    f'<div>{_glyph(c)}<small>{num(c.get("added", 0))} added · {num(c.get("modified", 0))} reworded · {num(c.get("removed", 0))} removed</small></div></div>')
    feed = (f'<div class="filters" data-filter-feed><label>Section <select data-key="kind"><option value="">All sections</option>{kinds}</select></label></div>'
            f'<div class="feed">{items}</div>'
            '<p class="sm">Older changes, and the full old and new text of each, are on each company page and in the <a href="/data/">company data files</a>.</p>')
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Legal text changes</div>
<h1>What companies changed in their legal text.</h1><p class="lead">Every annual and quarterly report is compared with the one before it, paragraph by paragraph. {num(total)} changes so far, not counting boilerplate such as date roll-forwards and note renumbering.</p></div></section>
<section class="sec tight"><div class="wrap">{kinds_row(tot, bars=False)}{charts_row}</div></section>
<section class="sec"><div class="wrap">{sechead("Latest comparisons.", "One row per section of a filing. The bar shows how much changed and how.")}
<div class="frs">{"".join(rows)}</div>{more(f"Show the {num(shown)} most recent changes with their text", feed)}</div></section>"""
    return L.page("Legal text changes", body, "Legal text changes")


def flags_page(L: Layout) -> str:
    d = L.d
    dom = charts.domain(d)
    fl = sorted(d.flags, key=lambda f: (f["date"], f["id"]), reverse=True)
    show = fl[:FLAGS_PAGE_MAX]
    types = sorted({f["flag_type"] for f in show}, key=lambda t: label(FLAG_LABELS, t))
    to = "".join(f'<option value="{esc(t)}">{esc(label(FLAG_LABELS, t))}</option>' for t in types)
    cur = [f for f in fl if f["date"] >= str(dom[0]) and f["flag_type"] != "flag_cluster"]
    older = sum(1 for f in fl if f["date"] < str(dom[0]))
    by: dict[str, int] = {}
    for f in cur:
        by[f["flag_type"]] = by.get(f["flag_type"], 0) + 1
    mx = max(by.values(), default=1)
    kinds = "".join(
        f'<div class="br"><span class="bl"><b>{esc(label(FLAG_LABELS, t))}</b><small>{esc(FLAG_PLAIN.get(t, ""))}</small></span>'
        f'<span class="bt">{"<b" if t in HEAVY_FLAGS else "<i"} style="width:{max(v / mx * 100, .6):.1f}%"></{"b" if t in HEAVY_FLAGS else "i"}></span>'
        f'<span class="bn">{num(v)}</span></div>' for t, v in sorted(by.items(), key=lambda kv: (-kv[1], kv[0])))
    heavy: dict[str, list[dict]] = {}
    for f in cur:
        if f["flag_type"] in HEAVY_FLAGS:
            heavy.setdefault(f["cik"], []).append(f)
    rows = [(f"<b>{esc(short_name(d.name(c)))}</b>", [(f["date"], f'{label(FLAG_LABELS, f["flag_type"])}, {fmt_date(f["date"])}') for f in fs],
             True, f"/company/{c}/#flags") for c, fs in sorted(heavy.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:12]]
    table = (f'<div class="filters" data-filter="flagtable"><label>Flag <select data-key="type"><option value="">All flags</option>{to}</select></label><span class="sm count" aria-live="polite"></span></div>'
             f'<div class="scroll"><table class="tbl stack" id="flagtable"><thead><tr><th>Date</th><th>Company</th><th>Flag</th><th>What the filing says</th><th>Filing</th></tr></thead><tbody>{"".join(flag_row(d, f) for f in show)}</tbody></table></div>'
             f'<p class="sm">This page counts flags since {dom[0]}, the period of the reports read. '
             f'{f"The data file also holds {num(older)} older records from 8-K history. " if older else ""}'
             f'All {num(len(fl))} records are in <a href="/data/">flags.ndjson.gz</a>; each company page lists its own.</p>')
    heavy_sec = (f'<div class="ccard">{dot_rows(rows, dom, "minmax(0,240px)")}</div>' if rows
                 else '<p class="note">None of these in the filings read so far.</p>')
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Governance flags</div>
<h1>Events worth a second look.</h1><p class="lead">Filings that report a change in leadership, auditors or financial reporting. A flag says that a filing of that kind exists and what it states. It is not an accusation.</p></div></section>
<section class="sec tight"><div class="wrap">{chart_card(f"{num(len(cur))} flags since {dom[0]}, by kind · red are the rarer ones", f'<div class="bars kindbars">{kinds}</div>', cls="wide")}</div></section>
<section class="sec"><div class="wrap">{sechead("Where the rarer flags fall.", "Late filing notices, auditor changes, warnings about earlier financial statements, write-downs, listing notices and cyber incidents. One dot per filing.")}
{heavy_sec}{more(f"Show the {num(len(show))} most recent of {num(len(cur))} flags as a list, with a filter", table)}</div></section>"""
    return L.page("Governance flags", body, "Governance flags")


def plans_page(L: Layout) -> str:
    d = L.d
    dom = charts.domain(d)
    pl = sorted(d.plans, key=lambda p: (p["date"], p["id"]), reverse=True)
    show = pl[:PLANS_PAGE_MAX]
    to = "".join(f'<option value="{k}">{esc(v)}</option>' for k, v in PLAN_LABELS.items())
    n = {ev: sum(1 for p in pl if p["event"] == ev) for ev in ("adopted", "terminated", "trade_under_plan")}
    tally = f"""<div class="kinds"><div class="kind"><b>{num(n["adopted"])}</b><span>plans adopted</span><p>An officer or director set up a schedule for future trades.</p></div>
<div class="kind"><b>{num(n["terminated"])}</b><span>plans terminated</span><p>A plan was cancelled before it ran out.</p></div>
<div class="kind"><b>{num(n["trade_under_plan"])}</b><span>trades reported</span><p>Form 4 trades marked as made under a plan.</p></div></div>"""
    byco: dict[str, list[dict]] = {}
    for p in pl:
        if p["date"] >= str(dom[0]):
            byco.setdefault(p["cik"], []).append(p)
    rows = [(f"<b>{esc(short_name(d.name(c)))}</b>", [(p["date"], f'{label(PLAN_LABELS, p["event"])}, {fmt_date(p["date"])}') for p in ps],
             False, f"/company/{c}/#plans") for c, ps in sorted(byco.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:12]]
    table = (f'<div class="filters" data-filter="plantable"><label>Event <select data-key="type"><option value="">All events</option>{to}</select></label><span class="sm count" aria-live="polite"></span></div>'
             f'<div class="scroll"><table class="tbl stack" id="plantable"><thead><tr><th>Date</th><th>Company</th><th>Person</th><th>Event</th><th>Detail</th><th>Filing</th></tr></thead><tbody>{"".join(plan_row(d, p) for p in show)}</tbody></table></div>'
             f'<p class="sm">“First trade under 90 days after adoption” marks an officer’s or director’s first trade after adopting a plan when fewer than 90 days passed. The cooling-off rule has other branches, so this is a prompt to read the filings, not a finding. All {num(len(pl))} records are in <a href="/data/">plans.ndjson.gz</a>.</p>')
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Trading plans</div>
<h1>Insider trading plans.</h1><p class="lead">Rule 10b5-1 plans let officers and directors buy or sell company shares on a preset schedule. Companies report when a plan is adopted or terminated, and insiders mark trades made under one.</p></div></section>
<section class="sec tight"><div class="wrap">{tally}{chart_card("Plan records by quarter", charts.quarters_count(d, [p["date"] for p in pl], "plan records"), cls="wide")}</div></section>
<section class="sec"><div class="wrap">{sechead("Where the records fall.", "The companies with the most plan records. One dot per record.")}
{f'<div class="ccard">{dot_rows(rows, dom, "minmax(0,240px)")}</div>' if rows else '<p class="note">No plan records yet.</p>'}
{more(f"Show the {num(len(show))} most recent of {num(len(pl))} records as a list, with a filter", table)}</div></section>"""
    return L.page("Trading plans", body, "Trading plans")


# ------------------------------------------------------------------ about pages

_HOW_REVIEW = """<p>The pipeline runs on fixed rules; no AI system runs when a page is built or viewed. Thread titles, merges of threads that describe the same matter, and notes on why a matter is absent are reviewed in batches by a language model reading prepared review files, and the resulting labels are kept as files in the project’s repository. A record marked “built by rules” has not been through that review.</p>"""

_HOW_LIMITS = """<ul>
<li>Thread linking is heuristic. A matter that is heavily reworded can start a new thread, and the old one then shows as not in the latest filing. Two threads can describe one matter, and a thread can occasionally carry text from a neighbouring matter.</li>
<li>Some companies put their legal note in Exhibit 13 to the annual report. Those exhibits are not read yet, so such matters cannot be checked for the went-quiet list.</li>
<li>Titles are short summaries and can be mechanical. The filing text, linked from every entry, is the record.</li>
<li>A matter can leave a company’s filings because the business left the company, for example after a spin-off.</li>
<li>Private litigation is visible as tagged text changes but does not form threads; only government inquiries do.</li>
<li>Amended reports (10-K/A, 10-Q/A) are flagged but not compared as their own versions. 8-K text is not compared.</li>
<li>Governance flags and trading plan records are built by rules and pattern matching. Names and roles can be missed or misread in unusual wording.</li></ul>"""

_HOW_CORR = """<p>Every entry on this site comes from a company’s own SEC filing and links to it. If an entry misstates what a filing says, links two different matters, splits one matter in two, or has a misleading title, it is corrected at the source: the rule or the review label that produced it is fixed, and the next build republishes every affected page and data file.</p>
<p>Corrections are never made by editing a page by hand, so a fix also reaches the data downloads. A correction to an inquiry thread may change which filing it was last mentioned in, or remove it from the went-quiet list.</p>
<p>To report an error, email <a href="mailto:contactunvault@gmail.com">contactunvault@gmail.com</a> with a link to the entry and what is wrong.</p>"""

_HOW_ADVICE = """<p>Subsequence reports what companies wrote in their own filings. It is not legal or investment advice, and nothing here is a finding about any company or person. Read the linked filing before relying on an entry. See <a href="/legal/">Legal</a> for the full terms.</p>"""


def _flow(steps: list[tuple[str, str, str]]) -> str:
    """Numbered boxes joined by arrows: (big text, title, one line)."""
    out = []
    for k, (big, title, text) in enumerate(steps, 1):
        out.append(f'<li><span class="fn">{k}</span><b class="fb">{big}</b><h3>{title}</h3><p>{text}</p></li>')
    return f'<ol class="flow">{"".join(out)}</ol>'


def how_page(L: Layout) -> str:
    d = L.d
    t = d.totals()
    lo, hi = d.filing_dates
    pipeline = _flow([
        (num(t["companies"]), "Companies", "The largest US public companies, taken from SEC EDGAR."),
        (num(t["filings"]), "Reports read", f"Annual and quarterly reports (10-K, 10-Q), {esc(fmt_month(lo, True))} to {esc(fmt_month(hi, True))}."),
        ("3", "Sections kept", "Legal proceedings, the contingencies note, and risk factors."),
        (num(t["changes"]), "Changes found", "Each section is lined up with the same section of the previous filing."),
        (num(t["inquiries"]), "Inquiries followed", "Each government inquiry is tracked from its first mention to its last."),
    ])
    diff = """<div class="mdiff" aria-hidden="true"><div><div class="cap">Previous filing</div><i></i><i></i><i class="rm"></i><i></i></div>
<div class="marr">&rarr;</div><div><div class="cap">This filing</div><i></i><i class="mod"></i><i></i><i class="add"></i></div>
<ul><li><i class="mod"></i><b>Reworded</b> same subject, new words or amounts</li><li><i class="rm"></i><b>Removed</b> in the last filing, gone from this one</li><li><i class="add"></i><b>Added</b> new in this filing</li></ul></div>"""
    life = """<div class="mlife" aria-hidden="true"><div class="ln"><i class="a"></i><i class="b"></i><i class="c"></i><span class="solid"></span><span class="dash"></span></div>
<div class="lk"><div><b>First mention</b>The filing where the company first describes it.</div><div><b>Wording changes</b>Every later filing that words it differently.</div><div><b>Last mention</b>The last filing that still describes it.</div><div><b>After</b>Later filings that leave it out.</div></div></div>"""
    kinds = "".join(f'<div class="mk"><i class="sw {k}"></i><b>{esc(KIND_PLAIN[k][0])}</b><p>{esc(KIND_PLAIN[k][1])}</p></div>' for k in ("m", "o", "n", "q"))
    gate = """<ol class="gate"><li><b>Left out of a later filing</b><span>A filing of a form that used to carry the matter no longer has it.</span></li>
<li><b>Left out of an annual report too</b><span>Many companies restate matters only once a year, so a quarterly report alone is not evidence.</span></li>
<li><b>Not still there in other words</b><span>Not reworded, not folded into another paragraph, and no outcome stated.</span></li>
<li><b>Full read of the annual report</b><span>A reviewer reads the complete legal sections and records that it is absent.</span></li>
<li class="end"><b>Listed as went quiet</b><span>A matter that fails any step is not listed.</span></li></ol>"""
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Method</div>
<h1>How it works.</h1><p class="lead">Subsequence reads company filings, compares each one with the one before, and follows every government inquiry a company discloses.</p></div></section>
<section class="sec tight"><div class="wrap">{sechead("From filings to findings.", "Five steps, all from public SEC documents.")}{pipeline}
{more("More on what is read", f'<div class="prose"><p>From each report the site keeps three sections: legal proceedings, the contingencies note in the financial statements, and risk factors. Governance events come from 8-K reports, late filing notices (NT 10-K and NT 10-Q), amended reports and annual report cover pages. Trading plan records come from the Item 408 disclosure in annual and quarterly reports and from Form 4 insider reports.</p></div>')}</div></section>
<section class="sec"><div class="wrap">{sechead("How two filings are compared.", "Paragraph by paragraph. Updates that only roll dates forward or renumber notes are counted but left out of the lists.")}
<div class="ccard">{diff}</div>
{more("More on comparing", '<div class="prose"><p>Legal proceedings and contingencies are compared filing to filing. Risk factors are compared from one annual report to the next.</p></div>')}</div></section>
<section class="sec"><div class="wrap">{sechead("How an inquiry is followed.", "A paragraph about a specific subpoena, investigation or civil demand starts a thread. Later paragraphs about the same matter join it.")}
<div class="ccard">{life}</div>
<div class="mks">{kinds}</div>
{more("More on matching and labels", '<div class="prose"><p>Paragraphs are matched to a thread by names, places, amounts, docket numbers and the date of the first event. Labels are literal. The site says “last mentioned in” and “no longer mentioned”; it does not describe the state of the matter itself.</p></div>')}</div></section>
<section class="sec"><div class="wrap">{sechead("When an inquiry counts as “went quiet”.", "Four checks, in order. Only inquiries that pass all four appear on the Went quiet page.")}
{gate}</div></section>
<section class="sec"><div class="wrap">{sechead("The fine print.", "Open any of these for detail.")}
{more("Who reviews the data", f'<div class="prose">{_HOW_REVIEW}</div>')}
{more("Limits and known gaps", f'<div class="prose">{_HOW_LIMITS}</div>')}
<div id="corrections">{more("Corrections", f'<div class="prose">{_HOW_CORR}</div>', open_=True)}</div>
{more("Not advice", f'<div class="prose">{_HOW_ADVICE}</div>')}
</div></section>"""
    return L.page("How it works", body, "How it works")


def data_page(L: Layout) -> str:
    d = L.d
    rows = "".join(
        f'<tr><td data-label="File"><a href="/exports/v1/{esc(f["name"])}">{esc(f["name"])}</a></td>'
        f'<td data-label="Records" class="n">{num(f["count"])}</td><td data-label="Size" class="n">{num(f["bytes"])} bytes</td>'
        f'<td data-label="SHA-256" class="mono hash">{esc(f["sha256"])}</td></tr>' for f in d.manifest.get("files", []))
    gen = d.manifest.get("generated_at", "")
    body = f"""<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Data downloads</div>
<h1>Data downloads.</h1><p class="lead">Everything on this site is built from these files. They are rebuilt in full with every build and can be downloaded without an account.</p></div></section>
<section class="sec tight"><div class="wrap prose wide">
<h2 class="h3">Exports</h2>
<p>Gzipped newline-delimited JSON, one record per line, described by <a href="/exports/v1/manifest.json">manifest.json</a> (schema {esc(d.manifest.get("schema_version", ""))}, generated {esc(gen)}).</p>
<div class="scroll"><table class="tbl stack"><thead><tr><th>File</th><th class="n">Records</th><th class="n">Size</th><th>SHA-256</th></tr></thead><tbody>{rows}</tbody></table></div>
<h2 class="h3">Company files</h2>
<p><a href="/api/v1/index.json">api/v1/index.json</a> lists every company with its counts. Each company has a first-load file at <span class="mono">api/v1/company/&lt;cik&gt;.json</span> (filings, inquiries and an index of changes) and the full old and new text of its changes under <span class="mono">api/v1/company/&lt;cik&gt;/changes-&lt;section&gt;.json</span>. <a href="/api/v1/went-quiet.json">api/v1/went-quiet.json</a> holds the checked went-quiet list under <span class="mono">inquiries</span>; entries under <span class="mono">unverified_candidates</span> have not had the final check and are not shown on this site as went quiet.</p>
<h2 class="h3">Terms</h2>
<p>The source documents are public SEC filings. Every record carries the accession number and the sec.gov address of the filing it came from. Check the filing before relying on a record.</p>
</div></section>"""
    return L.page("Data downloads", body)


def legal_page(L: Layout) -> str:
    body = """<section class="pagehead"><div class="wrap"><div class="crumb"><a href="/">Home</a> / Legal</div>
<h1>Legal.</h1><p class="lead">What this site is, what it is not, and the terms for using it.</p></div></section>
<section class="sec tight"><div class="wrap prose">
<h2 class="h3">What Subsequence is</h2>
<p>Subsequence is an independent index of public filings that companies make with the U.S. Securities and Exchange Commission. It is not affiliated with, endorsed by or operated by the SEC, any other government agency, or any company that appears on it.</p>
<h2 class="h3">Not advice</h2>
<p>Nothing on this site is legal, investment, accounting or other professional advice. Do not buy or sell a security, or make a legal decision, on the basis of this site. Read the filing itself and consult a qualified professional.</p>
<h2 class="h3">No findings about anyone</h2>
<p>Every entry reports what a company wrote in its own filing and links to that filing on sec.gov. A disclosed inquiry, subpoena or investigation is not a finding of wrongdoing. “No longer mentioned” and “went quiet” describe only the text of the filings: the matter stopped appearing. They say nothing about the status or outcome of the matter itself. Governance events and trading plan records are listed because they were reported, not because anything improper is alleged.</p>
<h2 class="h3">Accuracy</h2>
<p>The site is built by software from public documents and reviewed in batches, as described under <a href="/how-it-works/">Method</a>. It can contain errors, omissions and out-of-date entries, and it is provided as is, without warranties of any kind. The filing on sec.gov is the record; where this site and the filing differ, the filing governs. To the extent the law allows, the operators of this site are not liable for losses that arise from relying on it.</p>
<h2 class="h3">Corrections</h2>
<p>Errors are fixed in the data and the site is rebuilt. Report an error to <a href="mailto:contactunvault@gmail.com">contactunvault@gmail.com</a>. See <a href="/how-it-works/#corrections">Corrections</a> for how that works.</p>
<h2 class="h3">Using the data</h2>
<p>SEC filings are public documents. You may use, quote and republish the data files offered under <a href="/data/">Data downloads</a>; please cite the underlying filing and check it before relying on a record. Company names and trademarks belong to their owners and are used only to identify the filer.</p>
<h2 class="h3">Privacy</h2>
<p>The site has no accounts, sets no cookies and runs no advertising or analytics scripts. Searches run in your browser. The hosting provider keeps standard server logs. People named on this site appear only because a public SEC filing names them.</p>
</div></section>"""
    return L.page("Legal", body)


def not_found_page(L: Layout) -> str:
    body = f"""<section class="pagehead"><div class="wrap"><h1>Page not found.</h1>
<p class="lead">There is no page at this address. It may have moved in a rebuild.</p>
<div class="narrow">{search_form("nf")}</div><div class="btns">{btn("/", "Home page")}{btn("/companies/", "All companies", "ghost")}</div></div></section>"""
    return L.page("Page not found", body)


def search_index(d: SiteData) -> str:
    rows = [{"c": c["cik"], "n": display_name(c["name"]), "s": short_name(c["name"]), "t": c.get("ticker") or "",
             "i": c["inquiries"]} for c in sorted(d.index, key=lambda c: display_name(c["name"]).lower())]
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":")) + "\n"
