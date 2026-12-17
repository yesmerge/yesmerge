# Strips of agent blocks in the Usage tab: design

## Head

### Problem

- From 11/11 22:00 to 15/11 15:05 the tasks cost $1,456. The tab sums tokens by role, plan, phase and bucket, and shows no agent, run or wait of a task.
- Pauses of 2 minutes or more between two responses of one session add up to 145 hours: 38% a command the agent waited for, 50% a wait for the next message, 10% a background job.
- 587 sessions outside every work item cost $864. $133 was test runs in a worker's job folder, and 224 runner sessions named after a branch missed their task.
- `review_runs` holds 233 Codex reviewer runs that ended `ok`, and stores no tokens of any run.
- The tab reads only a whole week or day, and shows no words of what an agent did.

### Proposal

The Usage tab shows where the time and the dollars of each task went.

- A table gets one row per task, per session of the human, and one for the unlinked headless runs. Each row has a strip of agent blocks, as mockup version 8 draws it.
- A drag on the chart selects a period, and the tiles, the table and every split table read that period.
- A click on a row opens its strip across the window at its real height. A click on a block shows the block's transcript lines.
- Direction-check runs, test runs and branch-named sessions join their task in every table and in the process report.
- The usage import records, for each response, the input it answered, its tool calls, its subagent and its turn-end line, and for each transcript the session's title and entry point.
- `devcycle review record` stores the tokens of each Codex or Gemini reviewer run.
- Old rows get no backfill, so earlier weeks show empty pauses.

### Architecture

```mermaid
flowchart LR
  T[Claude transcripts] --> I[usage import]
  I --> UA[(usage_attributions + 4 columns)]
  I --> UC[(usage_cursors + 2 columns)]
  R[devcycle review record] --> RR[(review_runs + usage)]
  C[(challenges, failed_challenge_runs)] --> A
  UA --> A[Attribution]
  UC --> A
  RR --> A
  A --> S[usage_strips: rows, blocks, outlines, waits]
  L[tool-runs log] --> S
  S --> P[Usage page: JSON beside the panel]
  P --> J[usage_strips.js draws the table and the strips]
  J -->|click on a block| W[/api/worker-log with session and window/]
  T --> W
```

### New parts

- `dashboard/usage_strips.py`: builds "a strip of agent blocks". `usage_view` only sums tokens.
- `static/usage_strips.js`: draws the table for "A click on a block also shows the block's transcript lines". A server sort, as in the History tab, would reload the page and close the open rows.
- Four columns of `usage_attributions`: "the time its input arrived, the command it waited for, the subagent that wrote it, and the GATE line".
- Two columns of `usage_cursors`: the session's title and entry point, for "titled by the session's title". No table holds them.
- `review_runs.usage`: "a new `usage` column of `review_runs`".
- `/api/worker-log` with `session`, `agent`, `start` and `end`: "gains a session and a time window".
- `/usage` with `from` and `to`: "A period that the human drags on the chart". `week` and `day` name only whole days.
- The mockup's thresholds: a 2-minute join, "Gaps of more than 10 minutes fold", a top line at the 95th percentile, and opened strips of 150 pixels or 100 per multiple, "up to 6 multiples".

### Size

7 tasks, about 980 net source lines, two migrations, no new table or service.

### Mockup

The approved mockup, version 8: https://claude.ai/artifact/YA3RZMLFHYjwAHuREaak2C

A row's strip, task #2214 on 15/11 from 09:00:

![A row strip](2026-11-15-usage-tab-agent-strips-row.svg)

The same strip opened under its row, at its real height:

![An opened strip](2026-11-15-usage-tab-agent-strips-opened.svg)

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | The usage import stores four facts on each response row. `answered` lists the input records that the response answers: each with its kind, its time, its label and the id of the call it answers. `called` lists the response's tool calls, each with its id, its label and its background flag. `agent_id` names the subagent that wrote the response, or is NULL. `turn_end` is the response's turn-end line, or NULL. |
| S2 | The usage import stores two facts on each cursor row: the session's title and its entry point. The title is the newest `custom-title` record of the file. The entry point is the `entrypoint` of the file's records. |
| S3 | `devcycle review record` stores in `review_runs.usage` the tokens of a run of a vendor other than Claude, as `work_item_usage` counts them. A Claude run stores NULL. |
| S4 | The attribution puts a session in a task when `challenges` or `failed_challenge_runs` name the session. The task is the run's work item, or the newest work item of its direction issue's branch. |
| S5 | The attribution puts a headless session in a task when the session runs in the job folder of a session of the task. It also does so when exactly one task had a Bash call running at the time of the session's first input. |
| S6 | The attribution puts a session whose title is `backlog/<n>` in the newest work item of that branch. |
| S7 | The tab shows one row per task with a block in the range, and one row per session of the human outside every task, titled by its title. One row at the top holds the headless sessions that no rule links. |
| S8 | Each row shows issue, PR, title wrapped to four lines, outcome, start and end with the date over the time, time (total, agents, you), cost, and its strip. The table sorts by start, end, total time or total cost. A click on the sorted header reverses the sort. |
| S9 | A strip draws each block at its real start and end. The width is the time, and the height is the cost per hour on one scale for the range. The top line is the 95th percentile of the blocks' cost per hour, rounded up to 1, 2, 2.5 or 5 times a power of 10. |
| S10 | Rows of one session, one agent and one phase join into one block when less than 2 minutes lie between them and no check starts between them. A block starts at the time of the newest input record in its first response's `answered`, or at its first response when that list is empty. A subagent's rows form blocks of their own. |
| S11 | The worker's blocks are filled by phase with a black border. A reviewer is filled by its vendor. The challenger, the inventor and the judge are filled by role. A subagent, a test run and a session of the human have their own fills. |
| S12 | A Codex or Gemini run of `review_runs`, `challenges` or `failed_challenge_runs` is a block at its start and end. Its cost comes only from its own tokens: its stored `usage`, or for an older run, the tokens of its own session. A run whose tokens cannot be read is an outline labelled "cost unknown". A run that ended in a timeout, a quota stop or a skip is an outline. |
| S13 | A check or a step of the tool-runs log is an outline in the color of its kind. A command that the agent waited for is a gray outline, and a background job a dotted gray outline. A wait for the session's next message is a dashed outline. |
| S14 | The wait for a message waits for the human when `is_human_stop` takes the turn's `turn_end` line as a stop for the human. It waits for a session otherwise. |
| S15 | An empty stretch of more than 10 minutes folds, with its length inside. A block above the top line carries ×N, its cost per hour divided by the top line, when the label fits, and a chevron otherwise. Each tooltip gives times to the second. |
| S16 | A click on a row opens a strip across the window, in work time, 150 pixels tall. When a stack of blocks and outlines is taller than the top line, the strip grows by 100 pixels per multiple of the top line, up to 6 multiples. A dotted line with its dollars marks each multiple. |
| S17 | A click on a block of a Claude session or subagent fetches its transcript lines and shows them in a box that scrolls. A Codex or Gemini block shows its vendor, model, times and cost only. |
| S18 | A drag on the chart selects a period. The tiles, the table and every split table read that period. A click on the clear control ends the selection. |
| S19 | The tiles are tasks, cost of the tasks, agent time, waiting for you, other waiting, outside the tasks and median task cost. By phase shows cost and time, each with its percent, a row for the unit tests and a row for the sessions outside the tasks. |
| S20 | The table fits a window 1470 pixels wide without horizontal scroll, and scrolls inside itself in a narrower window. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `read_responses`, `_attributed`, `parse_record` (`origins/transcripts.py`) | extends `read_responses` to read the facts of S1 and S2; reuses `parse_record`'s reading of a queued command | the import already reads every line once |
| `_tool_call` (`origins/transcripts.py`) | reused as the label of a call in `called` | the transcript lines name a call the same way |
| `turn_end_line` (`domain/turn_end.py`) | reused for `turn_end` | the Stop hook and the board read a turn end through it |
| `is_human_stop` (`domain/board.py`) | reused for the kind of a wait for a message | the board decides a stop for the human through it |
| `store_transcript_read`, `_UPSERT_ATTRIBUTION` (`store/usage.py`) | extends to write the new columns | one transaction per file stays |
| `usage_cursors` | gains two columns | a session's title and entry point need a place across passes |
| `review_runs`, `record` (`cli/review.py`) | gains `usage`, written at record | the run's session is known only then |
| `VENDOR_ORIGINS[...].usage_by_model` (`cli/vendor_origins.py`) | reused for the tokens of a run, at record and for an older run at page build | `work_item_usage` already counts a run this way |
| `Attribution`, `attribution_now` (`domain/attribution.py`, `cli/usage.py`) | extends `work_item` with the rules of S4 to S6; `role` stays | one place decides who belongs to a task |
| readers of `Attribution.work_item`: `usage_view`'s sums, `Phases.phase`, `stage_e_usage` (`cli/health_process.py:240`) | unchanged code; they count the linked sessions in their task | the human agreed that these runs belong to their task |
| `JOBS_ROOT` (`origins/claude.py`), `ClaudeSession.short_id` | reused for the job-folder rule | they already name the folder and the short id |
| `usage_view`, `HistoryView`, `KeptView` | reused; `usage_view` gains an optional period | the panel's cache per week stays |
| `ItemHistory.bucket_at` (`domain/work_time.py`) | reused for the waits of the time-bucket rule | the tab's buckets stay one rule |
| `read_records` (`origins/jsonl.py`), `ToolRunLine` (`store/tool_runs.py`) | reused to read the tool-runs log | a reader of JSON lines and the line's model exist |
| `readable_tail`, `parse_tail_lines`, `worker_log`, `TRANSCRIPT_TAIL_LINES` | `readable_tail` gains an optional window and an optional subagent | the board already fetches lines on a click |
| `pollPageParts` (`static/poll.js`) | reused; the strips redraw after each swap | the panel keeps its poll |
| `usage_strips.py`, `usage_strips.js` | added | see *New parts* |

### 3. Design

#### 3.1 The facts of a response

`read_responses` reads more of each line, and keeps in order the input records since the last response and the calls of each response.

- **Input record.** An input record is a user record with a `uuid`, or an attachment of a queued command, as `parse_record` reads it.
  - Its kind is `result` when the record holds a `tool_result`, and its call id is the result's `tool_use_id`.
  - Its kind is `notification` when its text holds `<task-notification>`. Its label is the notification's `<summary>`, and its call id is its `<tool-use-id>`.
  - Its kind is `message` otherwise, with an empty label and no call id.
- **`answered`.** A response's `answered` lists, oldest first, the input records that no earlier response took, up to its own first record. A response that follows another response directly gets an empty list. The CLI can write a tool result between two records of one message, when it runs the first call while the model still writes the second. Such a result goes to the next message. A response of the model `<synthetic>`, such as an API error, takes no input record.
- **`called`.** Each `tool_use` block of the response adds its `id`, the label of `_tool_call`, and its `run_in_background` flag.
- **`agent_id`.** The record's `agentId`, which only a subagent's records carry.
- **`turn_end`.** `turn_end_line` of the response's text blocks, joined.

The CLI writes one response as several records under one message id. The upsert keeps the `answered` of the message's first record, merges `called` by call id, and keeps a `turn_end` that is not NULL. A second read of the same record leaves the row as it was.

**Split read.** A pass can read input records and stop before their response. The read then ends its cursor at the first byte of the line of the last response record before those input records, or of the first input record when no response came before. A read whose last response record called a tool ends its cursor at the first byte of that record's line too, because the call's result can come before the next record of the same message. The next pass reads those lines again, knows the message that its records continue, and gives the same `answered` as one read.

**File facts.** A read that finds a `custom-title` record writes the newest one to `usage_cursors.title`. A read that finds none keeps the stored title. The entry point keeps its first stored value. A read from byte 0 follows the same two rules.

**Failure path.** A line that does not parse makes `read_records_from` raise, as today. The pass logs the error, and the file's cursor stays, so the next pass reads the file again.

**Two runs at once.** `attribute_transcripts` runs in the runner pass and in `challenge designs`. Each file's write is one transaction, as today. A second writer of the same file waits for SQLite's write lock, and its upsert writes the same values again.

#### 3.2 The tokens of a reviewer run

`record` (`cli/review.py:502`) calls `VENDOR_ORIGINS[vendor].usage_by_model` for the run's session when the vendor is not Claude. It passes the result in `NewReviewRun.usage`. A missing or unreadable rollout or answer stores NULL, and `_no_tokens_warning` prints its line once per record, as today. A conflict on the unique key goes to `_retriage` and keeps the stored `usage`.

#### 3.3 Who belongs to a task

`Attribution.of` takes one more input, a `SessionLinks` model. It holds the session ids of the two challenges tables with their work items, the title and entry point of each session, and the Bash spans of each task session. `work_item(row)` tries, after its three rules of today:

1. The session's challenge run: its `work_item_id`, or the newest work item of the branch `backlog/<issue>` of its direction issue.
2. The session's title `backlog/<n>`: the newest work item of that branch in the row's project.
3. A headless session whose folder lies under `JOBS_ROOT/<short id>/`: the task of the session whose `short_id` equals that short id.
4. A headless session whose first input record's time lies inside the Bash spans of exactly one task.

A headless session is one with the entry point `sdk-cli`. A Bash span runs from a response that calls Bash to the input record that answers the call by its id. A background call runs to the `notification` that names its id.

**The readers.** Every reader of `work_item` counts a linked session in its task: the sums by plan, by phase and by item of `usage_view`, `Phases.phase`, and `stage_e_usage` of the process report. `role` keeps its three values. A session of rule 1 or rule 4 that holds no lease and no review run stays `human` for the by-role table. The strips name it challenger, inventor, judge or test run from `SessionLinks`.

In the span, rule 1 linked 2 sessions, rule 3 linked 154, and rule 4 linked 76. 86 headless sessions, $51, stayed outside.

#### 3.4 The rows and their blocks

`usage_strips(connection, attribution, period) -> StripsView` builds the rows and their marks.

- **Rows.** One `StripRow` per task with a block or a check in the period. One per session of the human outside every task, which is a session whose entry point is not `sdk-cli`. One for the headless sessions that no rule links.
- **Claude blocks.** The blocks of S10, from `usage_attributions`.
- **Codex and Gemini blocks.** The blocks of S12, from `review_runs` and the challenges tables. A run's cost comes only from its own tokens. A run with a stored `usage` uses it. An older run without `usage` reads the tokens of its own session through `VENDOR_ORIGINS[vendor].usage_by_model`, as section 3.2 does at record. A run whose session file is gone or unreadable draws as an outline with the label "cost unknown". The page reads these sessions only for older runs in the shown range, once per build of the week's cached view. Each read is one glob and one file read, and the release ends the older runs.
- **Outlines.** Checks and steps from the tool-runs log of the period's months, put in a task by `pr` and the item that lived at the run. Commands and background jobs from `called` and `answered`. Waits for a message from `turn_end`, with `is_human_stop`. Its `wanting` holds PR n when the turn ended with `GATE: approval #<n>` before the yes on PR n. Waits of the time-bucket rule from `ItemHistory`.

`StripsView` goes to the page as a JSON block beside the panel. `HistoryView` holds it beside `usage`, under the same cache.

**Failure path.** A line of the tool-runs log that does not parse adds a problem to `HistoryView.problems`, which the page shows above the panel. The page shows it once per page build while the line stays. The other lines still draw. A month's log that does not exist draws no checks.

#### 3.5 The page

`_usage_panel.html` gains the tiles, the controls, the legend, the table and the help panel of the mockup. `usage_strips.js` draws them from the JSON block. It ports the mockup's functions `rowsOf`, `axisOf`, `foldedScale`, `heightScale`, `stripSvg`, `bigStrip` and `table`. It redraws after each swap of `pollPageParts`. The sort, the open rows and the opened block live in the page and survive a swap. The split tables of today stay, and By phase gains the time column and the two rows of S19.

#### 3.6 The period

The drag on the chart sets `from` and `to` in the page's address, and the page fetches the panel for the period. `usage_page` passes the period to `usage_view` and `usage_strips`. A period view is computed for its request and is not cached. A period must lie inside the week or the day that `week` and `day` name. The page drops a `from` or a `to` outside that range.

**Failure path.** A fetch of the period's panel that fails keeps the panel as it is, and shows the mark that a failed poll shows.

#### 3.7 The lines of a block

`worker_log` takes the optional queries `session`, `agent`, `start` and `end`. With them, it calls `readable_tail(session, TRANSCRIPT_TAIL_LINES, window, agent)`. `readable_tail` reads the transcript of the subagent `agent` under the session's `subagents` folder when `agent` is given, and the newest copy of the session's transcript otherwise. It keeps the lines whose `at` lies in the window. The answer is `_WorkerLog`, as today. A session without a transcript answers with the error of today.

**Failure path.** When the fetch fails or answers with an error, the box of the block shows the error's text in place of the lines.

#### 3.8 Thresholds

| Threshold | Value | Data |
|---|---|---|
| join gap of a block | 2 minutes | 98% of the 28,499 tool waits of the span lasted under 2 minutes |
| fold of an empty stretch | 10 minutes | the value of the mockup that the human approved, version 8 |
| top line of the height | the 95th percentile, rounded up | the value of the approved mockup; on 15/11 it gave $50 per hour |
| an opened strip | 150 pixels, or 100 pixels per multiple up to 6 | the approved mockup; 6 multiples keep an opened strip at 600 pixels or less |

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 The facts of a response | 150 | migration `0033` |
| T2 The tokens of a reviewer run | 40 | migration `0035` |
| T3 Who belongs to a task | 140 | |
| T4 The rows and their blocks | 390 | `dashboard/usage_strips.py` |
| T5 The page | 90 | `static/usage_strips.js` |
| T6 The period | 80 | |
| T7 The lines of a block | 50 | |

### 5. Terms

- the span: from 11/11 22:00 to 15/11 15:05, the time of every measured number of this design spec.
- block: one rectangle of a strip, the tokens of one session of one agent between two moments.
- outline: a rectangle of a strip without tokens, such as a check, a command or a wait.
- empty stretch: a time of a strip that no block, no check, no command and no background job covers. A wait for a message lies in an empty stretch.
- input record: the record that a response answers: a tool result, a notification or a message.
- Bash span: the time from a response that calls Bash to the input record that answers the call by its id.
