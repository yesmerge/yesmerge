# The challenger settles a contradiction between two PRs

## Head

### Problem

A contradiction is a case where a PR of another session, open or merged, makes the opposite choice
on a decision of this PR. Nothing settles a contradiction today:

- At `[tiers.human] contradictions = "human"`, the default, the PR moves to tier human. The human
  picks a choice without a recommendation, and no step aligns the other PR.
- At `auto`, the tier stays, and the PR that merges last wins.

The database holds 5 demotions on `contradiction`, from 2026-09-22 to 2026-12-24. All 5 contradicted
an already merged PR, such as #385 against #94. Each of the 5 waited for the human.

### Proposal

A challenger run reads both PRs and settles the contradiction.

- The agent runs `yesmerge challenge pr <pr> --signal contradiction --other <the other PR> --reason
  "<the decision and the two choices>"`, in place of `yesmerge tier demote --trigger contradiction`.
- At `keep this choice`, the agent files one backlog issue that aligns the other PR's code, when
  the verdict names a place that still holds the other choice.
- At `take the other choice`, the agent changes this PR to the other PR's choice.
- At `ask the human`, the PR moves to tier human on item 9, "a disagreement between two sources
  that survives verification", and the agent writes a decision brief. When every run fails, the PR
  moves to tier human too.
- The switch keeps its job. At `human`, every answer moves the PR to tier human, with the
  settlement. At `auto`, only `ask the human` stops the PR.
- When the other PR's challenger already answered on this PR, the command acts on the agreeing
  answer and starts no run. Two answers that disagree move the PR to tier human on item 9.

### Architecture

```mermaid
flowchart LR
    agent[the agent] -->|--signal contradiction --other| command[yesmerge challenge pr]
    command -->|both PRs: body, state, diff| github[(GitHub)]
    command -->|the other PR's answer on this PR| database[(the database)]
    command -->|material| challenger[the challenger run]
    challenger -->|report and answer| command
    command -->|answer row| database
    command -->|report comment| github
    command -->|tier move by answer and switch| tier[yesmerge tier move]
    command -->|printed row| agent
```

### New parts

- **The signal `contradiction`**: "`yesmerge challenge pr` gets a new signal, `contradiction`".
  It starts the challenger on two PRs. The closest part, the signal `failed-fixes`, reads one PR.
- **The flag `--other <pr>`**: it names the other PR, so that the challenger "reads both PRs". The
  closest part, `--finding`, names a finding, not a PR.

### Size

Two tasks, about 190 net source lines, and no new table or service.

### Examples

The agent's call, and what the command prints at `keep this choice` in a project at
`contradictions = "auto"`:

```text
$ yesmerge challenge pr 385 --signal contradiction --other 94 \
    --reason "#94 makes every review round wait for the evidence at the head; this PR lets round 2 start without it"
the challenger claude-opus-5-5, 3 minutes: keep this choice, answer 1204
PR #385 keeps its tier: `[tiers.human] contradictions` is at `auto`. Write the contradiction and your choice under **Decisions I made** in the PR body.
Invoke the `direction-check` skill, and act on the row `keep this choice` of *Act on the printed answer*.
```

The same call at `ask the human`, at either value of the switch:

```text
the challenger claude-opus-5-5, 4 minutes: ask the human, answer 1205
PR #385: tier:auto -> tier:human, list-item
the gate's check approval wants a yes that the human says after this answer
Invoke the `direction-check` skill, and act on the row `ask the human` of *Act on the printed answer*.
```

### Questions

1. Does the new signal replace `yesmerge tier demote --trigger contradiction`? I recommend yes: the
   demote command refuses that trigger and prints the new command. Very likely.
2. At which value of the switch does the challenger run? I recommend both values. Likely.
3. At `keep this choice`, when the other PR has merged, what does the agent file? I recommend the
   same backlog issue as for an open PR, with `--after <this PR> <the other PR>`. Likely.

### Changed since we agreed

- **Proposal**: we agreed on the answers keep, change and human. The head names them `keep this
  choice`, `take the other choice` and `ask the human`, because `change` stops the PR for the human
  at every other signal, as section 3.3 says.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `yesmerge challenge pr <pr> --signal contradiction --other <n> --reason "<text>"` starts the challenger on PR `<pr>` and PR `<n>` of the same repository. |
| S2 | The command refuses `--other` at any other signal, and refuses the signal `contradiction` without `--other` or without `--reason`. |
| S3 | The command refuses `--other` when it names `<pr>` itself, or a number that is no PR of the repository. |
| S4 | The challenger's material holds the other PR's title, body, state, merge time and diff, besides the material of `<pr>`. |
| S5 | The challenger's `ANSWER:` line is `keep this choice`, `take the other choice` or `ask the human`. The command refuses every other answer, so that the retry asks again. |
| S6 | The command stores `keep this choice` as `keep`, `take the other choice` as `change-rewrite` and `ask the human` as `change`, with the event key `contradiction:<n>`. |
| S7 | At `ask the human`, the command moves a tier-auto PR to tier human with the trigger `list-item`, on item 9, at both values of the switch. |
| S8 | At `keep this choice` and `take the other choice`, the command moves the PR with the trigger `contradiction`. The switch then keeps the tier at `auto`, and moves it at `human`. |
| S9 | When every run of the challenger fails, the command moves a tier-auto PR to tier human with the trigger `challenge`. |
| S10 | `yesmerge tier demote --trigger contradiction` refuses, and prints the `yesmerge challenge pr` command with `--other`. |
| S11 | The skill `direction-check` gives one row for each of the three answers, and the paragraph **Demotion.** of the cycle standard sends the agent to the new command. |
| S12 | When the other PR's work item holds an answer at the signal `contradiction` with the key `contradiction:<pr>`, the command starts no run. It acts on the mirror of that answer. |
| S13 | After the command stores an answer, it reads the other PR's newest answer on this PR. When that answer is no mirror of the stored answer, the command moves the PR to tier human on item 9. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `PullRequestSignal` of `src/yesmerge/models/challenges.py` | adds `contradiction` | the signal of S1 |
| `PullRequestChallenge` and `challenged_signal` | add the field `other` and the rules of S2 | the flag of S1 |
| the `--other` flag of the parser of `yesmerge challenge pr` | adds | S1 |
| `write_material` of `src/yesmerge/cli/challenge.py` | adds `other.md` and `other.patch` at the signal `contradiction` | S4 |
| `challenger/signals/contradiction.md` | adds the signal paragraph | S5 |
| `read_answer`, `answer_words`, `ANSWER_OF_TEXT` of `src/yesmerge/domain/direction.py` | add the texts of the signal, as the small-change check maps `small` and `not small` | S5, S6 without a migration |
| `answer_reason_words` of `src/yesmerge/domain/tiers.py` | quotes item 9 at `ask the human` | S7, so that the gate's tier check names the item |
| `TRIGGER_OF_SIGNAL` | maps `contradiction` to `challenge` | S9 |
| `tier.move` and its kept path | reused for S8; the kept note names `yesmerge challenge pr` | the switch keeps its one reader |
| `challenges.event_key` | reused for the key `contradiction:<n>` | S6, S12 without a new column |
| `tier demote` of `src/yesmerge/cli/tier.py` | refuses the trigger `contradiction` | S10 |
| the direction-check skill, the cycle standard, `docs/manual.md` | change | S11 |
| a read of the newest answer of one work item at one signal and key, in `src/yesmerge/store/challenges.py` | adds | S12, S13 |

### 3. Design

#### 3.1 The call

The agent finds a contradiction by itself, as today. The agent runs the command from the worktree of
its PR. `--reason` names the decision and the two choices in one line, such as "#94 makes every
review round wait for the evidence at the head; this PR lets round 2 start without it".

The signal has no event that a gate check reads, as `failed-fixes` has none. So the gate's checks
stay as they are. The command allows a second call on the same other PR, such as on a second
decision. The newest answer counts in section 3.5.

`--other` takes a number of the PR's own repository. All 5 recorded contradictions lay in one
repository. For a PR of another repository, the agent writes the contradiction under **Decisions I
made**. The refusal of S10 says so.

#### 3.2 The material

`write_material` writes two more files at the signal `contradiction`:

- `other.md`: the other PR's number, writer, title, state, merge time or `open`, and body.
- `other.patch`: the other PR's diff, read as `pull_request_diff` reads a diff.

The signal paragraph names both files. The shared paragraph `pull_request_material.md` stays as it is.

#### 3.3 The answers

The signal paragraph `challenger/signals/contradiction.md` asks the challenger to judge which choice
the goals of both PRs need.

- `keep this choice`: this PR's choice wins. The verdict names each place of the other PR that still
  holds the other choice after this PR merges, or says that no place does.
- `take the other choice`: the other PR's choice wins. The verdict names each change that this PR
  needs.
- `ask the human`: both choices stay possible after the check. The verdict gives both options and a
  recommendation, as `change` does at the other signals.

The `CAUSE:` line may be `none` beside `keep this choice` only, since only that answer is a keep.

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
| `keep this choice` | kept | human, trigger `contradiction` | file one backlog issue when the verdict names a place, with `--after <pr> <n>`; write the choice under **Decisions I made**; continue |
| `take the other choice` | kept | human, trigger `contradiction` | change the PR as the verdict says; run the tests of the touched files; write the choice under **Decisions I made**; continue |
| `ask the human` | human, list item 9 | human, list item 9 | write the decision brief of a direction check; stop |

For S8, the command calls `tier.move` with the trigger `contradiction`, and `tier.move` reads the
switch as today. Its kept comment then names `yesmerge challenge pr` as the recorder. For S7, the
command calls `_to_human` with `LIST_ITEM_TRIGGER`, as at the signal `protected-change`. The reason
ends with `list item 9: "a disagreement between two sources that survives verification"`. Item 9 has
no switch, so the tier moves at both values. A yes on an issue never covers item 9, so the gate wants
a yes on the PR. `moving_answer` reads the answer id from the reason, so `yesmerge tier promote`
cannot pass the demotion.

Trade-off: at the switch `human`, a settled contradiction still costs the human one yes. The human
chose that cost with the switch in #436.

#### 3.5 The answers of the two PRs

Both sessions can find the same contradiction. Two runs could then give opposite answers, and both
PRs could merge with their own choices. The mirror of an answer is the answer that the other side
gives when it agrees: `keep this choice` mirrors `take the other choice`, and `ask the human`
mirrors itself.

- **Before the run**: the command reads the other PR's work item. When the work item holds an answer
  at the signal `contradiction` with the key `contradiction:<pr>`, the command starts no run. It
  posts a comment that links the other PR, quotes the stored verdict, and names the mirrored
  answer. It acts on the mirrored answer as section 3.4 says, and names the other answer's id in the
  reason of a tier move. A PR without a work item, such as a PR of the human, has no answer.
- **After the store**: the command reads the other PR's newest answer on this PR again. When that
  answer exists and is no mirror of the stored answer, the command moves the PR to tier human on
  item 9 and prints the two answer ids.

Two runs at once: SQLite writes the two answer rows one after another. The second writer then reads
the first row at its check after the store. So at least one PR stops for the human. The first PR may
still merge with its choice, and the human rules on the second PR.

#### 3.6 Failure paths

- A failed GitHub read of the other PR stops the command before any run, with the error. The command
  stores nothing and moves no tier. The agent runs the command again.
- A number that names an issue, or no item, is refused by S3 before any run.
- A failed run follows the existing retries. When every run fails, S9 moves the PR, and the skill's
  existing rows apply.
- A failed read of the database raises, as every read of `yesmerge challenge pr` does.

#### 3.7 Lines for a reader

- One report comment on the PR per call, and one comment per mirrored answer. The data shows 5
  contradictions in three months, so about two comments a month in all projects.
- One printed answer line and one printed row per call.
- At `auto`, the kept comment of `tier.move` per settled answer, as today.

#### 3.8 The instructions

- The paragraph **Demotion.** of the cycle standard: the case `contradiction` runs the new command,
  in place of `yesmerge tier demote`.
- The direction-check skill: *The signals* gains the row `contradiction`. *Act on the printed
  answer* gains the three rows of section 3.4.
- `docs/manual.md`: the two places that describe the trigger `contradiction` describe the new
  command and the switch's new effect.

### 4. Size forecast

| Task | Net source lines |
|---|---|
| T1, the signal, the material, the answers, the acts and the instructions | 125 |
| T2, the answers of the two PRs | 65 |

The design adds one prompt file, `src/yesmerge/prompts/challenger/signals/contradiction.md`, and no
module, table or service.

### 5. Terms

- contradiction: a case where a PR of another session, open or merged, makes the opposite choice on
  a decision of this PR.
- the switch: `[tiers.human] contradictions` of `yesmerge.toml` or of the machine config.
- mirror: the answer that the other PR's side gives when it agrees with an answer.
