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
2. **No AI at runtime.** No API key exists. Deterministic rules do triage. Model labelling happens in batch, by language-model sessions that read review packets (`review-packets`), and is committed as JSONL under `labels/`. The pipeline merges those labels. Anything not yet labelled is published as `review: "rules"` rather than `review: "model"`.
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

- The pipeline is Python 3.12 in `subsequence/`. State lives in one SQLite file plus an HTTP cache. The SQLite file is saved, gzipped, as an asset of the GitHub release `data-latest` (R2 if it outgrows the 2 GB asset limit); the HTTP cache lives in the Actions cache.
- The development environment cannot reach sec.gov. Fetching happens only in GitHub Actions.

### Backfill and daily runs

- **Backfill** (`.github/workflows/backfill.yml`, manual): the company list (`--top N`) is split into N shards by `--shard I/N`. Companies are sorted by CIK and the k-th goes to shard `k mod N + 1`, so the split is deterministic and shard sizes differ by at most one. Each shard job runs `ingest` and `build` into its own SQLite file and uploads it as an artifact. A final job runs `merge`, which copies every company from the shard files into one database (a company in a later file replaces all of its rows), re-applies `labels/`, and exports once. Sharded-then-merged output is byte-identical to an unsharded run (tested on the fixtures). At most two shards run at a time, each limited to 2.5 requests a second, so the total stays at 5.
- **Daily** (`.github/workflows/daily.yml`, scheduled): restores the database from the release asset, runs `run-all --since-last` and exports. `--since-last` asks each stored company only for filings on or after its newest stored filing, and `build --incremental` re-aligns and re-threads only companies that got a new filing. Flags and plans (8-Ks, Form 4s) are refreshed for every company, because they arrive between periodic filings. Incremental output is byte-identical to a full rebuild (tested on the fixtures).
- Flags and plans are stored in the `feed_records` table at build time, so `merge` and `export --no-feeds` need no access to EDGAR. In incremental runs a company whose submissions list is unchanged (same accession numbers) keeps its stored flags and plans.
- Both workflows read `SEC_USER_AGENT` from `vars.SEC_USER_AGENT` and stop at the first step if it is unset. Neither deploys anything; `deploy.yml` (manual only) is the one workflow that would. Both are untested: they were checked by reading, YAML parsing and a local run of the same commands against the fixtures.
- Known limits, from estimates rather than runs: a ten-year, 500-company backfill is about 25 times the 35-minute live run, about 15 hours of fetching at 5 requests a second, so 12 shards (2 at a time) take about 2.5 hours each. The database is about 170 KB per filing on the fixtures, so about 3.5 GB for 20,000 filings, which should gzip to about 1 GB, under the 2 GB asset limit. The HTTP caches of all shards together will exceed the 10 GB Actions cache limit, so older shard caches get evicted. The daily run's own cache starts empty: its first runs re-read the 8-K, Form 4 and periodic documents of every company that filed anything that day.
- The site is static files. There is no Worker script on the request path.

## Read budget (Cloudflare free tier, checked 2026-11-27)

| Resource | Free limit | Subsequence use | How it stays there |
|---|---|---|---|
| Static asset requests | Free and unlimited | All page views and all JSON | Everything a visitor sees is a pre-built file |
| Static asset files | 20,000 per deployment, 25 MiB each | 251 for the 20-company preview; about 11,000 for 500 companies over ten years at the ceiling, about 7,800 expected | See "Site file budget" below. Redlines render in the browser from the per-section change files, not one file per filing pair |
| Worker requests | 100,000 a day | 0 for browsing | No Worker on the request path. Do not set `run_worker_first`. Do not enable Workers Caching, which bills static requests |
| D1 rows read | 5 million a day, hard-enforced since 2026-09-01 | 0 for browsing | D1 is not used for the site. If alerts or accounts are added later, they get their own budget: at most 20 rows read per request, indexed lookups only, no table scans |
| D1 rows written | 100,000 a day | 0 | The build writes files, not D1 rows |
| R2 | 10 GB, 1M writes and 10M reads a month | 0 at first | Only if the SQLite artefact outgrows GitHub releases |
| Cron triggers | 5 per account | 0 | Scheduling is GitHub Actions |

Search is a static index built at deploy time (client-side), so it also costs nothing.

## Static site: `/`

`python -m subsequence site --out dist` exports `--db` into `dist/` and writes the pages next to the JSON (`--from DIR` renders an existing export instead; `run-all --site` does both in one run). Code: `subsequence/site/`. The pages read only `api/v1` and `exports/v1`, so they show exactly what the downloads contain. `wrangler.jsonc` serves `dist/` as static assets with no Worker script; `.github/workflows/deploy.yml` (manual, untested) uploads it.

| Path | Page |
|---|---|
| `/` | landing: counts, the four tools, the checked went-quiet list and a quarter grid |
| `/companies/`, `/company/<cik>/` | company list; one page per company with inquiries, the latest changes (word diffs), flags, plans and filings read. All changes load on demand from `api/v1/company/<cik>/changes-*.json` |
| `/inquiries/`, `/inquiry/<id>/` | every published inquiry; one page per inquiry with its full timeline |
| `/went-quiet/` | the `inquiries` list of `went-quiet.json` only; `unverified_candidates` are never shown |
| `/changes/`, `/flags/`, `/plans/` | the most recent 200 changes, 300 flags and 300 plan records; the rest are on company pages and in the exports |
| `/how-it-works/`, `/data/`, `/corrections/`, `404.html` | method, downloads, corrections |
| `/assets/`, `/favicon.svg`, `/search-index.json` | one CSS file, one JS file, five Latin-subset Inter WOFF2 files (SIL OFL, `scripts/make_fonts.py`), the client-side search index |

No page requests anything from another host. Every page works without JavaScript; the script adds search suggestions, filters, the inquiry side panel and loading of all changes.

### Site file budget

| Files | 20 companies, filings 2021-01 to 2026-11 (measured) | 500 companies, ten years (estimate) |
|---|---|---|
| Fixed: 11 pages, 8 assets, favicon, search index, `index.json`, `went-quiet.json`, 5 export files | 28 | 28 |
| Company HTML pages, 1 per company | 20 | 500 |
| Company JSON, 1 to 11 per company | 83 (mean 4.2) | 2,250 expected (mean 4.5), 5,500 ceiling |
| Inquiry pages, 1 per published thread | 122 (6.1 per company) | about 5,000 |
| Total | **251** | **about 7,800 expected, 11,000 at the JSON ceiling** |

Assumptions: the JSON figures are the estimate in "Company data" below. Inquiry pages: the 20 preview companies were chosen for heavy legal disclosure and publish 6.1 threads each over six years; scaled to ten years that is about 10 per company, so 500 x 10 = 5,000 is an upper estimate for a list that includes many lighter filers. Both totals stay under the 20,000 limit. The part that can grow without a per-company cap is the inquiry pages: the limit would be reached at about 28 published threads per company on average with every company at the JSON ceiling. If that approaches, the cut is to stop writing `/inquiry/<id>/` pages and link each inquiry to its anchor on the company page (`page_url` in the export already points there, and the company page carries each inquiry's status and first events), not to drop pages silently. `build_site` counts every file in the output directory after each build and prints `DEPLOYMENT LIMIT EXCEEDED` above 20,000 files or 25 MiB; the deploy workflow stops on that line.

## Identity

- Company key: `cik`, the SEC Central Index Key, as a 10-digit zero-padded string.
- Filing key: `accession` in dashed form, `0000320193-25-000079`.
- Stable ids for derived records are hashes of their natural key, so a rebuild gives the same ids:
  `inq_` + first 16 hex of sha1(`cik|first_accession|normalised_anchor`).
- The company-record product (separate repo) owns corporate-family matching. Subsequence only publishes by CIK.

## Company data for the site: `/api/v1/`

| File | Contents |
|---|---|
| `index.json` | every company: cik, name, ticker, counts, latest filing, `bundle` path |
| `went-quiet.json` | inquiry records with status `not_in_latest`, except those whose `absence_note` is `reworded_still_present` or `merged_into_other_paragraph` |
| `company/<cik>.json` | the first file a company page loads: `company`, `filings` (with section methods and lengths), `inquiries` (same records as the export), `change_counts` per section (`total`, `boilerplate`, `indexed`), `change_files`, `changes`, `snippets_omitted` |
| `company/<cik>/changes-<kind>.json` | full change records for one section: `legal_proceedings`, `contingencies` or `risk_factors` |
| `company/<cik>/changes-<kind>-<year>[-<year>][-pN].json` | the same, split when one file would exceed the file limit: whole years packed together in filing order, a year split by filing, a filing by change |

- `changes` in the company file is a compact index of the changes that are not tagged boilerplate, grouped by comparison: `[{kind, from_accession, to_accession, file, items: [{id, change_type, tags, materiality, snippet}]}]`. `file` indexes `change_files` (`{path, kind, count, from_date, to_date}`), where the full record with `old_text` and `new_text` lives. Boilerplate changes are counted in `change_counts` and kept in the change files, not in the index.
- `snippet` is about 200 characters starting a few words before the first changed word. If the company file would exceed 900,000 bytes, snippets are set to null, lowest materiality first, and `snippets_omitted` counts them.
- Full change records: `{id, kind, change_type, from_accession, to_accession, old_text, new_text, similarity, tags, entities, materiality, review}`. Filing dates, forms and URLs come from the company file's `filings`.

**Size targets**, checked by a size report printed at every export (`SIZE TARGET EXCEEDED` lines; `--strict-sizes` makes them fatal) and by a test on the fixtures:

| Target | Limit | Fixtures (20 companies) | Live estimate, 10 years (see below) |
|---|---|---|---|
| company file (first load) | under 1 MB | largest 244 KB (SMCI) | largest 900 KB (3M, 2,907 of 4,087 snippets dropped) |
| any single file | under 2 MB | largest 1.05 MB | largest 1.93 MB |
| JSON files per company | at most 11 (12 with the HTML page) | at most 4 | at most 9, mean 4.5 |

If a company would need more than 11 JSON files, boilerplate changes are left out of its change files too (`boilerplate_included: false`); they stay counted.

Live estimate: the 20 preview bundles (2021-01 to 2026-11) were re-split with the same code, and each company's history was replayed shifted back five years and cut at 2017-01-01 to approximate ten years. For those 20 companies that gives 66 MB in 91 files. These 20 were chosen for heavy legal disclosure, so 500 times their mean (1.7 GB, about 2,300 files) is an upper estimate.

## Export contract for other products: `/exports/v1/`

Rebuilt in full on every site build. No runtime calls between products.

- `manifest.json`: `schema_version`, `generated_at`, `files: [{name, record_type, count, sha256, bytes}]`
- `inquiries.ndjson.gz`: one record per inquiry thread
  `{record_type:"inquiry", id, cik, company_name, title, matter_type, agency_or_court, status, absence_note, absence_evidence, absent_from_later_annual, absence_verified, merged_from, first_mentioned, last_mentioned, events, confidence, review, page_url, updated_at}`
  - `matter_type`: `investigation | subpoena | litigation | other`
  - `status`: `mentioned_in_latest | not_in_latest | outcome_stated`, always computed from the filings. A label with `absence_note: outcome_stated_elsewhere` exports `outcome_stated`.
  - `absence_note`: `null | absent | reworded_still_present | merged_into_other_paragraph | outcome_stated_elsewhere`, set only by a reviewed label and only while status is `not_in_latest` (or became `outcome_stated` through it). `reworded_still_present` and `merged_into_other_paragraph` mean the matter is still in the next filing in other words, so these threads are left out of went-quiet. `absence_evidence`: null or a short quote supporting the note.
  - `absent_from_later_annual`: true when a 10-K filed after the last mention exists and leaves the matter out (rule 2 of "went quiet" below). `absence_verified`: true only when a reviewer set the absence note after reading a verify packet, that is the complete legal-proceedings and contingencies sections of that 10-K; false otherwise, including for every unlabelled thread.
  - `merged_from`: ids of threads combined into this one by `same_matter_as` labels (union of mentions, earliest first mention, latest last mention, status recomputed). The exported id is that of the thread the others point to. Threads labelled `drop` are not exported.
  - `first_mentioned`, `last_mentioned`: `{accession, form, filed_date, url}`
  - `events`: `[{date, accession, url, change_type, excerpt}]`, excerpt at most 300 characters
  - `confidence`: 0 to 1
- `flags.ndjson.gz`, `plans.ndjson.gz`: same envelope with their own `record_type`
- `exhibit21.ndjson.gz`: `{record_type:"exhibit21", cik, fiscal_year, accession, url, text}`

## Universe

Largest 500 filers first, ranked by `dei:EntityPublicFloat` from the SEC frames API (free and official). Ten years of 10-K and 10-Q history. The first milestone is 20 companies over five years.

## When a matter counts as "went quiet"

A thread is listed in `api/v1/went-quiet.json` only when all of these hold:

1. Its status is `not_in_latest`: a later filing of a form that has carried the matter leaves it out.
2. An annual report (10-K) filed after the last mention also leaves it out. Many filers restate a matter only in the 10-K and use 10-Qs for updates, so absence from a 10-Q alone is not evidence.
3. No label says the matter is still present in other words (`reworded_still_present`, `merged_into_other_paragraph`) or that an outcome was stated.

The wording on any page is "last mentioned in", never "closed" or "dropped".

Each inquiry record carries rule 2 as `absent_from_later_annual` (true or false), so other products can apply the same test. `python -m subsequence verify-packets --out DIR` writes one JSON file per thread that currently qualifies, with the thread's first and last mention and the complete legal-proceedings and contingencies sections of the first 10-K after the last mention, so a reviewer can check rule 2 against the whole text rather than against the closest paragraphs. A label that records that check sets `absence_verified: true`.

A thread must stay one matter from first to last mention, or rule 1 measures the wrong thing. The linker (`inquiries.py`) holds every link to the thread's first mention by its subject terms (names, places, districts, amounts, docket numbers) and its opening event date, not only to the previous mention, and splits paragraphs that enumerate several dated matters. `scripts/drift_report.py` scores how far each stored thread drifts.

4. A reviewer has read the complete legal sections of that annual report and recorded `absence_verified: true`. Threads that pass rules 1 to 3 but lack this check are written to `unverified_candidates` in the same file and must not be shown as "went quiet".
