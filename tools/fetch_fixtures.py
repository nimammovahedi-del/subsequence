"""One-off: fetch sample EDGAR filings into ./fixtures for parser development.

Runs in GitHub Actions (this dev environment cannot reach sec.gov).
"""
import gzip, json, os, sys, time, urllib.request, urllib.error

UA = os.environ["SEC_USER_AGENT"]
OUT = "fixtures"
TICKERS = "BA WFC META TSLA JNJ PFE WMT GOOGL AMZN UNH MMM XOM GS JPM COIN SMCI UBER CVS ADM HON".split()
HISTORY = {"BA", "ADM", "SMCI"}  # full 5-year history of 10-K/10-Q
SINCE = "2021-01-01"
_last = [0.0]


def get(url, tries=4):
    for i in range(tries):
        wait = 0.25 - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data
        except urllib.error.HTTPError as e:
            print("HTTP", e.code, url, file=sys.stderr)
            if e.code in (403, 404):
                return None
            time.sleep(5 * (i + 1))
        except Exception as e:
            print("ERR", e, url, file=sys.stderr)
            time.sleep(5 * (i + 1))
    return None


def save(path, data, gz=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if gz:
        with gzip.open(path + ".gz", "wb", compresslevel=9) as f:
            f.write(data)
    else:
        with open(path, "wb") as f:
            f.write(data)


def main():
    tick = json.loads(get("https://www.sec.gov/files/company_tickers.json"))
    save(f"{OUT}/company_tickers.json", json.dumps(tick).encode())
    by_ticker = {v["ticker"]: v for v in tick.values()}
    manifest = []
    for t in TICKERS:
        cik = int(by_ticker[t]["cik_str"])
        sub_raw = get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
        save(f"{OUT}/submissions/CIK{cik:010d}.json", sub_raw)
        sub = json.loads(sub_raw)
        r = sub["filings"]["recent"]
        rows = [dict(zip(r.keys(), vals)) for vals in zip(*r.values())]
        want, seen_latest, n4, n8, nnt = [], set(), 0, 0, 0
        for row in rows:
            form = row["form"]
            if form in ("10-K", "10-Q"):
                if t in HISTORY and row["filingDate"] >= SINCE:
                    want.append(row)
                elif form not in seen_latest:
                    seen_latest.add(form)
                    want.append(row)
                    continue
                seen_latest.add(form)
            elif t in HISTORY and form == "4" and n4 < 15:
                n4 += 1
                want.append(row)
            elif t in HISTORY and form == "8-K" and n8 < 6 and any(
                i in (row.get("items") or "") for i in ("4.01", "4.02", "5.02")
            ):
                n8 += 1
                want.append(row)
            elif form.startswith("NT 10") and nnt < 2:
                nnt += 1
                want.append(row)
        for row in want:
            acc = row["accessionNumber"]
            accn = acc.replace("-", "")
            doc = row["primaryDocument"]
            if row["form"] == "4" and "/" in doc:
                doc = doc.split("/")[-1]  # raw XML, not the XSL-rendered view
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn}/{doc}"
            data = get(url)
            if data is None:
                continue
            form_dir = row["form"].replace(" ", "_").replace("/", "_")
            path = f"{OUT}/filings/{t}/{form_dir}/{row['filingDate']}_{acc}_{doc}"
            save(path, data)
            manifest.append({"ticker": t, "cik": cik, "form": row["form"], "filed": row["filingDate"],
                             "report": row.get("reportDate"), "accession": acc, "url": url,
                             "items": row.get("items"), "path": path + ".gz", "bytes": len(data)})
            # Exhibit 21 for the latest 10-K of history companies
            if row["form"] == "10-K" and t in HISTORY:
                idx = get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn}/index.json")
                if idx:
                    save(f"{OUT}/filings/{t}/index/{acc}.json", idx)
        print(t, cik, len(want), flush=True)
    # A few full-text-search responses, to learn the API shape
    for q in ('"civil investigative demand"', '"Wells notice"', '"subpoena" "Department of Justice"'):
        u = "https://efts.sec.gov/LATEST/search-index?q=" + urllib.request.quote(q) + "&forms=10-K,10-Q&dateRange=custom&startdt=2026-07-01&enddt=2026-11-27"
        d = get(u)
        if d:
            save(f"{OUT}/fts/{abs(hash(q)) % 10**8}.json", d)
    save(f"{OUT}/manifest.json", json.dumps(manifest, indent=1).encode(), gz=False)
    print("total", len(manifest), sum(m["bytes"] for m in manifest))


if __name__ == "__main__":
    main()
