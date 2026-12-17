# Strips of agent blocks in the Usage tab: plan

## Design spec

`docs/specs/2026-11-15-usage-tab-agent-strips-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 The facts of a response | 3.1, *The facts of a response*; S1, S2 | the columns `answered`, `called`, `agent_id` and `turn_end` of `usage_attributions`, the columns `title` and `entrypoint` of `usage_cursors`, and their fields on `UsageAttribution` and the cursor model | nothing |
| T2 The tokens of a reviewer run | 3.2, *The tokens of a reviewer run*; S3 | the column `usage` of `review_runs`, and `usage` on `ReviewRun` | migration `0033` of T1, so that `0035` applies after it and after `0034` of #2288 |
| T3 Who belongs to a task | 3.3, *Who belongs to a task*; S4, S5, S6 | `SessionLinks`, the four new rules of `Attribution.work_item`, and the Bash spans of a session | the columns of T1 |
| T4 The rows and their blocks | 3.4, *The rows and their blocks*; S7, S9 to S15 | `usage_strips(connection, attribution, period) -> StripsView`, held in `HistoryView`, and its JSON block on the page | the columns of T1 and T2, `SessionLinks` and the rules of T3 |
| T5 The page | 3.5, *The page*; S8, S11, S15, S16, S19, S20 | `usage_strips.js` with the table, the strips, the sort, the opened row and the legend | the JSON block of T4 |
| T6 The period | 3.6, *The period*; S18 | the drag on the chart, the queries `from` and `to` of `/usage`, and `usage_view` and `usage_strips` for a period | the page of T5, `usage_strips` of T4 |
| T7 The lines of a block | 3.7, *The lines of a block*; S17 | the queries `session`, `agent`, `start` and `end` of `/api/worker-log`, the window and the subagent of `readable_tail`, and the click on a block | the page of T5 |

## Tasks

```yaml
name: usage-tab-agent-strips
tasks:
  - id: T1
    title: Record the answered input, the tool calls, the subagent and the turn-end line of each response in the usage import
    start_after: []
    forecast: 150
  - id: T2
    title: Store the tokens of each Codex or Gemini reviewer run in review_runs
    start_after: [T1]
    forecast: 40
  - id: T3
    title: Put runs of the direction check, test runs and branch-named sessions in their task
    start_after: [T1]
    forecast: 140
  - id: T4
    title: Build the rows, blocks, outlines and waits of the Usage tab strips
    start_after: [T1, T2, T3]
    forecast: 390
  - id: T5
    title: Draw the table of strips in the Usage tab, as the approved mockup shows
    start_after: [T4]
    forecast: 90
  - id: T6
    title: Select a period by a drag on the Usage chart, and filter the tiles, the strips and the split tables to it
    start_after: [T5]
    forecast: 80
  - id: T7
    title: Show the transcript lines of a block on a click in the Usage tab
    start_after: [T5]
    forecast: 50
```

## Task 1

1. Add the migration `src/devcycle/store/migrations/0033_response_facts.sql`, with a first comment line that names issue #2354.
   - It adds to `usage_attributions` the JSON columns `answered` and `called`, and the text columns `agent_id` and `turn_end`. Each column may be NULL.
   - It adds to `usage_cursors` the text columns `title` and `entrypoint`. Each column may be NULL.
   - Give each JSON column a `CHECK (json_valid(...))`, as `0031` does.
2. Add the fields to `UsageAttribution` (`models/usage.py`) and to the model of a cursor row.
   - `answered` is a list of a model with `kind`, `at`, `label` and `call_id`. Its kind is `result`, `notification` or `message`.
   - `called` is a list of a model with `id`, `label` and `background`.
   - `agent_id` and `turn_end` are optional text.
   - Add the title and the entry point of the file to `TranscriptRead`.
3. In `origins/transcripts.py`, read the facts of section 3.1, *The facts of a response*, in `read_responses`. Read a queued command through `parse_record`'s attachment model. Label a call with `_tool_call`, and read `turn_end` with `turn_end_line`. End the read's offset at the first byte of the first input record that no response follows, as the paragraph **Split read.** says.
4. In `store/usage.py`, write the new columns in `_UPSERT_ATTRIBUTION`. Keep the `answered` of the message's first record, merge `called` by call id, and keep a `turn_end` that is not NULL. In `store_transcript_read`, write `title` only when the read found one, and write `entrypoint` only when the row holds none.
5. Add tests:
   - `tests/test_transcripts.py`: one parametrized test of the three input kinds, with a queued command; a test of `called` with a background call; a test of `agent_id` from a subagent record; a test of `turn_end`; a test of a response that answers a tool result, a queued message and a notification; and a test that splits a recorded transcript at each complete line and gets the same `answered` as one read.
   - `tests/test_attribution.py`: a test of the upsert that merges two records of one message id, and reads one record twice.
   - `tests/test_migrations.py`: the upgrade from 32 to 33.
   - `tests/test_schema.py`: the new fields of the models.
6. Run `uv run pytest tests/test_transcripts.py tests/test_attribution.py tests/test_migrations.py tests/test_schema.py`. Then run `devcycle usage attribute` against a copy of the database, and check with `devcycle sql --readonly` that new rows carry `answered` and `called`.
