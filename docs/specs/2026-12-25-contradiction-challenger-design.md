# The challenger settles a contradiction between two PRs

## Head

### Problem

A contradiction is a PR of another session, open or merged, that makes the opposite choice on a
decision of this PR. Nothing settles a contradiction today:

- At `[tiers.human] contradictions = "human"`, the default, the human picks a choice without a
  recommendation, and nothing aligns the other PR.
- At `auto`, the PR that merges last wins.

The database holds 5 demotions on `contradiction`, from 2026-09-22 to 2026-12-24. All 5 contradicted
a merged PR, such as #385 against #94, and waited for the human.

### Proposal

A challenger run reads both PRs and settles the contradiction.

- The agent runs `yesmerge challenge pr <pr> --signal contradiction --other <the other PR> --reason
  "<the decision and the two choices>"`, in place of `yesmerge tier demote --trigger contradiction`.
- At `keep this choice`, the agent files one backlog issue that aligns the other PR's code. For a
  merged other PR, the agent files the issue only when the verdict names a place that still holds
  the other choice.
- At `take the other choice`, the agent changes this PR to the other PR's choice.
- At `ask the human`, the PR moves to tier human on item 9, "a disagreement between two sources
  that survives verification", and the agent writes a decision brief. Two failed runs also move
  the PR there.
- The switch keeps its job. At `human`, every answer stops the PR, with the settlement. At `auto`,
  only `ask the human` does.

### Architecture

```mermaid
flowchart LR
    agent[the agent] -->|--signal contradiction --other| command[yesmerge challenge pr]
    command -->|both PRs: body, state, diff| github[(GitHub)]
    command -->|material| challenger[the challenger run]
    challenger -->|report and answer| command
    command -->|answer row| database[(the database)]
    command -->|report comment| github
    command -->|tier move by answer and switch| tier[yesmerge tier move]
    command -->|printed row| agent
```

### New parts

- **The signal `contradiction`**: "`yesmerge challenge pr` gets a new signal, `contradiction`".
  It starts the challenger on two PRs. The closest part, the signal `failed-fixes`, reads one PR.
- **The flag `--other <pr>`**: it names the other PR, as the challenger "reads both PRs". The
  closest part is `--finding`, which names a finding.

### Size

Two tasks, about 125 net source lines, and no new table or service.

### Examples

A call at `keep this choice`, at `contradictions = "auto"`:

```text
$ yesmerge challenge pr 385 --signal contradiction --other 94 \
    --reason "#94 makes every review round wait for the evidence at the head; this PR lets round 2 start without it"
the challenger claude-opus-5-5, 3 minutes: keep this choice, answer 1204
PR #385 keeps its tier: `[tiers.human] contradictions` is at `auto`. Write the contradiction and your choice under **Decisions I made** in the PR body.
Invoke the `direction-check` skill, and act on the row `keep this choice` of *Act on the printed answer*.
```

The same call at `ask the human`:

```text
the challenger claude-opus-5-5, 4 minutes: ask the human, answer 1205
PR #385: tier:auto -> tier:human, list-item
the gate's check approval wants a yes that the human says after this answer
Invoke the `direction-check` skill, and act on the row `ask the human` of *Act on the printed answer*.
```

### Questions

1. Does the new signal replace `yesmerge tier demote --trigger contradiction`? I recommend yes, with
   a refusal that prints the new command. Very likely.
2. At which value of the switch does the challenger run? I recommend both values. Likely.
3. At `keep this choice`, when the other PR has merged, what does the agent file? I recommend one
   backlog issue with `--after <this PR> <the other PR>`, only when the verdict names a place that
   still holds the other choice. Likely.

### Changed since we agreed

- **Proposal**: we agreed on the answers keep, change and human. The head names them `keep this
  choice`, `take the other choice` and `ask the human`, because `change` stops the PR for the human
  at every other signal. Section 3.3, *The answers*, gives the reason.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `yesmerge challenge pr <pr> --signal contradiction --other <n> --reason "<text>"` starts the challenger on PR `<pr>` and PR `<n>` of the same repository. |
| S2 | The command refuses `--other` at any other signal, and refuses the signal `contradiction` without `--other` or without `--reason`. |
| S3 | The command refuses `--other` when it names `<pr>` itself, or a number that is no PR of the repository. |
| S4 | The challenger's material holds the title and the body of `<pr>`, and the other PR's title, body, state, merge time and diff, besides the material of `<pr>`. |
| S5 | The challenger's `ANSWER:` line is `keep this choice`, `take the other choice` or `ask the human`. The command refuses every other answer, so that the retry asks again. |
| S6 | The command stores `keep this choice` as `keep`, `take the other choice` as `change-rewrite` and `ask the human` as `change`. The answer row holds no event key, as at `failed-fixes`. |
| S7 | At `ask the human`, the command moves a tier-auto PR to tier human with the trigger `list-item`, on item 9, at both values of the switch. |
| S8 | At `keep this choice` and `take the other choice`, the command moves a tier-auto PR with the trigger `contradiction`. The switch then keeps the tier at `auto`, and moves it at `human`. |
| S9 | When the runs fail as `two runs of the challenger failed:` says, the command moves a tier-auto PR to tier human with the trigger `challenge`. When every run exits with an error, as `every run of the challenger exited with an error:` says, the command keeps the tier. Both cases act as at every other signal. |
| S10 | `yesmerge tier demote --trigger contradiction` refuses, and prints the `yesmerge challenge pr` command with `--other`. The refusal stands in the command's entry, before `tier.move`, so that the call of `tier.move` by `yesmerge challenge pr` with the trigger `contradiction` still works. |
| S11 | The skill `direction-check` gives one row for each of the three answers, and a paragraph of the cycle standard of its own sends the agent to the new command at either tier. The test of the printed rows in `tests/test_challenge.py` covers the three answers of the signal `contradiction`. |
| S12 | The signal paragraph tells the challenger to follow a settlement that `other.md` already records under **Decisions I made**, unless the material shows that the settlement is wrong. |
| S13 | The agent runs the command on a PR at either tier. On a tier-human PR, the command moves no tier at any answer, and prints that the PR is at tier human already, as `_to_human` does. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `PullRequestSignal` of `src/yesmerge/models/challenges.py` | adds `contradiction` | the signal of S1 |
| `PullRequestChallenge` and `challenged_signal` | add the field `other` and the rules of S2 | the flag of S1 |
| the `--other` flag of the parser of `yesmerge challenge pr` | adds | S1 |
| `write_material` of `src/yesmerge/cli/challenge.py` | adds `pull_request.md`, `other.md` and `other.patch` at the signal `contradiction` | S4 |
| `challenger/signals/contradiction.md` | adds the signal paragraph | S5, S12 |
| `read_answer`, `answer_words`, `ANSWER_OF_TEXT` of `src/yesmerge/domain/direction.py` | add the texts of the signal, as the small-change check maps `small` and `not small` | S5, S6 without a migration |
| `answer_reason_words` of `src/yesmerge/domain/tiers.py` | quotes item 9 at `ask the human` | S7, so that the gate's tier check names the item |
| `TRIGGER_OF_SIGNAL` | maps `contradiction` to `challenge` | S9 |
| `events_of_signal` of `src/yesmerge/cli/direction_events.py` | returns no event at `contradiction`, as at `failed-fixes` | `yesmerge complexity checkpoint` and `yesmerge review record` read every signal of `PullRequestSignal` |
| `_case` and `pull_request_prompt` of `src/yesmerge/cli/challenge.py` | read no event at `contradiction`; the prompt calls the reason the decision and the two choices, in place of the failure | S1 |
| `next_step` of `src/yesmerge/cli/challenge.py` | sends the agent to the skill's row of `answer_words` at every answer of the signal `contradiction`, `keep` included | S11: today `keep` prints the generic step, which never reaches the row of section 3.4 |
| `tier.move` and its kept path | reused for S8; the kept note names no command, since `yesmerge challenge pr` calls it too | the switch keeps its one reader |
| the entry of `yesmerge tier demote`, before `tier.move` | refuses the trigger `contradiction`; the help of the command says so | S10 |
| the `direction-check` skill, the cycle standard, `docs/manual.md` | change | S11 |

### 3. Design

#### 3.1 The call

The agent finds a contradiction by itself, as today. The agent runs the command from the worktree of
its PR. `--reason` names the decision and the two choices in one line, such as "#94 makes every
review round wait for the evidence at the head; this PR lets round 2 start without it".

The signal has no event, as `failed-fixes` has none. So `events_of_signal` returns no event at
this signal, and the gate's checks stay as they are. The answer row holds no event key, so the
unique index `challenges_one_answer_per_event` lets the agent call the command again on the same
other PR, such as on a second decision.

`--other` takes a number of the PR's own repository. All 5 recorded contradictions lay in one
repository. For a PR of another repository, the agent writes the contradiction under **Decisions I
made**. The refusal of S10 says so.

#### 3.2 The material

`write_material` writes three more files at the signal `contradiction`:

- `pull_request.md`: the title and the body of `<pr>`. On a branch `backlog/<n>`, `requirement.md`
  holds the issues in place of the PR body, and the PR body can hold the choice under **Decisions I
  made**.
- `other.md`: the other PR's number, writer, title, state, merge time or `open`, and body.
- `other.patch`: the other PR's diff, read as `pull_request_diff` reads a diff.

The signal paragraph names the three files. The shared paragraph `pull_request_material.md` stays
as it is.

#### 3.3 The answers

The signal paragraph `challenger/signals/contradiction.md` asks the challenger to judge which choice
the goals of both PRs need.

- `keep this choice`: this PR's choice wins. When the other PR has merged, the verdict names each
  place that still holds the other choice after this PR merges, or says that no place does. When the
  other PR is open, the verdict names each change that the other PR needs.
- `take the other choice`: the other PR's choice wins. The verdict names each change that this PR
  needs.
- `ask the human`: both choices stay possible after the check. The verdict gives both options and a
  recommendation, as `change` does at the other signals.

The `CAUSE:` line may be `none` beside `keep this choice` only, since only that answer is a keep.

For S12, the paragraph also says: when `other.md` records a settlement of the same decision under
**Decisions I made**, follow it, unless the material shows that the settlement is wrong. A second
session that finds the same contradiction then mostly reaches the same answer.

The answer texts are new, because the stored answer `change` means "stop for the human" at every
other signal. The rows of the skill's table start with the printed words. One word with two opposite
acts would send the agent to the wrong row. The stored values reuse the existing answers, as the
small-change check stores `small` as `keep`. So no migration rebuilds the `CHECK` of
`challenges.answer`. `take the other choice` stores `change-rewrite`, the existing answer that
changes the PR and lets it merge. At `change-rewrite`, `_act` prints the verdict under the line
`the choice to take:` at this signal, in place of `the subject and its rule:`.

#### 3.4 The acts

| Answer | Tier at `contradictions = "auto"` | Tier at `contradictions = "human"` | The agent's row in the skill |
|---|---|---|---|
| `keep this choice` | kept | human, trigger `contradiction` | file one backlog issue with `--after <pr> <n>`, for a merged other PR only when the verdict names a place; record the choice under **Decisions I made** in the PR body, also at tier human, so that `other.md` of a later challenger holds the settlement; continue |
| `take the other choice` | kept | human, trigger `contradiction` | change the PR as the verdict says; run the tests of the touched files; record the choice under **Decisions I made** in the PR body, also at tier human, so that `other.md` of a later challenger holds the settlement; continue |
| `ask the human` | human, list item 9 | human, list item 9 | write the decision brief of a direction check; stop |

For S8, the command calls `tier.move` with the trigger `contradiction` on a tier-auto PR, and
`tier.move` reads the switch as today. The command builds the reason as `_demote_on_answer` does:
`CHALLENGE_REASON_PREFIX`, then `answer_reason_words` with the id of the stored answer. So
`moving_answer` finds the answer, such as for the board. The kept comment of `tier.move` then names no command, since
two commands call it. On a tier-human PR, the command makes no call, because `move_refusal`
refuses a demotion to the tier that the PR holds. For S7, the command calls `_to_human` with `LIST_ITEM_TRIGGER`, as at the signal `protected-change`. The reason
ends with `list item 9: "a disagreement between two sources that survives verification"`. Item 9 has
no switch, so the tier moves at both values. A yes on an issue never covers item 9, so the gate wants
a yes on the PR. The reason comes from `answer_reason_words`, with the one id of the stored answer.
`moving_answer` reads that id, so `yesmerge tier promote` cannot pass the demotion.

Trade-off: at the switch `human`, a settled contradiction still costs the human one yes. The human
chose that cost with the switch in #436.

Trade-off: two sessions can still find one contradiction while both PRs are open, and their
challengers can answer opposite ways. At `auto`, both PRs can then merge, and the backlog issue of
each `keep this choice` shows the conflict after the merge. The 5 recorded contradictions all named a
merged PR, so no recorded case had two open PRs. A check between the two PRs' answers waits for a
`challenges` row that shows two answers on one contradiction.

#### 3.5 Failure paths

- A failed GitHub read of the other PR stops the command before any run, with the error. The command
  stores nothing and moves no tier. The agent runs the command again.
- The command refuses a number that names an issue, or no item, before any run, as S3 says.
- A failed run follows the existing retries. Then S9 moves the PR or keeps its tier, and the skill's
  existing rows of failed runs apply.
- A failed read of the database raises, as every read of `yesmerge challenge pr` does.

#### 3.6 Lines for a reader

- One report comment on the PR per call whose run answers.
- One comment of `tier.move` per call on a tier-auto PR: the kept comment or the demotion comment.
- One printed answer line and one printed row per call.

The data shows 5 contradictions in three months, so about two calls and up to four comments a month,
in all projects.

#### 3.7 The instructions

- The cycle standard: the case `contradiction` leaves the paragraph **Demotion.**, which covers a PR
  at tier auto only. A paragraph of its own runs the new command on a PR at either tier, because the
  settlement serves both tiers.
- The `direction-check` skill:
  - *The signals* gains the row `contradiction`, and its first sentence names `contradiction`
    beside `failed-fixes` as a signal that the agent finds.
  - *Start the challenger* names a contradiction with a PR of the same repository as a moment of the
    start. The paragraph **A contradiction.** of the cycle standard gives the command with `--other`
    and `--reason`.
  - *Act on the printed answer* gains the three rows of section 3.4. The row `change, rewrite`
    keeps its words, since `take the other choice` gets a row of its own.
- `docs/manual.md`:
  - The two places that describe the trigger `contradiction` describe the new command and the
    switch's new effect.
  - The list of the signals on one PR names `contradiction` at the place of `PullRequestSignal`,
    which `tests/test_document_thresholds.py` checks.
  - The paragraph on `--reason` names the signal `contradiction` beside `failed-fixes`, and names
    `--other`.

### 4. Size forecast

| Task | Net source lines |
|---|---|
| T1, the signal, the material, the answers and the acts | 115 |
| T2, the refusal of `yesmerge tier demote --trigger contradiction` and the instructions | 10 |

The design adds one prompt file, `src/yesmerge/prompts/challenger/signals/contradiction.md`, and no
module, table or service.

### 5. Terms

- contradiction: a PR of another session, open or merged, that makes the opposite choice on a
  decision of this PR.
- the switch: `[tiers.human] contradictions` of `yesmerge.toml` or of the machine config.
