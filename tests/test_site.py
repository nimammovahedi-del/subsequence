"""Static site: built from a small synthetic export so every rule can be
checked against known data."""

import gzip
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from subsequence.site import build_site
from subsequence.site.text import display_name, short_name, status_label, worddiff, trim_diff, clean

ROOT = Path(__file__).resolve().parent.parent
SEC = "https://www.sec.gov/Archives/edgar/data/"
EMAIL_ANY = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# the public corrections address is the only email allowed on the site
CORRECTIONS = "contactunvault" + "@" + "gmail.com"


class _Email:
    def search(self, t):
        return EMAIL_ANY.search(t.replace(CORRECTIONS, ""))


EMAIL = _Email()
FORBIDDEN = re.compile(r"\b(closed|dropped|resolved|ended)\b", re.I)


# ------------------------------------------------------------------ synthetic export

def _filing(cik, n, form, date):
    acc = f"{cik}-{date[2:4]}-{n:06d}"
    return {"accession": acc, "form": form, "filed_date": date, "report_date": date,
            "url": f"{SEC}{int(cik)}/{acc.replace('-', '')}/doc.htm",
            "sections": {"legal_proceedings": {"char_len": 100, "method": "item_heading", "xref": None},
                         "contingencies": {"char_len": 900, "method": "ixbrl", "xref": None}}}


def _ref(f):
    return {k: f[k] for k in ("accession", "form", "filed_date", "url")}


def _inq(cik, name, iid, title, filings, a, b, status, verified=False, rule2=False, note=None):
    evs = [{"date": filings[a]["filed_date"], "accession": filings[a]["accession"], "url": filings[a]["url"],
            "change_type": "first_mention", "excerpt": f"In 2020 the company received a subpoena about {title}."}]
    if b > a:
        evs.append({"date": filings[b]["filed_date"], "accession": filings[b]["accession"], "url": filings[b]["url"],
                    "change_type": "last_mention", "excerpt": "The matter was closed, the company said."})
    if b + 1 < len(filings):
        evs.append({"date": filings[b + 1]["filed_date"], "accession": filings[b + 1]["accession"],
                    "url": filings[b + 1]["url"], "change_type": "not_mentioned", "excerpt": ""})
    return {"record_type": "inquiry", "id": iid, "cik": cik, "company_name": name, "title": title,
            "matter_type": "subpoena", "agency_or_court": "SEC", "status": status, "absence_note": note,
            "absence_evidence": None, "absent_from_later_annual": rule2, "absence_verified": verified,
            "merged_from": [], "first_mentioned": _ref(filings[a]), "last_mentioned": _ref(filings[b]),
            "events": evs, "confidence": 0.9, "review": "model", "page_url": f"/company/{cik}/#{iid}",
            "updated_at": filings[-1]["filed_date"]}


def make_export(root: Path, extra_company: bool = False) -> dict:
    api, ex = root / "api" / "v1", root / "exports" / "v1"
    (api / "company").mkdir(parents=True)
    ex.mkdir(parents=True)
    dates = [("10-K", "2021-02-10"), ("10-Q", "2021-05-01"), ("10-Q", "2021-08-01"), ("10-Q", "2021-11-01"),
             ("10-K", "2022-02-10"), ("10-Q", "2022-05-03")]
    companies = [("0000078003", "PFIZER INC", "PFE"), ("0000000042", "ACME <b>WIDGETS</b> CO/DE/", "ACM")]
    if extra_company:
        companies.append(("0000000077", "WELLS FARGO & COMPANY/MN", "WFC"))
    index, verified, cands, flags, plans = [], [], [], [], []
    for k, (cik, name, tic) in enumerate(companies):
        fl = [_filing(cik, i + 1, f, d) for i, (f, d) in enumerate(dates)]
        inqs = []
        if k == 0:
            inqs = [
                _inq(cik, name, "inq_aaaaaaaaaaaaaaaa", "DOJ: <script>alert(1)</script> pricing CID", fl, 0, 2,
                     "not_in_latest", verified=True, rule2=True, note="absent"),
                _inq(cik, name, "inq_bbbbbbbbbbbbbbbb", "SEC: candidate not yet checked", fl, 0, 3,
                     "not_in_latest", verified=False, rule2=True),
                _inq(cik, name, "inq_cccccccccccccccc", "FTC: still in the latest filing", fl, 1, 5,
                     "mentioned_in_latest"),
                _inq(cik, name, "inq_dddddddddddddddd", "State AG: settled matter", fl, 0, 4, "outcome_stated"),
            ]
            verified.append(inqs[0])
            cands.append(inqs[1])
        old = "The Company received a subpoena from the SEC in March 2020 and is cooperating with it."
        new = "The Company received a subpoena from the SEC in March 2020 and produced documents; contact " + "ir" + "@" + "example.com."
        changes = [{"id": f"chg_{k}1", "kind": "contingencies", "change_type": "modified",
                    "from_accession": fl[4]["accession"], "to_accession": fl[5]["accession"], "old_text": old,
                    "new_text": new, "similarity": 0.8, "tags": ["government_inquiry"], "entities": {},
                    "materiality": 0.7, "review": "rules"},
                   {"id": f"chg_{k}2", "kind": "contingencies", "change_type": "modified",
                    "from_accession": fl[4]["accession"], "to_accession": fl[5]["accession"], "old_text": "Note 12",
                    "new_text": "Note 13", "similarity": 0.9, "tags": ["boilerplate"], "entities": {},
                    "materiality": 0.0, "review": "rules"}]
        cfile = f"company/{cik}/changes-contingencies.json"
        (api / "company" / cik).mkdir()
        (api / cfile).write_text(json.dumps({"schema_version": "1.0.0", "cik": cik, "kind": "contingencies",
                                             "boilerplate_included": True, "changes": changes}))
        bundle = {"schema_version": "1.0.0", "company": {"cik": cik, "name": name, "ticker": tic,
                                                         "page_url": f"/company/{cik}/"},
                  "filings": fl, "inquiries": inqs,
                  "change_counts": {"contingencies": {"total": 2, "boilerplate": 1, "indexed": 1}},
                  "change_files": [{"path": cfile, "kind": "contingencies", "count": 2,
                                    "from_date": fl[5]["filed_date"], "to_date": fl[5]["filed_date"]}],
                  "changes": [{"kind": "contingencies", "from_accession": fl[4]["accession"],
                               "to_accession": fl[5]["accession"], "file": 0,
                               "items": [{"id": f"chg_{k}1", "change_type": "modified", "tags": ["government_inquiry"],
                                          "materiality": 0.7, "snippet": "…and produced documents"}]}],
                  "snippets_omitted": 0}
        (api / "company" / f"{cik}.json").write_text(json.dumps(bundle))
        index.append({"cik": cik, "name": name, "ticker": tic, "filings": len(fl), "changes": 2,
                      "inquiries": len(inqs), "latest_filing": fl[-1]["filed_date"], "bundle": f"company/{cik}.json"})
        flags.append({"record_type": "flag", "id": f"flg_{k}", "cik": cik, "company_name": name,
                      "flag_type": "officer_director_change", "date": "2022-03-01", "accession": "0000000000-22-000001",
                      "form": "8-K", "url": f"{SEC}{int(cik)}/000000000022000001/x.htm",
                      "detail": {"weight": "higher"}, "excerpt": "The CFO resigned; the fiscal year ended.",
                      "review": "rules"})
        plans.append({"record_type": "plan", "id": f"pln_{k}", "cik": cik, "company_name": name,
                      "person": "Jane Q Doe", "role": "CFO", "event": "adopted", "date": "2022-01-05",
                      "accession": fl[5]["accession"], "form": "10-Q", "url": fl[5]["url"],
                      "detail": {"adoption_date": "2022-01-05", "aggregate_shares": 1000.0}, "excerpt": "",
                      "review": "rules"})
    (api / "index.json").write_text(json.dumps({"schema_version": "1.0.0", "companies": index}))
    (api / "went-quiet.json").write_text(json.dumps({"schema_version": "1.0.0", "inquiries": verified,
                                                     "unverified_candidates": cands}))
    files = []
    for nm, rt, recs in (("inquiries.ndjson.gz", "inquiry", verified + cands), ("flags.ndjson.gz", "flag", flags),
                         ("plans.ndjson.gz", "plan", plans), ("exhibit21.ndjson.gz", "exhibit21", [])):
        data = gzip.compress("".join(json.dumps(r) + "\n" for r in recs).encode(), mtime=0)
        (ex / nm).write_bytes(data)
        files.append({"name": nm, "record_type": rt, "count": len(recs), "sha256": "0" * 64, "bytes": len(data)})
    (ex / "manifest.json").write_text(json.dumps({"schema_version": "1.0.0", "generated_at": "2026-11-28T00:00:00Z",
                                                  "files": files}))
    return {"companies": len(companies), "filings": len(companies) * len(dates)}


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    make_export(root)
    res = build_site(root)
    return root, res


def page(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def html_pages(root: Path):
    return [p for p in root.rglob("*.html")]


class Text(HTMLParser):
    """Visible text outside quotations (blockquote, q, class "q") and outside
    script/style."""

    def __init__(self):
        super().__init__()
        self.stack, self.out, self.quoted = [], [], []

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "meta", "link", "input", "img", "hr", "source"):
            return
        cls = (dict(attrs).get("class") or "").split()
        self.stack.append(tag in ("blockquote", "q", "script", "style") or "q" in cls)

    def handle_endtag(self, tag):
        if tag in ("br", "meta", "link", "input", "img", "hr", "source"):
            return
        if self.stack:
            self.stack.pop()

    def handle_data(self, data):
        (self.quoted if any(self.stack) else self.out).append(data)


class Records(HTMLParser):
    """Each element with data-rec, and whether it contains a sec.gov link."""

    def __init__(self):
        super().__init__()
        self.stack, self.done = [], []

    VOID = {"br", "meta", "link", "input", "img", "hr", "source"}

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        a = dict(attrs)
        if tag == "a" and (a.get("href") or "").startswith("https://www.sec.gov/"):
            for s in self.stack:
                if s[1] is not None:
                    s[2] = True
        self.stack.append([tag, a.get("data-rec"), False])

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        while self.stack:
            t, rec, ok = self.stack.pop()
            if rec is not None:
                self.done.append((rec, ok))
            if t == tag:
                break


# ------------------------------------------------------------------ names and text

@pytest.mark.parametrize("raw,shown", [
    ("PFIZER INC", "Pfizer Inc"),
    ("JOHNSON & JOHNSON", "Johnson & Johnson"),
    ("3M CO", "3M Co"),
    ("CVS HEALTH Corp", "CVS Health Corp"),
    ("WELLS FARGO & COMPANY/MN", "Wells Fargo & Company"),
    ("JPMORGAN CHASE & CO", "JPMorgan Chase & Co"),
    ("UNITEDHEALTH GROUP INC", "UnitedHealth Group Inc"),
    ("Archer-Daniels-Midland Co", "Archer-Daniels-Midland Co"),
    ("ARCHER-DANIELS-MIDLAND CO", "Archer-Daniels-Midland Co"),
    ("Tesla, Inc.", "Tesla, Inc."),
    ("Meta Platforms, Inc.", "Meta Platforms, Inc."),
    ("ACME CORP /DE/", "Acme Corp"),
    ("", ""),
])
def test_display_name(raw, shown):
    assert display_name(raw) == shown


def test_display_name_leaves_input_alone():
    s = "PFIZER INC"
    display_name(s)
    assert s == "PFIZER INC"


@pytest.mark.parametrize("raw,shown", [
    ("PFIZER INC", "Pfizer"), ("WELLS FARGO & COMPANY/MN", "Wells Fargo"), ("GOLDMAN SACHS GROUP INC", "Goldman Sachs"),
    ("Tesla, Inc.", "Tesla"), ("3M CO", "3M"), ("JOHNSON & JOHNSON", "Johnson & Johnson"),
])
def test_short_name(raw, shown):
    assert short_name(raw) == shown


def test_status_labels():
    assert status_label("mentioned_in_latest") == "Mentioned in latest filing"
    assert status_label("not_in_latest") == "Not in latest filing"
    assert status_label("outcome_stated") == "Outcome stated"
    assert status_label("not_in_latest", verified_quiet=True) == "Went quiet · checked"


def test_worddiff_escapes_and_marks():
    h = worddiff("a <b> c", "a <i> c d")
    assert "<del>&lt;b&gt;</del>" in h and "<ins>&lt;i&gt;</ins>" in h and "<ins>d</ins>" in h
    assert "<b>" not in h
    long = " ".join(f"w{i}" for i in range(300))
    t = trim_diff(long, long.replace("w150", "x150"))
    assert "<del>w150</del>" in t and "<ins>x150</ins>" in t and "…" in t and len(t) < len(long)


def test_clean_removes_email_addresses():
    assert "@" not in clean("write to ir" + "@" + "example.com today")


# ------------------------------------------------------------------ pages

def test_pages_exist(site):
    root, res = site
    for rel in ["index.html", "404.html", "companies/index.html", "company/0000078003/index.html",
                "company/0000000042/index.html", "inquiries/index.html", "inquiry/inq_aaaaaaaaaaaaaaaa/index.html",
                "went-quiet/index.html", "changes/index.html", "flags/index.html", "plans/index.html",
                "how-it-works/index.html", "data/index.html", "legal/index.html", "favicon.svg",
                "search-index.json", "assets/site.css", "assets/site.js", "assets/fonts/Inter-Regular.woff2",
                "assets/fonts/OFL.txt"]:
        assert (root / rel).is_file(), rel
    assert res["pages"] == 11 + 2 + 4  # fixed pages, 2 companies, 4 inquiries
    assert not res["problems"]
    assert res["deployment"]["total"] == sum(1 for p in root.rglob("*") if p.is_file())


def test_numbers_come_from_the_data(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_export(a)
    make_export(b, extra_company=True)
    build_site(a)
    build_site(b)
    la, lb = page(a, "index.html"), page(b, "index.html")
    assert all("Preview build" not in p.read_text() and "PREVIEW" not in p.read_text() for p in html_pages(a))
    nums = lambda h: re.findall(r'<div class="num">([^<]+)</div>', h)  # noqa: E731
    assert nums(la) == ["12", "2", "4", "1"]   # filings, listed changes (no boilerplate), inquiries, went quiet
    assert nums(lb) == ["18", "3", "4", "1"]
    co = page(a, "company/0000078003/index.html")
    assert "has told investors about <b>4 government inquiries</b>" in co
    assert '<b class="r">1 is no longer mentioned</b>' in co


def test_data_is_escaped(site):
    root, _ = site
    for p in html_pages(root):
        h = p.read_text()
        assert "<script>alert" not in h, p
        assert "<b>WIDGETS" not in h, p
    assert "DOJ: &lt;script&gt;alert(1)&lt;/script&gt; pricing CID" in page(root, "went-quiet/index.html")
    assert "Acme &lt;b&gt;WIDGETS&lt;/b&gt; CO" in page(root, "companies/index.html")


def test_no_email_addresses_on_site(site):
    root, _ = site
    for p in list(root.rglob("*.html")) + list(root.rglob("*.css")) + list(root.rglob("*.js")) + \
            [root / "search-index.json", root / "favicon.svg", root / "assets" / "fonts" / "OFL.txt"]:
        assert not EMAIL.search(p.read_text(encoding="utf-8")), p


def test_wording(site):
    root, _ = site
    for p in html_pages(root):
        t = Text()
        t.feed(p.read_text())
        text = " ".join(t.out)
        assert not FORBIDDEN.search(text), (p, FORBIDDEN.search(text).group(0))
    # the excerpt that says "closed" is shown, as a quotation
    assert "The matter was closed" in page(root, "inquiry/inq_aaaaaaaaaaaaaaaa/index.html")
    assert "last mentioned in" in page(root, "how-it-works/index.html").lower()
    assert "no longer mentioned" in page(root, "how-it-works/index.html").lower()


def test_went_quiet_is_verified_only(site):
    root, _ = site
    wq = page(root, "went-quiet/index.html")
    assert "inq_aaaaaaaaaaaaaaaa" in wq
    assert "inq_bbbbbbbbbbbbbbbb" not in wq and "candidate not yet checked" not in wq
    for p in html_pages(root):
        h = p.read_text()
        # the checked label is used only next to the verified inquiry
        for m in re.finditer(r"Went quiet · checked</span>", h):
            row = h[max(0, h.rfind("<tr", 0, m.start())):m.start()]
            if "<tr" in row and "data-rec" in row:
                assert "inq_aaaaaaaaaaaaaaaa" in row, p
    cand = page(root, "inquiry/inq_bbbbbbbbbbbbbbbb/index.html")
    assert "Went quiet · checked" not in cand and "Not in latest filing" in cand
    assert "Mentioned in latest filing" in page(root, "inquiry/inq_cccccccccccccccc/index.html")
    assert "Outcome stated" in page(root, "inquiry/inq_dddddddddddddddd/index.html")


def test_every_record_links_to_sec(site):
    root, _ = site
    seen = {}
    for p in html_pages(root):
        r = Records()
        r.feed(p.read_text())
        for rec, ok in r.done:
            assert ok, (p, rec)
            seen[rec] = seen.get(rec, 0) + 1
    assert set(seen) == {"inquiry", "event", "change", "flag", "plan"}


def test_no_third_party_requests(site):
    root, _ = site
    for p in html_pages(root):
        h = p.read_text()
        for tag, url in re.findall(r"<(script|link|img|iframe|source)\b[^>]*?(?:src|href)=\"([^\"]+)\"", h):
            assert url.startswith("/"), (p, tag, url)
        for url in re.findall(r'href="([^"#][^"]*)"', h):
            assert url.startswith("/") or url.startswith("https://www.sec.gov/") or url == "mailto:" + CORRECTIONS, (p, url)
    css = page(root, "assets/site.css")
    assert "http" not in css.replace("https://www.sec.gov", "")
    js = page(root, "assets/site.js")
    assert not re.search(r"https?://(?!www\.sec\.gov)", js)


def test_search_index(site):
    root, _ = site
    idx = json.loads(page(root, "search-index.json"))
    assert {r["c"] for r in idx} == {"0000078003", "0000000042"}
    pf = next(r for r in idx if r["c"] == "0000078003")
    assert pf["n"] == "Pfizer Inc" and pf["t"] == "PFE"


def test_company_page_content(site):
    root, _ = site
    h = page(root, "company/0000078003/index.html")
    assert "<h1>Pfizer Inc</h1>" in h
    for sec in ("inquiries", "changes", "flags", "plans", "filings"):
        assert f'<section class="sec" id="{sec}">' in h
    for sec in ("inquiries", "changes", "flags", "plans"):
        assert f'<a class="ask" href="#{sec}">' in h   # question cards at the top lead to each section
    assert "<del>is cooperating with it.</del>" in h and "<ins>produced documents; contact [address removed].</ins>" in h
    assert 'data-load-changes="0000078003"' in h
    assert 'id="inq_aaaaaaaaaaaaaaaa"' in h  # anchor used by page_url in the export


def test_rebuild_removes_stale_pages(tmp_path):
    make_export(tmp_path)
    build_site(tmp_path)
    (tmp_path / "inquiry" / "inq_gone" ).mkdir()
    (tmp_path / "inquiry" / "inq_gone" / "index.html").write_text("old")
    build_site(tmp_path)
    assert not (tmp_path / "inquiry" / "inq_gone").exists()
    assert (tmp_path / "api" / "v1" / "index.json").exists()


def test_cli_site_from_export(tmp_path, capsys):
    from subsequence.cli import main
    src, out = tmp_path / "src", tmp_path / "out"
    make_export(src)
    assert main(["site", "--from", str(src), "--out", str(out)]) == 0
    assert (out / "index.html").exists() and (out / "api" / "v1" / "index.json").exists()
    assert "deployment:" in capsys.readouterr().out


# ------------------------------------------------------------------ deployment files

def test_wrangler_is_assets_only():
    raw = (ROOT / "wrangler.jsonc").read_text()
    cfg = json.loads("\n".join(line for line in raw.splitlines() if not line.lstrip().startswith("//")))
    assert cfg["assets"]["directory"] == "./dist"
    assert "main" not in cfg and "run_worker_first" not in json.dumps(cfg)
    assert not any(k in cfg for k in ("d1_databases", "kv_namespaces", "r2_buckets", "triggers"))


def test_deploy_workflow_is_manual_only():
    wf = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()
    on = wf.split("\non:", 1)[1].split("\npermissions:", 1)[0]
    assert "workflow_dispatch" in on
    for t in ("push", "schedule", "pull_request", "workflow_run"):
        assert f"  {t}:" not in on
    assert "UNTESTED" in wf
    assert "secrets.CLOUDFLARE_API_TOKEN" in wf and "vars.CLOUDFLARE_ACCOUNT_ID" in wf


def test_no_model_names_or_emails_in_new_files():
    # written reversed so that this file names no model either
    words = ["edualc", "tennos", "supo", "ukiah", "tpgtahc", "inimeg", "ciporhtna", "iapnepo", "elbaf"]
    names = re.compile(r"\b(" + "|".join(w[::-1] for w in words) + r"|gpt-?\d)\b", re.I)
    files = [ROOT / "wrangler.jsonc", ROOT / ".github" / "workflows" / "deploy.yml",
             ROOT / "scripts" / "make_fonts.py", ROOT / "docs" / "ARCHITECTURE.md"]
    files += [p for p in (ROOT / "subsequence" / "site").rglob("*") if p.suffix in (".py", ".css", ".js", ".txt")]
    files.append(Path(__file__))
    files.append(ROOT / "tests" / "test_site.py")
    for p in files:
        t = p.read_text(encoding="utf-8")
        assert not names.search(t), (p, names.search(t).group(0))
        assert not EMAIL.search(t), p


def test_totals_agree_across_pages(site):
    root, _ = site
    home, ch = page(root, "index.html"), page(root, "changes/index.html")
    shown = re.search(r'<div class="num">([\d,]+)</div><div class="lbl">text changes found', home) or \
        re.search(r'>([\d,]+)</[a-z]+>\s*<[^>]+>text changes found', home)
    assert shown, "landing shows a text changes total"
    assert f"{shown.group(1)} changes so far" in ch
