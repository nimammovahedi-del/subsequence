# Batch model labels

Subsequence runs rules only. Model labelling happens offline, in batch, by a
Claude session that reads a review queue and writes JSON Lines files into this
directory. The pipeline merges every `labels/*.jsonl` over the rule output on
each build (`subsequence.labels.apply_labels`, called at the end of `build`).
Anything without a label stays `review: "rules"`.

## Getting a queue

```
python -m subsequence review-queue --limit 200 --out work/queue.jsonl
```

Each queue line is one change (`record_type: "change"`) or one inquiry thread
(`record_type: "inquiry"`) still at `review: "rules"`, highest priority first
(rule materiality for changes; low rule confidence first for inquiries). It
carries the rule output, the text, the sec.gov URL and `fields_to_label`.

## Review packets (for inquiry threads)

```
python -m subsequence review-packets --out work/packets
python -m subsequence run-all ... --review-out work/packets     # same, after a run
```

One file per company, `work/packets/<cik>.json`, for every company with a
thread still at `review: "rules"`. A packet is enough to label the company's
threads without opening any other source:

- `threads`: every thread of the company (id, title, agency, first and last
  date, status, review), to spot duplicates to join with `same_matter_as`.
- `inquiries`: each unreviewed thread with the rule output (id, title,
  matter_type, agency_or_court, status, confidence, first and last mention
  with form, date and sec.gov URL) and `mentions`: the full paragraph text of
  the first mention, of every mention whose text changed, and of the last
  mention, each with its section heading and sub-heading. `matter_text` is
  set when the thread is only part of the paragraph.
- For a thread at `not_in_latest`: `next_comparable_filing` (the first later
  filing of a form that carried the matter, with accession, form, date and
  URL) and its 5 legal-proceedings or contingencies paragraphs most similar to
  the last mention, with `similarity` 0..1 (0.5 token-set ratio + 0.25
  character ratio + 0.25 keyword overlap). Use them to set `absence_note`.
- `instructions`: the fields below and their allowed values.

Paragraph text is cut at 6,000 characters with a marker
`[TRUNCATED: n of m characters shown]`; if a packet would exceed 400 KB the
cap is lowered, then some middle "modified" mentions are left out
(`modified_mentions_omitted` says how many). Packets are deterministic.

## File format

- One JSON object per line, UTF-8. Blank lines and lines starting with `//`
  are ignored.
- Files are applied in file-name order, lines in file order. A later record
  for the same id overrides earlier values field by field. Name files so they
  sort by time, for example `2026-11-28-batch-01.jsonl`.
- `id` is required: a change id (`chg_` + 16 hex) or an inquiry id
  (`inq_` + 16 hex), exactly as exported. Ids are stable hashes of natural
  keys, so a rebuild keeps them. Labels for ids that no longer exist are
  ignored.
- `review` defaults to `"model"`. Use `"human"` for a person's correction.
- `note` (optional, any record) is free text for the reviewer's reasoning. It
  is never published.
- Labels are validated before any is applied: an unknown field, a bad value
  or a `status` field stops the build with the file and line.
- Labels are applied on top of the rule output from scratch on every build,
  so deleting a label line undoes it.

Change labels (`chg_...`), all fields optional:

| field | type | meaning |
|---|---|---|
| `tags` | list of strings | replaces the rule tags, e.g. `["government_inquiry", "settlement"]` |
| `materiality` | number 0..1 | replaces the rule score |
| `review` | `"model"` or `"human"` | |

Inquiry labels (`inq_...`), all fields optional:

| field | type | meaning |
|---|---|---|
| `drop` | `true` or `false` | not a specific government inquiry (routine or generic text). The thread is left out of every export, the company bundle and went-quiet |
| `title` | string | short neutral title: agency plus subject, no verdicts |
| `matter_type` | `investigation`, `subpoena`, `litigation` or `other` | |
| `agency` | string | replaces `agency_or_court`, e.g. `"DOJ; SEC"` |
| `same_matter_as` | inquiry id or null | this thread is the same matter as that one (rules split one matter in two) |
| `absence_note` | `absent`, `reworded_still_present`, `merged_into_other_paragraph`, `outcome_stated_elsewhere` or null | why the matter is not found in the next comparable filing (threads at `not_in_latest`) |
| `absence_evidence` | string, at most 500 characters | short quote from the next filing that supports `absence_note` |
| `review` | `"model"` or `"human"` | |

**Merging.** `same_matter_as` is followed to the end of the chain (A to B to
C means all three are C). The group is published as one thread with the id of
the thread at the end of the chain, the union of all mentions, the earliest
first mention, the latest last mention, and status recomputed from the
filings. That thread's labels give the title, matter type and review; the
agency is its labelled agency, otherwise the union of the members' agencies.
`merged_from` in the export lists the other ids. Pointers to unknown ids or to
another company are ignored; a chain that runs into a cycle merges nothing.
`drop` on the end thread drops the whole group; on another member it removes
only that member's mentions.

**Absence notes.** Only for threads whose status is `not_in_latest`; if later
filings mention the matter again the note is ignored.

| `absence_note` | meaning | effect |
|---|---|---|
| `absent` | no paragraph of the next filing describes the matter | stays in went-quiet |
| `reworded_still_present` | the next filing describes it in new words | status stays `not_in_latest`, left out of went-quiet. If the reworded text formed its own thread, prefer `same_matter_as` |
| `merged_into_other_paragraph` | it is now a clause inside a broader paragraph | as above |
| `outcome_stated_elsewhere` | the next filing states the outcome | exported with status `outcome_stated`; `absence_evidence` becomes the outcome text |

`status`, first and last mention, and events always come from the filings and
cannot be labelled: they are facts about which filing says what. A label with
a `status` field is rejected.

## Example

```
{"id": "chg_0123456789abcdef", "tags": ["government_inquiry", "amount"], "materiality": 0.8}
{"id": "inq_0123456789abcdef", "title": "SEC and DOJ inquiry: intersegment sales accounting", "matter_type": "investigation", "agency": "DOJ; SEC"}
{"id": "inq_fedcba9876543210", "same_matter_as": "inq_0123456789abcdef"}
{"id": "inq_00112233445566aa", "drop": true, "note": "routine 'from time to time' paragraph"}
{"id": "inq_00112233445566bb", "absence_note": "outcome_stated_elsewhere", "absence_evidence": "In October 2026 the SEC informed the Company that it had concluded its investigation."}
```

Wording rules for titles: neutral and factual. Say what the filing says
("SEC subpoena: revenue recognition"), never "closed", "dropped", "cleared" or
any judgement.
