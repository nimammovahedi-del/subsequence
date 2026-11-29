"""Write the static site next to the JSON of a finished export.

    from subsequence.site import build_site
    build_site("dist")                  # site pages into dist/, reading dist/api and dist/exports
    build_site("preview", out="site")   # read one build, write the site (and a copy of the data) elsewhere

The output is static files only: HTML, one CSS file, one JS file, fonts, a
favicon and a small search index. No page needs a server."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from . import pages
from .data import SiteData

ASSETS = Path(__file__).resolve().parent / "assets"

# Cloudflare Workers static assets, free plan (ARCHITECTURE.md)
MAX_FILES = 20_000
MAX_FILE_BYTES = 25 * 1024 * 1024

# Files this module writes, so a rebuild can remove pages that no longer exist
_SITE_DIRS = ("assets", "companies", "company", "inquiries", "inquiry", "went-quiet", "changes", "flags", "plans",
              "how-it-works", "data", "corrections", "legal")
_IMAGES = ("og.png", "apple-touch-icon.png", "favicon-32.png", "icon-192.png")
_SITE_FILES = ("index.html", "404.html", "favicon.svg", "search-index.json") + _IMAGES


def _write(path: Path, text: str, written: list[Path]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    written.append(path)


def _clear_site(out: Path) -> None:
    """Remove pages from an earlier site build. JSON under api/ and exports/
    is left alone; company/<cik>/ holds only index.html files."""
    for name in _SITE_FILES:
        p = out / name
        if p.is_file():
            p.unlink()
    for name in _SITE_DIRS:
        p = out / name
        if p.is_dir():
            shutil.rmtree(p)


def count_files(out: Path) -> dict:
    """Every file a deployment of ``out`` would upload, by kind."""
    files = [p for p in Path(out).rglob("*") if p.is_file() and ".git" not in p.parts]
    kinds: dict[str, int] = {}
    for p in files:
        rel = p.relative_to(out).parts
        if rel[0] == "api":
            k = "api_json"
        elif rel[0] == "exports":
            k = "exports"
        elif rel[0] == "assets":
            k = "assets"
        elif p.suffix == ".html":
            k = "html"
        else:
            k = "other"
        kinds[k] = kinds.get(k, 0) + 1
    largest = max((p.stat().st_size for p in files), default=0)
    return {"total": len(files), "by_kind": dict(sorted(kinds.items())), "largest_bytes": largest}


def build_site(src: str | Path, out: str | Path | None = None) -> dict:
    """Build the site from the export in ``src`` into ``out`` (default: the
    same directory). When they differ, ``api/`` and ``exports/`` are copied
    so that the output is a complete deployment. Returns counts."""
    src = Path(src)
    out = Path(out) if out is not None else src
    out.mkdir(parents=True, exist_ok=True)
    if out.resolve() != src.resolve():
        for sub in ("api", "exports"):
            if (out / sub).exists():
                shutil.rmtree(out / sub)
            if (src / sub).exists():
                shutil.copytree(src / sub, out / sub)
    d = SiteData(out)
    _clear_site(out)

    written: list[Path] = []
    # assets: one CSS, one JS, fonts
    css = (ASSETS / "site.css").read_text(encoding="utf-8")
    js = (ASSETS / "site.js").read_text(encoding="utf-8")
    version = hashlib.sha1((css + js).encode("utf-8")).hexdigest()[:10]
    _write(out / "assets" / "site.css", css, written)
    _write(out / "assets" / "site.js", js, written)
    (out / "assets" / "fonts").mkdir(parents=True, exist_ok=True)
    for f in sorted((ASSETS / "fonts").iterdir()):
        if f.suffix in (".woff2", ".txt"):
            shutil.copyfile(f, out / "assets" / "fonts" / f.name)
            written.append(out / "assets" / "fonts" / f.name)
    _write(out / "favicon.svg", pages.favicon_svg(), written)
    for name in _IMAGES:  # share card and icons, served from the site root
        shutil.copyfile(ASSETS / "img" / name, out / name)
        written.append(out / name)
    _write(out / "search-index.json", pages.search_index(d), written)

    L = pages.Layout(d, version)
    _write(out / "index.html", pages.landing(L), written)
    _write(out / "404.html", pages.not_found_page(L), written)
    _write(out / "companies" / "index.html", pages.companies_page(L), written)
    for c in d.index:
        _write(out / "company" / c["cik"] / "index.html", pages.company_page(L, c["cik"]), written)
    _write(out / "inquiries" / "index.html", pages.inquiries_page(L), written)
    for i in d.inquiries:
        _write(out / "inquiry" / i["id"] / "index.html", pages.inquiry_page(L, i), written)
    _write(out / "went-quiet" / "index.html", pages.went_quiet_page(L), written)
    _write(out / "changes" / "index.html", pages.changes_page(L), written)
    _write(out / "flags" / "index.html", pages.flags_page(L), written)
    _write(out / "plans" / "index.html", pages.plans_page(L), written)
    _write(out / "how-it-works" / "index.html", pages.how_page(L), written)
    _write(out / "data" / "index.html", pages.data_page(L), written)
    _write(out / "legal" / "index.html", pages.legal_page(L), written)

    counts = count_files(out)
    problems = []
    if counts["total"] > MAX_FILES:
        problems.append(f"{counts['total']} files > {MAX_FILES} per deployment")
    if counts["largest_bytes"] > MAX_FILE_BYTES:
        problems.append(f"a file of {counts['largest_bytes']} bytes > {MAX_FILE_BYTES}")
    return {"pages": sum(1 for p in written if p.suffix == ".html"), "site_files": len(written),
            "deployment": counts, "problems": problems, "out": str(out)}


def format_report(res: dict) -> str:
    dep = res["deployment"]
    kinds = ", ".join(f"{k} {v}" for k, v in dep["by_kind"].items())
    lines = [f"site: {res['pages']} pages, {res['site_files']} site files -> {res['out']}",
             f"deployment: {dep['total']} files ({kinds}); largest {dep['largest_bytes']:,} bytes; "
             f"limits {MAX_FILES:,} files, {MAX_FILE_BYTES:,} bytes per file"]
    lines += [f"DEPLOYMENT LIMIT EXCEEDED {p}" for p in res["problems"]]
    return "\n".join(lines)
