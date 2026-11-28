# Milestone 1: core pipeline

Status as of 2026-11-28. Every number here was measured on the fixture set
(20 companies, 105 periodic filings). sec.gov was never contacted. The live
`EdgarSource` path is implemented and unit-tested against a fake transport, but
it has not run against EDGAR.

## What runs

```
pip install -e ".[test]"
python -m subsequence run-all --source fixtures          # ingest, build, export to dist/
python -m subsequence coverage
python -m subsequence review-queue --out queue.jsonl
pytest
```

The pipeline runs these steps in order. On one machine the full run takes about 45 s.

1. **Ingest:** `edgar.py` loads the companies and filings into SQLite (`store.py`).
2. **Segment:** `segment.py` splits each filing into sections.
3. **Align:** `align.py` compares paragraphs and produces change events.
4. **Classify:** `classify.py` tags each change and scores it.
5. **Threads:** `inquiries.py` builds the inquiry threads.
6. **Labels:** `labels.py` merges the manual labels.
7. **Export:** `export.py` writes `exports/v1` and `api/v1`.

Nothing in the pipeline calls an AI model or a paid service.

## Section coverage (all 105 fixture filings)

| Section | Found | Rate | Target |
|---|---|---|---|
| Legal proceedings (Item 3 / Part II Item 1, own text or cross-reference) | 105/105 | 100% | 100% |
| of which only a cross-reference to a note | 80 | | |
| Contingencies note | 95/105 | 90.5% | 95%, **missed** |
| Risk factors in 10-K | 34/34 | 100% | 95% |
| Risk factors, any form | 102/105 | 97.1% | |

The contingencies target is missed. All 10 misses were checked by hand:

- **ADM 10-Qs, 9 filings from 2021 to 2023.** These filings have no legal or contingencies note at all. Their legal matters appear only in Part II Item 1, which is captured as legal proceedings, so no legal text is lost.
- **WFC 10-K, 1 filing.** The financial statements, including the legal-actions note, are in Exhibit 13, and the fixtures do not include that exhibit.

The 3 filings without risk factors are 10-Qs from GS, JNJ and XOM that have no Item 1A.

The text of each section is found in one of three ways:

1. The inline XBRL text-block concept: LegalMatters, CommitmentsAndContingencies and similar.
2. Item headings, picking the candidate with the most content, which skips the table of contents.
3. Fallbacks: note headings, table-of-contents links, and bare titles. HON is the case that needs bare titles.

## Change events, BA / ADM / SMCI (fixtures span 2021-02 to 2026-11, 24 filings each)

Risk factors are compared only from one 10-K to the next. Legal proceedings and contingencies are compared from each filing to the previous one.

| | BA | ADM | SMCI |
|---|---|---|---|
| total changes | 317 | 364 | 1019 |
| not boilerplate | 211 | 301 | 827 |
| contingencies added / modified / removed | 3 / 37 / 5 | 12 / 36 / 6 | 17 / 106 / 10 |
| legal proceedings added / modified / removed | 4 / 13 / 4 | 8 / 19 / 7 | 0 / 28 / 0 |
| risk factors added / modified / removed | 32 / 185 / 34 | 92 / 135 / 49 | 231 / 355 / 272 |

**Tag counts:**

- **BA:** boilerplate 106, amount 51, government_inquiry 45, litigation 41, settlement 33, amount_changed 26, outcome_stated 5.
- **ADM:** litigation 74, boilerplate 63, government_inquiry 35, settlement 30, amount 26, outcome_stated 10, amount_changed 6.
- **SMCI:** boilerplate 192, litigation 118, amount 64, government_inquiry 57, amount_changed 43, settlement 27, outcome_stated 10.

SMCI's risk-factor counts are large because the company rewrote and reordered its risk factors after its delayed 2024 filings. The tool reports that churn literally and does not try to summarise it.

## Inquiry threads

The run produced 52 threads across 16 companies. Status counts are 35 mentioned_in_latest, 13 outcome_stated and 4 not_in_latest.

Most companies have only 2 fixture filings, so for them a thread has at most 2 mentions. Only BA, ADM and SMCI have long histories.

**ADM**

| Thread | First mentioned | Last mentioned | Status |
|---|---|---|---|
| DOJ/SEC inquiry: Intersegment Sales Investigations | 2024-03-12 (10-K) | 2025-11-04 | not_in_latest |

The latest filing is the 10-K of 2026-02-17. It no longer contains the paragraph, which was confirmed in the text.

**SMCI**

| Thread | First mentioned | Last mentioned | Status |
|---|---|---|---|
| SEC inquiry: marketing expenses | 2021-02-05 | 2022-08-29 | outcome_stated |
| DOJ/SEC subpoena: publication in a short seller report | 2025-02-25 | 2025-11-07 | not_in_latest |
| SEC subpoena: investigation entitled In the Matter of Super Micro Computer | 2026-02-06 | 2026-11-06 | mentioned_in_latest |
| DOJ inquiry: allegations described in the March 19 [indictment] | 2026-05-11 | 2026-11-06 | mentioned_in_latest |
| USITC action: [Netlist Section 337 complaints] | 2026-08-31 | 2026-11-06 | mentioned_in_latest |

Notes on the SMCI threads:

- **Marketing expenses.** The outcome is the SEC settlement of August 2020.
- **Short seller report.** These are the late-2024 DOJ and SEC inquiries. The 2026 text instead describes a formal SEC investigation and an SDNY grand jury subpoena. The tool shows these as separate threads. It does not claim the earlier inquiry ended.

**BA**

| Thread | First mentioned | Last mentioned | Status |
|---|---|---|---|
| DOJ/FAA inquiry: regarding the evaluation of the 737 MAX airplane (DPA paragraph) | 2021-02-01 | 2022-01-31 | outcome_stated |
| DOJ/SEC inquiry: accidents and the 737 MAX | 2021-02-01 | 2026-10-27 | mentioned_in_latest |
| Government inquiry: Alaska Airlines Flight 1282 accident | 2024-04-24 | 2026-10-27 | mentioned_in_latest |

The door-plug thread has no named agency. Its text says "government inquiries and investigations", so the title begins "Government".

## Manual verification against filing text

**Threads.** 17 threads were read against the mention text: all of ADM, SMCI and BA, plus AMZN, GOOGL (4), HON (2), JNJ (2), UBER and MMM-DOL. The problems found and fixed in this milestone were:

- ADM went quiet too early, because "under investigation by" was not recognised.
- BA's 737 MAX and door-plug matters were swapped or split between threads.
- ADM's DOJ chunk split off because of an anaphoric "same subject matter" sentence.
- JNJ's Remicade CID was split by "closing the investigation".
- GOOGL's ACCC and JFTC matters were attributed to the European Commission through the shared heading. ACCC, JFTC, KFTC and CCI were added to the agency list.
- GOOGL's Digital Markets Act matter was duplicated, because "both investigations" was not treated as anaphoric.
- The AMZN title was the underscore heading "_____".
- The SMCI USITC status was outcome_stated, triggered by "expected to resolve" and by requested "cease-and-desist orders".
- HON (Petrobras "comprehensive resolution") and UBER (EDD audit settlement) were missing outcome_stated.
- matter_type was taken from the whole text. It now comes from the anchor sentence, so ADM is "investigation", not "subpoena".

**Changes.** 30 change events were read in full: 22 for BA and SMCI, sampled by materiality, and 8 random ADM changes. Problems found and fixed:

- One BA paragraph split into two came out as an unrelated "modified" plus "added". `align.py` now has a partial-ratio path for this.
- outcome_stated was given to modifications whose outcome sentence already existed. It is now tagged only for new outcome phrases.
- Removing a 26-word sentence was counted as boilerplate rewording. Removing or adding a sentence now always counts as substantive.
- "(Unaudited)" and running headers leaked into the sections.
- A paragraph broken mid-sentence across a page was not rejoined.

These were confirmed correct:

- SMCI removed the SEC-matter paragraph.
- Date-roll and note-renumbering changes are boilerplate.
- amount_changed is correct on BA and ADM accrual changes.
- ADM's AOT ethanol case is outcome_stated (the motions to dismiss were granted).
- ADM's January 2024 class action was added.
- ADM added the SEC $1 million environmental threshold paragraph.

## Known failures and limits

- **Contingencies coverage is 90.5%, below the 95% target** (see above).
- **Status is literal.** not_in_latest only means the latest periodic filing does not contain the matter. A matter disclosed only in 10-Ks shows not_in_latest after a 10-Q. JNJ MedTech and PFE are examples. The wording never says "closed" or "dropped".
- **Short or mechanical titles.** They are built from a heading, a connector phrase or keywords. Examples: "USITC action: international allegations instituted vigorously" (AMZN) and "CFPB/OCC inquiry: jpmorganchase guaranteeing proceedings affiliated" (JPM). Some headings come from section titles and not from the matter: MMM "DOL inquiry: Environmental Liabilities" is really the OSHA Prairie du Chien matter.
- **Linking is heuristic.** It relies on keyword cosine plus agency overlap, with a gap limit of 4 filings. A matter that is reworded heavily and loses its keywords will start a new thread, and the old thread will show not_in_latest. With 2 fixture filings for most companies this is barely exercised outside BA, ADM and SMCI.
- **Non-specific paragraphs are tagged.** Routine boilerplate such as "routinely receives inquiries from government agencies" still gets the government_inquiry tag on changes. It does not seed threads, because a specificity of at least 0.5 is required. Short headings ("Government Investigations") are paragraphs, so adding one is a change event.
- **Cross-reference-only edits are not always boilerplate.** For example, "see Note 13 in Item 8" changing to "see Note 10" is boilerplate when the only change is the number. When surrounding words change too, it can come out as substantive.
- **Exhibit 21 works but has no data.** Finding the exhibit in a filing index is implemented and tested. The fixtures contain no exhibit files, so `exhibit21.ndjson.gz` has 0 records. FixtureSource.filing_file returns None.
- **Review is always "rules".** No labels are checked in yet. `review-queue` produces the queue, and `labels/README.md` describes the format.
- **Not handled:** 8-K text, amended filings (10-K/A) as their own versions, Exhibit 13 financial statements, and non-English text. Litigation threads are not built: only government inquiries form threads, and private litigation is visible as tagged changes.

## Deviations from ARCHITECTURE.md

- The SQLite tables have extra columns beyond the documented ones: `sections.method`, `heading` and `xref`; `changes.entities` and `materiality`; `inquiries.anchor`, `same_matter_as` and `outcome_text`.
- Inquiry `events[].change_type` has two values beyond first_mention and modified: `last_mention`, and `not_mentioned` (the next filing after the last mention).
- `exhibit21.ndjson.gz` includes only rows whose text was fetched.
- The flags and plans files come from the sibling modules `flags.py` and `plans.py`. They are called from `export.py`, and their exceptions are caught.

## Live run against EDGAR (2026-11-28)

The `preview-run` workflow ran the whole pipeline against live EDGAR for the same 20 companies, filings since 2021-01-01. Output is on the orphan branch `data-preview`.

| Measure | Result |
|---|---|
| Wall time | 35 min 26 s on a GitHub-hosted runner, cold cache |
| Peak memory | about 590 MB |
| Periodic filings | 456 (113 10-K, 343 10-Q) |
| Legal proceedings found | 456 of 456 (331 are cross-references) |
| Contingencies note found | 441 of 456 (96.7%) |
| Risk factors in 10-Ks | 112 of 113 |
| Change events | 18,199 |
| Inquiry threads | 147: 56 mentioned in latest, 33 outcome stated, 58 not in latest |
| Flags | 1,140 |
| Plan records | 2,932 |
| Exhibit 21 texts | 113 |
| Company bundles | 37 MB of JSON in total, largest 5.9 MB (3M) |

What the live run shows that the samples did not:

- The 58 "not in latest" threads are not yet fit to publish as a feed. Several are the same matter split into two or three threads (J&J opioid subpoenas, Pfizer Quillivant, 3M PFAS), some have mechanical titles that are not readable, and single-mention threads with low confidence are mostly noise. They need the batch labelling pass (merge, retitle, drop) before anything is shown.
- Company bundles are large because every change carries full old and new text. They must be split or trimmed before the site is built (target under 1 MB per first load).
- A full 500-company, ten-year backfill will not fit one 6-hour job at this speed. It needs the HTTP cache persisted between runs and the backfill sharded across several runs.

## After the first labelling batch (2026-11-28)

Four Sonnet sessions labelled all 147 threads from review packets (`labels/2026-11-28-batch-01.jsonl`): 10 dropped, 29 merged into another thread, 55 absence notes (20 absent, 20 outcome stated elsewhere, 12 reworded and still present, 3 merged into another paragraph).

| | Rules only | With labels and the annual-report rule |
|---|---|---|
| Published threads | 147 | 108 |
| Listed as "went quiet" | 58 | 14 |
| Warm-cache run time | 35 to 43 min cold | 7 to 11 min |

Known problems the labels do not fix:

- **Thread drift.** For filers with dense legal notes (J&J, Pfizer, Meta, CVS, 3M) the linker sometimes carries a thread from one matter into a neighbouring one, so the first and last mention can describe different matters. Labellers flagged about a dozen such threads. The linker needs a stricter subject test, and drifted threads need splitting, before these companies' pages are trustworthy.
- **Weak evidence for "absent".** A labeller sees only the five most similar paragraphs of the next filing. Each of the 14 listed threads should get a second check against the full legal sections of the later annual report before it is published.
- **Spin-offs.** A matter can leave a company's filings because the business left the company (3M's health-care spin-off), which is not silence.
- Review packets cap mention text, and some 3M and Meta paragraphs were truncated.
