import gzip
import json

import pytest
from ss_helpers import FIXTURES, needs_fixtures

from subsequence.edgar import (EdgarClient, EdgarError, EdgarSource, FixtureSource, MissingUserAgent, NotFound,
                               RateLimiter, Response, filings_from_submissions, resolve_companies)


class FakeTransport:
    def __init__(self, routes):
        self.routes = routes  # url -> list of Response (consumed in order) or Response
        self.calls = []

    def get(self, url, headers):
        self.calls.append((url, dict(headers)))
        r = self.routes.get(url)
        if r is None:
            return Response(404, b"")
        if isinstance(r, list):
            item = r.pop(0) if len(r) > 1 else r[0]
        else:
            item = r
        if isinstance(item, Exception):
            raise item
        return item


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def clock(self):
        return self.t

    def sleep(self, d):
        self.sleeps.append(d)
        self.t += d


def client(tmp_path, routes, **kw):
    clk = FakeClock()
    t = FakeTransport(routes)
    c = EdgarClient(user_agent="Test Project contact-at-example", cache_dir=tmp_path / "cache", transport=t,
                    sleep=clk.sleep, clock=clk.clock, **kw)
    return c, t, clk


def test_user_agent_required(monkeypatch, tmp_path):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(MissingUserAgent):
        EdgarClient(cache_dir=tmp_path)
    monkeypatch.setenv("SEC_USER_AGENT", "Example contact-at-example")
    assert EdgarClient(cache_dir=tmp_path).user_agent == "Example contact-at-example"


def test_rate_limit_above_five_rejected(tmp_path):
    with pytest.raises(ValueError):
        EdgarClient(user_agent="x y", cache_dir=tmp_path, max_rps=10)


def test_user_agent_sent_and_cache_prevents_refetch(tmp_path):
    url = "https://www.sec.gov/files/company_tickers.json"
    c, t, _ = client(tmp_path, {url: Response(200, b'{"0": {"cik_str": 1, "ticker": "A", "title": "A Inc"}}')})
    assert c.company_tickers()["0"]["ticker"] == "A"
    assert c.company_tickers()["0"]["ticker"] == "A"
    assert len(t.calls) == 1
    assert t.calls[0][1]["User-Agent"] == "Test Project contact-at-example"
    # a new client on the same cache directory does not fetch either
    c2, t2, _ = client(tmp_path, {})
    assert c2.get(url)
    assert t2.calls == []


def test_retries_with_backoff_then_success(tmp_path):
    url = "https://www.sec.gov/x"
    c, t, clk = client(tmp_path, {url: [Response(503, b""), Response(429, b"", {"Retry-After": "3"}),
                                        Response(200, b"ok")]}, backoff=1.0)
    assert c.get(url) == b"ok"
    assert len(t.calls) == 3
    backoffs = [s for s in clk.sleeps if s >= 0.9]
    assert backoffs[0] >= 1.0 and backoffs[1] >= 3.0  # exponential and Retry-After honoured


def test_network_error_retried_and_gives_up(tmp_path):
    url = "https://www.sec.gov/y"
    c, t, _ = client(tmp_path, {url: [OSError("reset")]}, retries=2)
    with pytest.raises(EdgarError):
        c.get(url)
    assert len(t.calls) == 3


def test_404_raises_not_found_without_retry(tmp_path):
    c, t, _ = client(tmp_path, {})
    with pytest.raises(NotFound):
        c.get("https://www.sec.gov/missing")
    assert len(t.calls) == 1


def test_rate_limiter_spacing():
    clk = FakeClock()
    rl = RateLimiter(5, clock=clk.clock, sleep=clk.sleep)
    for _ in range(6):
        rl.wait()
    assert clk.t == pytest.approx(1.0)  # 6 calls at 5/s span one second


def test_submissions_merges_older_pages(tmp_path):
    recent = {"cik": "0000000001", "name": "A", "filings": {
        "recent": {"accessionNumber": ["0000000001-24-000002"], "form": ["10-Q"], "filingDate": ["2024-05-01"],
                   "reportDate": ["2024-03-31"], "primaryDocument": ["a-20240331.htm"], "items": [""]},
        "files": [{"name": "CIK0000000001-submissions-001.json"}]}}
    older = {"accessionNumber": ["0000000001-20-000001"], "form": ["10-K"], "filingDate": ["2020-02-01"],
             "reportDate": ["2019-12-31"], "primaryDocument": ["a-2019.htm"], "items": [""]}
    c, t, _ = client(tmp_path, {
        "https://data.sec.gov/submissions/CIK0000000001.json": Response(200, json.dumps(recent).encode()),
        "https://data.sec.gov/submissions/CIK0000000001-submissions-001.json": Response(200, json.dumps(older).encode()),
    })
    sub = c.submissions(1)
    fl = filings_from_submissions(sub)
    assert [f.accession for f in fl] == ["0000000001-20-000001", "0000000001-24-000002"]
    assert fl[0].url == "https://www.sec.gov/Archives/edgar/data/1/000000000120000001/a-2019.htm"
    assert filings_from_submissions(sub, since="2021-01-01")[0].form == "10-Q"


def test_endpoints_urls(tmp_path):
    frames = {"data": [{"cik": 2, "entityName": "B", "val": 10}, {"cik": 1, "entityName": "A", "val": 50}]}
    c, t, _ = client(tmp_path, {
        "https://data.sec.gov/api/xbrl/frames/dei/EntityPublicFloat/USD/CY2025Q2I.json":
            Response(200, json.dumps(frames).encode()),
        "https://www.sec.gov/Archives/edgar/data/1/000000000124000002/index.json": Response(200, b'{"directory": {}}'),
        "https://www.sec.gov/Archives/edgar/data/1/000000000124000002/a.htm": Response(200, b"<html/>"),
    })
    src = EdgarSource(c)
    assert [r["cik"] for r in src.public_float_ranking(2)] == ["0000000001", "0000000002"]
    assert src.filing_index(1, "0000000001-24-000002") == {"directory": {}}
    assert src.filing_file(1, "0000000001-24-000002", "a.htm") == b"<html/>"
    assert src.filing_file(1, "0000000001-24-000002", "nope.htm") is None


def test_gzip_cache_file_format(tmp_path):
    url = "https://www.sec.gov/z"
    c, _, _ = client(tmp_path, {url: Response(200, b"body")})
    c.get(url)
    with gzip.open(c.cache_path(url)) as f:
        assert f.read() == b"body"


def test_resolve_companies():
    tick = {"0": {"cik_str": 12927, "ticker": "BA", "title": "BOEING CO"}}
    assert resolve_companies(tick, ["ba", "CIK0000012927", "7084"]) == [
        ("0000012927", "BA", "BOEING CO"), ("0000012927", "BA", "BOEING CO"), ("0000007084", "", "")]
    with pytest.raises(KeyError):
        resolve_companies(tick, ["NOPE"])


@needs_fixtures
def test_fixture_source():
    src = FixtureSource(FIXTURES)
    fl = src.filings("12927")
    assert len(fl) == 24 and {f.form for f in fl} == {"10-K", "10-Q"}
    assert fl[0].filed_date <= fl[-1].filed_date
    doc = src.document(fl[-1])
    assert b"<html" in doc[:5000].lower()
    assert src.filing_index("12927", "0000012927-25-000015")["directory"]["item"]
    assert src.document_by_accession("12927", fl[0].accession) == src.document(fl[0])
    assert src.submissions(12927)["name"] == "BOEING CO"


def test_user_agent_whitespace_is_collapsed(tmp_path):
    c = EdgarClient(user_agent="Example project\r\ncontact-at-example", cache_dir=tmp_path)
    assert c.user_agent == "Example project contact-at-example"
