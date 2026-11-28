# Feeds: governance red flags and 10b5-1 trading plans

Modules: `subsequence/flags.py` (idea 11), `subsequence/plans.py` (idea 29),
`subsequence/feeds_schema.py` (shared helpers, inline XBRL reader, NDJSON writer,
SQLite DDL). Rules only, no model at runtime. Every record is published with
`review: "rules"` and carries the accession and the sec.gov URL of the filing it
came from. A flag says that a filing of a given kind exists and what it states.
It is not an accusation, and the wording stays neutral ("reports", "states",
"the box is checked").

## Record envelopes

Flag (`flags.ndjson.gz`):

```
{record_type:"flag", id, cik, company_name, flag_type, date, accession, form, url,
 detail{...}, excerpt (<=300 chars), review:"rules"}
```

Plan (`plans.ndjson.gz`):

```
{record_type:"plan", id, cik, company_name, person, role, event, date, accession, form, url,
 detail{...}, excerpt (<=300 chars), review:"rules"}
```

- `id`: `flg_` / `pln_` + first 16 hex of sha1 of the natural key
  (`cik|accession|flag_type|extra` for flags, `cik|accession|event|person_key|date|extra`
  for plans). A flag built from submissions metadata and the same flag after document
  parsing have the same id, so the richer version overwrites the thinner one on upsert.
- `date`: filing date for flags; event date for plans (adoption or termination date,
  or the first transaction date for `trade_under_plan`). Item 408 records with no
  stated date fall back to the period end and say so in `detail.date_is_period_end`.
- `url`: `https://www.sec.gov/Archives/edgar/data/<cik>/<accession without dashes>/<primaryDocument>`,
  or the `-index.htm` page when the submissions index has no primary document.
- `write_ndjson(records, path)` sorts by `(cik, date, id)`, writes sorted-key JSON
  lines and gzips with mtime 0, so the same input gives byte-identical files
  (checked: two runs over the fixtures gave the same md5).

## Flag types

| flag_type | Source | Rule |
|---|---|---|
| `late_filing_notice` | submissions | form `NT 10-K`, `NT 10-Q`, `NT 10-K/A`, `NT 10-Q/A` |
| `auditor_change` | submissions | 8-K or 8-K/A with item 4.01 |
| `non_reliance` | submissions | item 4.02 |
| `officer_director_change` | submissions | item 5.02 |
| `material_impairment` | submissions | item 2.06 |
| `delisting_notice` | submissions | item 3.01 |
| `cybersecurity_incident` | submissions | item 1.05 |
| `periodic_report_amendment` | submissions | form `10-K/A`, `10-Q/A`, `10-KT/A`, `10-QT/A` |
| `cover_error_correction` | 10-K cover iXBRL | `dei:DocumentFinStmtErrorCorrectionFlag` true |
| `cover_recovery_analysis` | 10-K cover iXBRL | `dei:DocumentFinStmtRestatementRecoveryAnalysisFlag` true |
| `cover_icfr_attestation_absent` | 10-K cover iXBRL | `dei:IcfrAuditorAttestationFlag` false (filer category in detail; non-accelerated filers are not required to include one) |
| `flag_cluster` | rule over the above | see below |

Document enrichment (same record, extra `detail` fields, `detail.source =
"submissions+document"`):

- NT 10-K / NT 10-Q: `period_ended`, Part III narrative excerpt (the boilerplate
  "is unable to file" sentence is skipped), `reason_tags` (investigation,
  special_committee_or_review, material_weakness, restatement_or_error_correction,
  auditor_matter, listing_exchange_mentioned, acquisition_or_transaction,
  system_or_staffing), `expected_filing_date`, `within_extension_period_stated`,
  `significant_change_in_results_anticipated` (Part IV question 3).
- Item 4.01: `change_type` (auditor_resigned, auditor_dismissed,
  declined_to_stand_for_reappointment, new_auditor_engaged), `former_auditor`,
  `new_auditor`, `firms_named`, `disagreements` (true/false/null when not stated),
  `reportable_events`, `material_weakness_mentioned`, `adverse_or_qualified_opinion`,
  `letter_from_auditor_exhibit_16`.
- Item 4.02: `periods_affected` (phrases such as "fiscal years ended December 31,
  2024 and 2023"), `years_mentioned_in_periods`, `concluded_by`,
  `auditor_advised_4_02b`, `restatement_mentioned`, `material_weakness_mentioned`.
- Item 5.02: `events[]` with `person`, `change` (`appointment`, `departure`,
  `departure_from_role`), `role`, `role_class` (CEO, CFO, CAO, GC, COO, chair,
  director, president, officer), `effective_date`, `reason_tags`,
  `no_disagreement_stated`, `higher_weight`, and the source `sentence`. Record-level
  `weight` is `higher` when any event is a departure (or departure from role) of a
  CEO, CFO, CAO (chief/principal accounting officer or controller), GC/chief legal
  officer, or director. Appointments are never higher weight. Roles at another
  organisation ("stepping down as Chief Executive Officer of Syngenta Group") are
  dropped. `compensatory_arrangement_only` marks 5.02 filings with no people events
  (plan amendments).

### Cluster rule (stated, not scored)

A `flag_cluster` record is emitted on the date of a flag when the 365 days ending on
that date (inclusive) contain flags of at least 3 distinct counted types, and no
`flag_cluster` was emitted for the company in the previous 90 days. Counted types:
late_filing_notice, auditor_change, non_reliance, material_impairment,
delisting_notice, cybersecurity_incident, periodic_report_amendment,
cover_error_correction, cover_recovery_analysis, cover_icfr_attestation_absent, and
officer_director_change only when document parsing found a higher-weight departure
(counted as `officer_departure_higher_weight`). Plain 5.02 filings are not counted,
because nearly every large company files several a year. The cluster record lists
`distinct_types`, `flag_ids` and `accessions` in the window. The same text is in
`flags.CLUSTER_RULE` and in each cluster record's `detail.rule`.

## Plan events

- `adopted` / `terminated` from Item 408(a) (10-Q Part II Item 5, 10-K Item 9B).
  `detail`: `plan_type` (`rule_10b5_1`, `non_rule_10b5_1`, `unspecified`),
  `adoption_date`, `termination_date`, `expiration_date`, `duration_days`,
  `aggregate_shares`, `method` (`xbrl` or `text`), `expiration_source`, `period`.
- `adopted` from a Form 4 footnote ("pursuant to a Rule 10b5-1 trading plan adopted
  on March 5, 2025") when no Item 408 record has the same person and date.
- `trade_under_plan`: one record per reporting owner per Form 4 whose `aff10b5One`
  box is 1 or whose transaction footnotes say the trade was under a 10b5-1 plan.
  `detail.transactions[]`, `adoption_date`, `adoption_match`
  (`stated_in_form4`, `matched_item_408`, `matched_form4_footnote`),
  `days_from_adoption`, `first_trade_after_adoption`, and `gap_under_90_days`: true
  on the first trade after an adoption when the owner is an officer or director and
  the gap is under 90 days. The rule's cooling-off for officers and directors is the
  later of 90 days or two business days after the 10-Q/10-K for the quarter of
  adoption (at most 120 days), so the marker is a prompt to read the filings, not a
  finding. The adoption record gets `first_trade_date`, `days_to_first_trade`.
- Person matching between Form 4 (`LAST FIRST MIDDLE`) and Item 408 ("First M.
  Last") uses a `last|first` key, then last name alone when it is unique among the
  company's adoptions. Trusts and other entity owners keep their own key.

### Tag names checked against the fixtures

Cover page (34 fixture 10-Ks): `dei:IcfrAuditorAttestationFlag` in 33 (missing only
in BA's FY2020 10-K, before the tag existed), `dei:DocumentFinStmtErrorCorrectionFlag`
in 26 (from FY2022 10-Ks on), `dei:DocumentFinStmtRestatementRecoveryAnalysisFlag`
in 1 (ADM FY2023, the only one with error correction checked; it is tagged only when
the error-correction box is checked), `dei:EntityFilerCategory` in 34 (spelling of
the value varies: "Large accelerated filer", "Large Accelerated Filer", "Large
Accelerated filer"). Checkbox values are read from `format` (`ixt:fixed-true` /
`ixt:fixed-false`) or, for `ixt-sec:boolballotbox`, from the glyph (☒ ☑ x true;
☐ o ¨ false).

Item 408 (105 fixture 10-K/10-Q, number of filings using each tag):
`ecd:Rule10b51ArrAdoptedFlag` 72, `ecd:Rule10b51ArrTrmntdFlag` 72,
`ecd:NonRule10b51ArrAdoptedFlag` 73, `ecd:NonRule10b51ArrTrmntdFlag` 73,
`ecd:MtrlTermsOfTrdArrTextBlock` 25, `ecd:TrdArrIndName` 22, `ecd:TrdArrIndTitle` 22,
`ecd:TrdArrSecuritiesAggAvailAmt` 22, `ecd:TrdArrAdoptionDate` 21,
`ecd:TrdArrDuration` 20, `ecd:TrdArrExpirationDate` 19, `ecd:TrdArrTerminationDate` 4,
dimensions `ecd:IndividualAxis` 22 and `ecd:TradingArrAxis` 2. Company-level flags
(no dimensions) all false means the negative statement. Filers split one
arrangement over several contexts (amount on an instant context, amounts per share
class on extra `TradingArrAxis` members, a single shared text block); the parser
attaches those to the plan context of the same individual and sums the amounts.
`ecd:TrdArrDuration` appears as a day count with `ixt-sec:durday` or as ISO `P303D`.

## Functions for the core pipeline

```python
from subsequence.flags import build_flags, flags_from_submissions, enrich_flag, cluster_flags, CLUSTER_RULE
from subsequence.plans import build_plans, parse_form4, parse_item408
from subsequence.feeds_schema import write_ndjson, ensure_schema, upsert_flags, upsert_plans, load_records

build_flags(cik, company_name, submissions, load_document=None, pages=None, parse_since=None) -> list[dict]
build_plans(cik, company_name, submissions, load_document, pages=None, since=None, stats=None) -> list[dict]
write_ndjson(records, path) -> int            # also re-exported as plans.write_ndjson
ensure_schema(conn); upsert_flags(conn, records); upsert_plans(conn, records)
```

- `submissions`: the parsed `CIK##########.json`; `pages`: parsed older pages listed
  in `filings.files` (same columnar arrays at top level). Rows are de-duplicated by
  accession.
- `load_document(accession) -> bytes | str | None`: the raw primary document (Form 4
  XML for forms 4 and 4/A, not the XSL-rendered page). Return None when it is not
  cached; that filing is skipped (flags keep their metadata-only form).
  `build_flags` asks only for NT notices, 8-Ks with 4.01/4.02/5.02 and 10-K/10-K/A.
  `build_plans` asks for every 4, 4/A, 10-Q and 10-K in the window, so pass `since`
  (a large filer has 600 to 800 Form 4s in `filings.recent`).
- SQLite tables (`feeds_schema.DDL`): `feed_flags` and `feed_plans`, primary key `id`,
  full record in `record_json`, `updated_at` changes only when the record changes.
  Table names are prefixed `feed_` to stay clear of the core store.

## Measured results over the fixtures

Run on 2026-11-28 over `/home/claude/fixtures-data`. The submissions files hold
`filings.recent` only (about 1,000 rows each). The older pages listed in
`filings.files` are not in the fixtures, so "full history" below means BA from
2019-03-15, ADM from 2020-06-08, SMCI from 2017-05-12, each to November 2026.

### Flags from submissions metadata

| Company | rows | late_filing_notice | auditor_change | non_reliance | officer_director_change | delisting_notice | periodic_report_amendment | impairment / cyber |
|---|---|---|---|---|---|---|---|---|
| BA | 1000 | 0 | 0 | 0 | 28 | 0 | 0 | 0 / 0 |
| ADM | 1001 | 2 | 0 | 1 | 19 | 0 | 4 | 0 / 0 |
| SMCI | 1001 | 13 | 3 | 1 | 31 | 14 | 3 | 0 / 0 |

### From parsed documents (only documents in the fixtures)

| Company | enriched late notices | enriched 5.02 | 5.02 higher weight | cover flags | flag_cluster |
|---|---|---|---|---|---|
| BA | 0 of 0 | 6 of 28 | 3 | 0 | 0 |
| ADM | 2 of 2 | 6 of 19 | 2 | 1 `cover_error_correction` (10-K filed 2024-03-12) | 2 (2024-03-12, 2024-11-05) |
| SMCI | 2 of 13 | 6 of 31 | 3 | 0 | 6 (2018-11-15, 2019-02-14, 2019-05-17, 2019-08-30, 2024-10-30, 2025-02-11) |

No `cover_recovery_analysis` or `cover_icfr_attestation_absent` flag fires in the
fixtures (all 33 tagged 10-Ks have the attestation box checked). The 4.01 and 4.02
parsers have no real document to run on: the fixtures hold no 8-K with those items
(SMCI's 4.01 8-Ks of 2023-03-15, 2024-10-30, 2024-11-18 and ADM's 4.02 of 2024-11-05
appear only in metadata). They are tested on synthetic text only.

Totals written: 128 flag records, 15 plan records, no duplicate ids, every record
with accession, sec.gov URL and an excerpt of at most 300 characters.

### Every fixture 8-K and NT filing

| Ticker | Filed | Accession | Parsed |
|---|---|---|---|
| BA | 2024-09-20 | 0000012927-24-000064 | departure: Theodore Colbert III, officer ("elected officer of The Boeing Company"), effective 2024-09-20; normal weight |
| BA | 2024-11-18 | 0000012927-24-000084 | appointment: Mortimer J. (Tim) Buckley, director, effective 2025-01-01 |
| BA | 2025-02-25 | 0000012927-25-000018 | departure_from_role: Stephanie F. Pope, COO, effective 2025-02-19; departure: Sabrina Soussan, director (not standing for re-election), no disagreement stated; higher |
| BA | 2025-07-03 | 0000012927-25-000050 | appointment: Jesus (Jay) Malave, CFO, effective 2025-08-15; departure_from_role: Brian J. West, CFO, effective 2025-08-15; higher |
| BA | 2025-12-03 | 0001628280-25-055122 | appointment: Bradley D. Tilden, director, effective 2025-12-03 |
| BA | 2026-08-21 | 0001628280-26-058481 | appointment: Ryan L. Shedd, SVP and Controller (CAO); departure: Michael J. Cleary, SVP and Controller, retirement, effective "2027"; higher |
| ADM | 2024-11-06 | 0001193125-24-252151 | appointment: David R. McAtee II, independent director, effective immediately |
| ADM | 2025-01-29 | 0001193125-25-015021 | appointment: Carrie Nichol, VP and Chief Accounting Officer, effective 2025-03-01; departure_from_role: Molly Strader Fruit, VP and Corporate Controller, effective 2025-03-01; higher |
| ADM | 2026-03-10 | 0001193125-26-100440 | appointment: Michael C. McMurray, independent director, effective immediately |
| ADM | 2026-05-12 | 0000007084-26-000027 | compensatory arrangement only (2020 IC Plan amendment) |
| ADM | 2026-07-23 | 0001193125-26-314103 | appointment: Jeffrey Rowe, EVP and COO, effective 2026-08-17 (his departure from Syngenta is dropped as another employer) |
| ADM | 2026-08-12 | 0001193125-26-345800 | departure: Lei Z. Schlitz, director, effective 2026-12-31, reason change_in_principal_employment, no disagreement stated; higher |
| SMCI | 2025-12-29 | 0001375365-25-000031 | departure: George Kao, SVP of Operations, retirement, effective 2025-12-31 |
| SMCI | 2026-03-20 | 0001375365-26-000011 | departure: Yih-Shyan "Wally" Liaw, director, effective 2026-03-20, tag legal_matter_mentioned, no disagreement stated; appointment: DeAnna Luna, acting Chief Compliance Officer; higher |
| SMCI | 2026-04-20 | 0001375365-26-000012 | compensatory arrangement only (2020 plan amendment) |
| SMCI | 2026-05-18 | 0001375365-26-000015 | departure: Don Clegg, SVP of Worldwide Sales, retirement, effective 2026-05-15, no disagreement stated |
| SMCI | 2026-10-08 | 0001375365-26-000023 | appointment: Shesha Krishnapura, director, effective 2026-10-09; departure: Judy Lin, director, retirement, effective 2026-10-09, no disagreement stated; higher |
| SMCI | 2026-10-15 | 0001375365-26-000024 | appointment: Mark Long, CFO, effective immediately; departure: David Weigand, CFO, effective immediately; higher |
| ADM | 2024-03-01 | 0001193125-24-054362 (NT 10-K) | period 2023-12-31; tags investigation, material_weakness; expected filing 2024-03-15, within extension stated; significant change in results: yes |
| ADM | 2024-11-12 | 0001193125-24-256030 (NT 10-Q) | period 2024-09-30; tags material_weakness, restatement_or_error_correction; no expected date stated; significant change: yes |
| SMCI | 2024-11-13 | 0001375365-24-000039 (NT 10-Q) | period 2024-09-30; tags investigation, special_committee_or_review, auditor_matter; significant change: yes |
| SMCI | 2025-02-11 | 0001375365-25-000002 (NT 10-Q) | period 2024-12-31; tags special_committee_or_review, auditor_matter, listing_exchange_mentioned; significant change: yes |

### Form 4

45 of 45 fixture Form 4s parsed (15 each for BA, ADM, SMCI; all `documentType` 4,
one reporting owner each, no 4/A in the fixtures). Transactions: 85 (M 34, A 24, F 20,
P 5, S 1, G 1); 17 with no price value (price given only as a footnote reference).
`aff10b5One` is present in all 45 and set to 1 in none. No footnote or remark
mentions a 10b5-1 plan, so 0 adoption dates and 0 `trade_under_plan` records come
from the fixtures. Multiple owners, 4/A, missing prices, plan footnotes and the
adoption-date phrase are covered by a synthetic test document
(`tests/data/feeds/form4_synthetic_plan_4a.xml`).

### Item 408 per 10-Q / 10-K (24 fixture filings per company, 2021 to 2026)

| Company | method xbrl | method text | none found | filings with arrangements | negative statement | plan records |
|---|---|---|---|---|---|---|
| BA | 14 (from 10-Q filed 2023-07-26) | 0 | 10 (all before Item 408 applied) | 0 | 14 | 0 |
| ADM | 13 (from 10-Q filed 2023-10-24) | 1 (10-Q filed 2023-07-25, untagged) | 10 (before Item 408) | 3: 2023-07-25 text 1, 2024-07-30 xbrl 3, 2026-11-03 xbrl 3 | 11 | 7 adopted |
| SMCI | 13 (from 10-Q filed 2023-11-03) | 0 | 11 (10 before Item 408, plus the FY2023 10-K filed 2023-08-28, whose Item 9B has no Item 408 statement) | 6: 2023-11-03 (1), 2025-02-25 10-K (2), 2025-05-12 (1), 2025-08-28 10-K (2), 2026-08-31 10-K (1), 2026-11-06 (1) | 7 | 8 adopted |

All 15 plan records are `adopted`; the three companies report no terminations in
the fixtures. Across the other 17 companies (33 filings) the XBRL path finds 47 arrangements,
including terminations (Kent Walker at GOOGL, Brian T. Olsavsky at AMZN, Andrew
Macdonald at UBER) and per-class amounts (GOOGL).

### Spot checks against the raw documents

Read in the raw fixture documents and matching the parsed record:

1. SMCI 8-K 0001375365-26-000024: "appointed Mark Long as Chief Financial Officer of the Company, effective immediately, at which time David Weigand ceased serving in that role."
2. BA 8-K 0000012927-25-000018: Pope "no longer held the title of Chief Operating Officer", effective February 19, 2025; Soussan "would not stand for re-election", "not due to any disagreement".
3. ADM 8-K 0001193125-26-345800: Schlitz resignation "will be effective on December 31, 2026", tendered "as a result of a voluntary material change in her principal employment".
4. BA 8-K 0001628280-26-058481: Cleary "plans to retire from the Company in 2027", "Senior Vice President and Controller"; Shedd to act as principal accounting officer.
5. SMCI 8-K 0001375365-26-000011: Liaw "resigned as a member of the Company's Board of Directors, effective March 20, 2026".
6. SMCI 8-K 0001375365-26-000023: Lin's "service on the Board will conclude on October 9, 2026" (first run missed this date; fixed by reading the follow-up sentence).
7. ADM NT 10-K 0001193125-24-054362: "expects to file the Annual Report by March 15, 2024", investigation and anticipated material weakness, Part IV "☒ Yes".
8. SMCI NT 10-Q 0001375365-24-000039: Part IV question 3 answered "x Yes ¨ No".
9. ADM 10-K 0000007084-24-000009: `dei:DocumentFinStmtErrorCorrectionFlag` `ixt:fixed-true` ☒, recovery analysis ☐.
10. ADM 10-Q 0000007084-24-000026: Luciano plan May 6, 2024, 905,920 shares, "terminates on the earlier of the close of market on May 2, 2025" (the expiry is only in the shared text block; first run returned none; fixed).
11. SMCI 10-Q 0001375365-23-000041: Fairfax, adoption August 30, 2023, end date June 28, 2024, 2,100 shares (tagged as `TrdArrTerminationDate`, treated as the scheduled end, not a termination).
12. ADM 10-Q 0000007084-23-000028 (text path): Weber, June 9, 2023, up to 11,111 shares, ends February 9, 2024.
13. BA Form 4 0001225208-26-009059: Johri, code P, 3,000 shares at 166.689, direct, 3,150 after.
14. ADM Form 4 0001225208-26-008783: McAtee, indirect ownership ("By Family Holdings, LTD").
15. SMCI submissions: 14 8-Ks with item 3.01, 13 NT 10-K/10-Q, 31 with 5.02, matching the counts above.

Errors found by the checks and fixed before these numbers: possessives ("Lin's")
made duplicate people; "re-election" matched "election" and created a false
appointment; "Senior Vice President" was classed as president; "Chief Executive
Officer of Syngenta Group" (previous employer) counted as a departure; "to replace
the unvested equity awards" was read as a succession; the NT Part III match hit the
phrase "Part III of this form" in Part II; Item 408 amounts split across share-class
contexts were lost; documents without a charset were decoded as Latin-1.

## Known weaknesses

- Older submissions pages are supported (`pages=`) but untested on real data; the
  fixtures have only `filings.recent`.
- 4.01 and 4.02 parsing is tested on synthetic text only. Firm names are found by a
  pattern ending in LLP/LLC/P.C.; a firm named without such a suffix is missed.
- 5.02 person and role extraction is sentence-level pattern matching. It handles the
  18 fixture 8-Ks but will miss or mis-assign people in long multi-person paragraphs,
  tables, or unusual phrasing ("transitioning into the role" is not read as a
  departure). It needs the company name to tell the filer from other organisations;
  a business-unit title ("CEO of Boeing Defense, Space & Security") is not classed
  as CEO. Controllers are classed as CAO. A move to another internal role from a
  CFO/CAO post counts as higher weight (`departure_from_role`).
- `reason_tags` are keyword tags; `legal_matter_mentioned` means the words appear
  near the person, nothing more.
- NT narratives: the excerpt is the first 300 characters after the boilerplate, not
  a summary. The Part II 12b-25(b) checkbox is not read.
- Item 408 text fallback reads sentences with a name, a 10b5-1 or trading-plan
  phrase and an action verb. It does not read tables (SMCI's 10-Q filed 2023-11-03 uses a
  table, handled only because it is also tagged). Company names in the sentence can
  be mistaken for people if they look like two capitalised words.
- `nonDerivativeHolding` / `derivativeHolding` rows of Form 4 are not parsed, only
  transactions. `aff10b5One` applies to the whole form, so every transaction on a
  form with the box set (including gifts) is treated as under the plan.
- The 90-day marker ignores the "two business days after the periodic report"
  branch of the cooling-off rule and the 30-day rule for other persons.
- The cluster quiet period (90 days) means a long episode yields several cluster
  records; the window and type list are in each record so readers can see why.
