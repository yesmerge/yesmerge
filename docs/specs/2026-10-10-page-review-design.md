# The page review — design spec

The human reads the proposal page `docs/proposals/2026-10-10-page-review.html`. This spec carries
the same design at the level the implementer needs. A difference between the page and this spec is
a defect of this spec.

## Terms

- **Proposal page**, or **page**: the one HTML page that the human reads instead of the design
  spec.
- **Proposal gate**: the stop of stage B1 where the human approves the page before any design spec
  is written.
- **Spec PR**: the one PR that carries the page, the design spec and the plan.
- **Stage**: a stage of the development cycle. Stage B1 is the page, stage B2 the design spec and
  the plan, stage D the end-to-end check, and stage E the independent review.
- **Reviewer**: a fresh headless session of Claude or of Codex that reads a PR, posts findings and
  edits nothing. **Arm**: one reviewer of one review.
- **Round**: one review of a PR in stage E, with its number. Round 1 runs two reviewers. Round 2
  runs one reviewer, the later reviewer.
- **Later reviewer**: the one reviewer that `devcycle review later-reviewer` prints for a round
  after round 1.
- **Page review**: the review of the page alone, before the proposal gate. **Reading**: one review
  of the page within the page review. The first reading runs two reviewers. The second reading runs
  the later reviewer.
- **Run**: one arm's review of one head, a row of the table `review_runs`.
- **Serious finding**: a finding that passed the three gates of the skill `clean-code-review`, that
  the agent fixed, and that scores 7 or higher on the rubric of the skill `independent-review`.
- **Escalation-class finding**: a finding that the skill `clean-code-review` defines under
  *Escalate*.
- **Signal second-review**: the event that `devcycle review record` raises when a serious finding
  of round 2 lands on a line that changed after the head of round 1.
- **Challenger**: the fresh headless session that answers a signal with "keep" or "change".
- **Stop hook**: `devcycle hook stop --gate-checks`, which runs at each turn end of an agent and
  can refuse the turn end once per turn.
- **Gate line**: the last line of a turn, which names why the agent stops.
- **Decision brief**: the message that the agent writes when it stops for the human to choose.
- **Work item**: devcycle's record of one branch and its PR, a row of the table `work_items`.

## 1. Problem

No reviewer reads a proposal page before the human reads the page at the proposal gate. The human
approved 5 pages since 2026-10-02. Review later changed 46 statements of those pages: 7, 8, 15, 13
and 3. The escape-line page reached the human with a rule that would have caught about 9 of 90 past
bug-fix PRs, and the page did not say so.

PR 467 ran round 1 of stage E over the page alone and round 2 over the design spec and the plan.
Round 1 of PR 467 found three faults in that order.

1. The signal second-review counts every line that changed after the head of round 1 as a fix of
   round 1. The design spec and the plan arrive after that head.
2. Round 2 runs one reviewer, so the design spec and the plan lose their second reviewer.
3. Stage E starts only after stage D has passed, and a page has no stage D.

## 2. Requirements

| Id | Requirement |
|---|---|
| P1 | The page review runs two reviewers, Claude and Codex, as round 1 of a spec PR does today. |
| P2 | The page review belongs to stage B1. The page review needs no stage-D record and counts as no cycle of stage E. |
| P3 | An escalation-class finding of the page review becomes a question for the human on the page. No challenger runs for the finding. |
| P4 | A fix of the page review gets no entry in the page's section *Changes after review*. |
| P5 | When the agent fixed a serious finding of the first reading, the later reviewer reads the fixed page once more before the proposal gate. When the second reading holds a serious finding too, the agent fixes the finding and runs no third reading. The decision brief then names each such finding and its fix. |
| P6 | The decision brief at the proposal gate gives four counts of the findings of the page review: posted, fixed, not fixed with a reason on the PR, and turned into questions. |
| P7 | devcycle records the page review in its database, apart from the rounds of stage E. |
| P8 | The Stop hook refuses a turn end at the proposal gate when the branch adds a page and no design spec, and devcycle holds no recorded page review by the Claude reviewer for the branch. |

Size forecast: about 170 source lines, 1 new module, which is the migration, no new table, 1 new
column, no new service, and 2 new concepts, which are the page review and the reading.

## 3. Design

A run of the page review is a run like any other, marked by a new column. The marker keeps the
runs of the page review out of every reader that reads the rounds of stage E. The page review
numbers its readings 1 and 2, so the model schedule, the launch and the transcript of today serve
both readings unchanged.

### 3.1 The order of steps on a spec PR

1. The agent writes the page and opens the spec PR as a draft that holds the page alone.
2. The agent runs the first reading: two arms, started together, over the page alone.
3. The agent triages each finding by the skill `clean-code-review`, fixes the page, replies on
   each thread, and records both runs.
4. When the first reading holds a serious finding, the agent runs the second reading and triages,
   fixes and records the same way.
5. The agent stops at the proposal gate.
6. After the human's approval the agent pushes the design spec and the plan to the same PR.
7. Stage E runs as today: round 1 with two arms over the three documents, and round 2 by today's
   cycle policy.

### 3.2 The marker of a page-review run

- Migration `0014_page_review_runs.sql` adds the column `page` to the table `review_runs`. The
  column is an integer that is 0 or 1, is never null, and defaults to 0. The migration is one
  `ALTER TABLE` statement. The migration changes no stored row, and every stored row reads as a run
  of stage E.
- The models of a run in `src/devcycle/models/reviews.py` gain the field `page`, a boolean that is
  false when a record leaves the field out.
- The JSON that `devcycle review record` takes gains the optional key `page` in its `run` object.
- A finding of a page-review run that became a question for the human carries the
  `fix_disposition` `escalated`. In a page-review run the value means that the human answers the
  finding at the proposal gate. The table `review_findings` and its checks stay as they are.
- The four counts of P6 come from the findings of the page-review runs of the work item. Posted
  is every finding. Fixed is a finding with the disposition `as-proposed`, `adapted` or
  `replaced`. Not fixed is a finding that failed a gate. Turned into a question is a finding with
  the disposition `escalated`. A finding that both vendors posted counts once, by its
  `dedup_key`.
- The unique key of `review_runs` stays as it is. A reading and a round of one work item never
  share a head, because the commit that adds the design spec lies between them.

### 3.3 The readers of `review_runs`

Each reader below reads the runs of stage E only, unless the caller asks for the page review.

| Reader | Where | Change |
|---|---|---|
| The signal second-review | `second_review_findings` and `first_round_head` in `src/devcycle/domain/direction.py` | skip a run whose `page` is true |
| The count of rounds on the dashboard | `review_summary` in `src/devcycle/store/reviews.py` | count the review numbers of stage-E runs only |
| The clean review of a head and the newest head per vendor | both queries of `review_status` | read the runs of the asked kind. The board asks for stage E |
| The escalated findings | `escalations_of` in `src/devcycle/store/reviews.py`, and the findings that `events_of_signal` in `src/devcycle/cli/direction_events.py` hands to the signals | skip a finding of a page-review run |
| The prior round of a transcript | `has_review_number` and `comment_urls` | read the runs of the asked kind |
| The benchmark | `_PAIRED_HEADS` and `paired_findings` | read the runs of the asked kind |
| The start of the review phase of the usage pacing | `first_review_at` of `every_item_times` in `src/devcycle/store/work.py` | read the runs of stage E only |

An escalated finding of a page-review run therefore raises no signal, starts no challenger and
fails no check of the merge gate.

### 3.4 The commands

- `devcycle review launch` gains the flag `--page`. With the flag, the launch folder is
  `pr-<n>-page-review-<k>`, and the arm of reading 1 is the arm of round 1 of a spec PR, so the
  Codex arm runs the strong Codex model without `--spec-pr`. The arm of reading 2 is the later
  reviewer's arm, as for round 2. The file `<vendor>_launch.json` gains the key `page`.
- `devcycle review launch --page` refuses a review number above 2.
- `devcycle review transcript`, `devcycle review status` and `devcycle review report` gain the
  flag `--page`. With the flag, each command reads the runs of the page review. Without the flag,
  each command reads the runs of stage E, as today.
- `devcycle review record` takes the kind of the run from the key `page` of the JSON file.

### 3.5 The Stop hook

The Stop hook gains one refusal, with the reason "the proposal gate without a page review".

- The refusal applies when all four facts hold. The gate line is `GATE: decision`. The branch of
  the session adds a file under `[project] proposals_dir` against the default branch. The branch
  adds no file under `[project] specs_dir`. The work item of the branch holds no page-review run
  of the vendor `claude` with the status `ok`.
- A branch without a work item, or a work item without a PR, meets the fourth fact.
- The refusal applies in the modes `advisory` and `blocking`, like the refusal of a gate line
  without a brief. The mode `off` runs no check.
- The hook refuses a turn end once per turn. A turn that ends again after the refusal passes, and
  the hook logs the verdict `would-block` with the reason.
- The text of the refusal tells the agent to open the draft PR, to run the page review as stage B1
  of the development-cycle standard says, and then to end the turn at the proposal gate.
- The verdict lives in `stop_verdict` of `src/devcycle/domain/gates.py`, which takes the fact as
  one more argument. `src/devcycle/hooks/gate_checks.py` reads the fact from git and from the
  database inside `logged_failure`. A read that fails logs the failure and refuses nothing.
- The hook reads the added files with one git call, within the hook's read timeout.

### 3.6 The process documents

- **`src/devcycle/standards/cycle-standards.md`, stage B1.** B1 gains the steps 1 to 4 of section
  3.1 before the proposal gate, and names the skill `independent-review` for how to run them. B1
  says that the page review is no cycle of stage E and needs no stage-D record. Stage B2 pushes
  the design spec and the plan to the PR of B1 and opens no second PR.
- **`src/devcycle/skills/independent-review/SKILL.md`.** A new section, *The page review*, says how
  to run the two readings: the flag `--page`, the prompt of round 1 with the page as the one file
  under review, the prompt of round 2 for the second reading, the key `page` of the record, and
  the rules P3, P4 and P5. The section says that the Claude arm of the first reading must succeed
  before the proposal gate, as *Cycle policy* says for round 1.
- **`src/devcycle/skills/writing-design-specs/SKILL.md`.** In the page review, a reviewer checks
  the page against every row that a reviewer checks a page against, except *Page and spec
  disagree* and *Change report incomplete*.
- **`src/devcycle/skills/decision-brief/SKILL.md`.** The brief at the proposal gate carries one
  line with the four counts of P6, from a query that the skill gives, by the rules of section
  3.2. The brief names each serious
  finding of the second reading with its fix, as P5 says. The query of the part *Review numbers*
  reads the runs of stage E only.

## 4. The tasks and their order

| Task | Builds | Order |
|---|---|---|
| T1 | sections 3.2, 3.3 and 3.4 | first |
| T2 | section 3.5 | starts after T1 merged |
| T3 | section 3.6 | merges after T1 and T2 |

T1 is the thin slice from the launch to the stored run. T1 carries the migration, so T1 is tier
human. T3 changes process documents, so T3 is tier human. T2 is tier auto.

## 5. Decisions

- **Two reviewers in the first reading.** The human chose two reviewers over one. Two vendors miss
  different faults. The cost is two reviewer runs on each spec PR, of about 2 to 26 minutes each.
- **A recorded page review.** The human chose the record over findings on GitHub alone. The record
  gives the counts of P6 and the fact that the Stop hook checks. The cost is one migration.
- **The human answers an escalation-class finding.** The human chose the question on the page over
  the challenger. The proposal gate is the next step, and the human reads the page there.
- **The Stop hook forces the page review.** The human chose the check over no check. The cost is
  about 50 source lines and one git call at each turn end that declares a decision.
- **A marker column, not a review number 0.** The check of `review_runs` refuses a number below 1,
  so the number 0 needs a rebuild of a table that two other tables reference. The number 0 also
  gives the second reading no number of its own. The column needs one `ALTER TABLE` statement and
  lets both readings reuse the schedule of rounds 1 and 2. The cost is that each reader of section
  3.3 must name the kind of run it reads.
- **The disposition `escalated` for a question.** The value already means that someone other than
  the agent decides the fix. A new value would need a rebuild of the table `review_findings`. The
  cost is that each reader of escalated findings must skip the page-review runs.
- **A second reading by the rule of the second cycle.** The rule of *Cycle policy* for a second
  cycle already says when a fix needs another reader. The page review uses the same rule and the
  same later reviewer.
- **No third reading.** The human reads the page next. The decision brief names the serious
  findings of the second reading, so the human judges those fixes.
- **The refusal in both modes of the Stop hook.** The check protects what the human reads, like
  the refusal of a gate line without a brief.
- **No gate check at the merge.** A check at the merge acts after the human read the page.

## 6. Risks

- An agent ends the turn a second time against the refusal, and the human reads an unreviewed
  page. The stop log holds the verdict `would-block` with the reason, and the decision brief shows
  no counts.
- A reader of `review_runs` that a later PR adds forgets the marker and mixes the page review into
  the rounds. A test of T1 records a page-review run and a round-1 run on one work item and reads
  every reader of section 3.3.
- A branch that adds a page for another purpose than a proposal gate meets the facts of section
  3.5 when it ends a turn with `GATE: decision`. The agent then ends the turn again, and the turn
  passes.
- The second reading runs the reviewer that devcycle picks from the Codex usage, so some pages get
  a second reading by Claude alone.

## 7. Out of scope

- A page review of a page that the human already approved.
- A rewrite of the six pages under `docs/proposals`.
- A change to the prompts of the reviewers.
- A check in the merge gate that a spec PR holds a page review.
