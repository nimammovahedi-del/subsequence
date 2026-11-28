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

Change labels (`chg_...`), all fields optional:

| field | type | meaning |
|---|---|---|
| `tags` | list of strings | replaces the rule tags, e.g. `["government_inquiry", "settlement"]` |
| `materiality` | number 0..1 | replaces the rule score |
| `review` | `"model"` or `"human"` | |

Inquiry labels (`inq_...`), all fields optional:

| field | type | meaning |
|---|---|---|
| `title` | string | short neutral title: agency plus subject, no verdicts |
| `matter_type` | `investigation`, `subpoena`, `litigation` or `other` | |
| `agency` | string | replaces `agency_or_court`, e.g. `"DOJ; SEC"` |
| `same_matter_as` | inquiry id or null | this thread continues another (rules split one matter in two) |
| `review` | `"model"` or `"human"` | |

`status`, first and last mention, and events always come from the filings and
cannot be overridden: they are facts about which filing says what.

## Example

```
{"id": "chg_0123456789abcdef", "tags": ["government_inquiry", "amount"], "materiality": 0.8}
{"id": "inq_0123456789abcdef", "title": "SEC and DOJ inquiry: intersegment sales accounting", "matter_type": "investigation", "agency": "DOJ; SEC"}
{"id": "inq_fedcba9876543210", "same_matter_as": "inq_0123456789abcdef"}
```

Wording rules for titles: neutral and factual. Say what the filing says
("SEC subpoena: revenue recognition"), never "closed", "dropped", "cleared" or
any judgement.
