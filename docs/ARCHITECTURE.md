# Subsequence architecture

Subsequence keeps a version history of what public companies tell investors about their legal exposure. It covers four ideas on one pipeline:

| Idea | Module | What it produces |
|---|---|---|
| 10 Legal-proceedings diff | `segment`, `align`, `classify` | Change events between consecutive filings |
| 9 Inquiry ledger ("went quiet") | `inquiries` | One thread per disclosed government inquiry, with first and last mention |
| 11 Governance red flags | `flags` | Late filings, auditor changes, non-reliance, officer exits, cover-page checkboxes |
| 29 Trading-plan monitor | `plans` | 10b5-1 plan adoptions, terminations and trades under them |

## Hard rules

1. **$0.** Free data (SEC EDGAR, public domain), free tiers only. Never buy court documents.
2. **No AI at runtime.** No API key exists. Deterministic rules do triage. Model labelling happens in batch, by Claude sessions, and is committed as JSONL under `labels/`. The pipeline merges those labels. Anything not yet labelled is published as `review: "rules"` rather than `review: "model"`.
3. **Visitors never cause a database read.** See the read budget below.
4. **Every claim links to an official record.** Each event stores the accession number and the sec.gov URL of the filing it came from. Wording is "last mentioned in", never "closed" or "dropped".
5. **SEC fair access.** Declared User-Agent from the `SEC_USER_AGENT` variable, at most 5 requests a second (the SEC limit is 10), and every response cached so nothing is fetched twice.

## Where things run

```
GitHub Actions (daily)                     Cloudflare, account lrdrill
  fetch new filings from EDGAR
  segment -> align -> classify
  inquiries / flags / plans
  merge labels/  ---------------->  SQLite file (build artefact, not served)
  build static site + JSON  ------>  Workers static assets (free, unlimited)
  build /exports/v1  ------------->  same static assets
```

- The pipeline is Python 3.12 in `subsequence/`. State lives in one SQLite file plus an HTTP cache, both restored at the start of each run and saved at the end (GitHub release asset `data-latest`; R2 if it outgrows 2 GB).
- The development environment cannot reach sec.gov. Fetching happens only in GitHub Actions.
- The site is static files. There is no Worker script on the request path.

## Read budget (Cloudflare free tier, checked 2026-11-27)

| Resource | Free limit | Subsequence use | How it stays there |
|---|---|---|---|
| Static asset requests | Free and unlimited | All page views and all JSON | Everything a visitor sees is a pre-built file |
| Static asset files | 20,000 per deployment, 25 MiB each | Target under 5,000 | One HTML page and one JSON bundle per company. Redlines render in the browser from the company bundle, not one file per filing pair |
| Worker requests | 100,000 a day | 0 for browsing | No Worker on the request path. Do not set `run_worker_first`. Do not enable Workers Caching, which bills static requests |
| D1 rows read | 5 million a day, hard-enforced since 2026-09-01 | 0 for browsing | D1 is not used for the site. If alerts or accounts are added later, they get their own budget: at most 20 rows read per request, indexed lookups only, no table scans |
| D1 rows written | 100,000 a day | 0 | The build writes files, not D1 rows |
| R2 | 10 GB, 1M writes and 10M reads a month | 0 at first | Only if the SQLite artefact outgrows GitHub releases |
| Cron triggers | 5 per account | 0 | Scheduling is GitHub Actions |

Search is a static index built at deploy time (client-side), so it also costs nothing.

## Identity

- Company key: `cik`, the SEC Central Index Key, as a 10-digit zero-padded string.
- Filing key: `accession` in dashed form, `0000320193-25-000079`.
- Stable ids for derived records are hashes of their natural key, so a rebuild gives the same ids:
  `inq_` + first 16 hex of sha1(`cik|first_accession|normalised_anchor`).
- The company-record product (separate repo) owns corporate-family matching. Subsequence only publishes by CIK.

## Export contract for other products: `/exports/v1/`

Rebuilt in full on every site build. No runtime calls between products.

- `manifest.json`: `schema_version`, `generated_at`, `files: [{name, record_type, count, sha256, bytes}]`
- `inquiries.ndjson.gz`: one record per inquiry thread
  `{record_type:"inquiry", id, cik, company_name, title, matter_type, agency_or_court, status, first_mentioned, last_mentioned, events, confidence, review, page_url, updated_at}`
  - `matter_type`: `investigation | subpoena | litigation | other`
  - `status`: `mentioned_in_latest | not_in_latest | outcome_stated`
  - `first_mentioned`, `last_mentioned`: `{accession, form, filed_date, url}`
  - `events`: `[{date, accession, url, change_type, excerpt}]`, excerpt at most 300 characters
  - `confidence`: 0 to 1
- `flags.ndjson.gz`, `plans.ndjson.gz`: same envelope with their own `record_type`
- `exhibit21.ndjson.gz`: `{record_type:"exhibit21", cik, fiscal_year, accession, url, text}`

## Universe

Largest 500 filers first, ranked by `dei:EntityPublicFloat` from the SEC frames API (free and official). Ten years of 10-K and 10-Q history. The first milestone is 20 companies over five years.
