# The small-change check, with the answers small and not small: design

## Head

### Problem

- At the signal `protected-change`, an agent run judges whether an edit of a process document is a
  small change. That run gave 179 of the 228 answers on pull requests in the `challenges` table, from
  2026-10-27 to 2026-11-14: 143 `keep` and 36 `change`.
- The run carries the words of the challenger, the run that judges a bad direction. Its PR comment
  reads "**Challenger** … answer `change`", and its demotion carries the trigger `challenge`.
- On PR #2135, the human read the approval request as a call to change the PR's direction. The
  run had only moved the PR to tier human on item 8 of the tier-human list, "the process
  documents".

### Proposal

Every text that the run writes names it "the small-change check", and says `small` or `not small`.

- The PR comment opens with "**The small-change check** … answer `not small`", and the approval
  request names the small-change check.
- A `not small` answer demotes the PR with the trigger `list-item` and item 8, in place of the
  trigger `challenge`.
- So a yes on an issue above the PR covers the PR by default, as a yes on an issue covers item 8
  today. Today such a PR needs the human's yes on the PR itself.
- The rule for the answer moves from the `direction-check` skill to the paragraph **Demotion.** of
  the cycle standard. The `direction-check` skill keeps only the signals of a bad direction.
- The database keeps the answers `keep` and `change`. Each text maps them to `small` and
  `not small` at this signal, so no migration runs.
- The promotion rules stay as they are: only a later head clears the demotion. The head clears it
  only within the limits of a small change. It never clears an answer that found a change of when
  an agent asks the human, what the human approves or which commands the guard lets an agent run.

### Architecture

```mermaid
flowchart LR
  G[gate check protected_paths] -->|prints the command| C[devcycle challenge pr --signal protected-change]
  C -->|prompt protected_change.md| R[the small-change check]
  R -->|ANSWER: small or not small, ITEM: 8 or none| C
  C -->|keep or change| DB[(challenges)]
  C -->|comment: the small-change check, answer| PR[PR comment]
  C -->|not small: list-item, list item 8| T[(tier_changes)]
  T --> A[gate check approval]
  T --> P[devcycle tier promote]
```

### New parts

None. The design keeps the run, the prompt, the signal, the table `challenges` and the trigger
`list-item`, and adds only words.

### Size

One task, about 35 net source lines, no new table and no new service.

### Questions

1. Shall a yes on an issue above the PR cover a PR that the small-change check moved to tier human?
   Today such a PR needs a yes on the PR itself, because the trigger `challenge` names no item. The
   agreed trigger `list-item` with item 8 lets a yes on an issue cover the PR. The checkpoint's
   demotion on a protected path already works this way. My recommendation: yes, keep the
   consequence of the agreed trigger. Confidence: likely.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | One function gives the words of a stored answer: at the signal `protected-change`, `small` for `keep` and `not small` for `change`; at every other signal, the spelling of the `ANSWER:` line, as today. |
| S2 | One function gives the name of the run: "the small-change check" at the signal `protected-change`, and "the challenger" at every other signal. |
| S3 | Each text that shows an answer or names the run reads S1 and S2. Section 3.1 lists these texts. |
| S4 | The prompt `challenger/protected_change.md` names the run the small-change check, and asks for `ANSWER: small` or `ANSWER: not small`. The `ITEM:` line keeps its key, its values `8` and `none`, and its condition. |
| S5 | At the signal `protected-change`, the reader of the answer lines takes `small` and `not small`, and stores `keep` and `change`. It refuses `keep` and `change`, so that the retry asks again. |
| S6 | A `not small` answer demotes a tier-auto PR with the trigger `list-item` and the reason `devcycle challenge pr: the small-change check answered not small, answer <id>, list item 8: "the process documents"`, for both values of the `ITEM:` line. |
| S7 | At the signal `protected-change`, no run and two failed runs keep the trigger `challenge`. |
| S8 | The reader of the answer id in a tier reason reads the old form "the challenger answered" and the new form "the small-change check answered". |
| S9 | A `list-item` demotion whose reason names a stored answer passes `devcycle tier promote` only when the head clears it, as issue #1822 says. |
| S10 | The head clears no demotion whose stored report holds `ITEM: 8`, as issue #1847 says. A stored report without an `ITEM:` line names no item. The rule reads the stored report, so old and new rows follow it alike. |
| S11 | At the signal `protected-change`, the command prints `small: continue the cycle.` and, on `not small`, a step that sends the agent to the paragraph **Demotion.** of the cycle standard. |
| S12 | The paragraph **Demotion.** of the cycle standard holds the rule for the answer of the small-change check. |
| S13 | The `direction-check` skill drops the signal `protected-change` from its table of signals, the bullet of that signal from its row `change`, and the section *Test an added instruction*. Its rows of no run and of failed runs stay for every signal. Its description leaves out the command and the answers of the small-change check, and keeps the printed lines of no run and of failed runs. |
| S14 | The section *Test an added instruction* moves to the `writing-instructions` skill. |
| S15 | The `messages-to-the-human` skill names the small-change check, and its sentence on the answer shrinks to the new words. |
| S16 | `docs/architecture.md` names the small-change check among the agent runs. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| the run at the signal `protected-change` | reuses, under the name "the small-change check" | the agreed direction keeps the machine |
| the prompt `challenger/protected_change.md` | reuses, with new answer words | S4 |
| the table `challenges` | reuses, with the values `keep` and `change` | no migration |
| the trigger `list-item` | reuses for the `not small` demotion | the agreed direction; the promotion and the approval already read it |
| the trigger `challenge` | keeps for no run and for failed runs at every signal | these moves name no item |
| `cleared_demotions` in `src/devcycle/domain/tiers.py` | reuses, with a new test for an answer at any size | S10 |
| the section *Test an added instruction* | moves to the `writing-instructions` skill | S13, S14 |

### 3. Design

#### 3.1 The words of an answer and of the run

`src/devcycle/domain/direction.py` gains two functions. The function `answer_words` takes the
signal and a stored answer, and returns the words of S1. The function `run_name` takes the signal,
and returns the name of S2. The map of `_TEXT_OF_ANSWER`, which `challenge.py` and
`list_of_keeps.py` each build today, moves behind `answer_words`.

The callers of S3:

- `src/devcycle/cli/challenge.py`: the comment headers of `_act` and of `challenge_pr`, the printed
  answer line, the reason of the tier move, `next_step`. Also the run's name that `_act` passes to
  `print_missed_report`, and the two lines of `challenge_unanswered_events` that say which run
  starts and that the command waits for its answer.
- `src/devcycle/cli/list_of_keeps.py`: the answer of `_row_line`.
- `src/devcycle/domain/gate.py`: `_change_answers_after_the_yes`, which writes "the small-change
  check's not small at <time>, answer <id>".
- `src/devcycle/cli/challenge_file.py`: the heading of `_report_text`. Today the heading shows the
  stored value, such as `change-rewrite`. After the change it shows the words of S1 at every
  signal, such as `change, rewrite`.
- `src/devcycle/domain/tiers.py`: `answer_reason_words`, and the cleared source of `tier_reason`,
  "the small-change check's demotion".

The printed answer line reads, for example,
`the small-change check claude-opus-5-5, 3 minutes: not small, list item 8, answer 281`.

Trade-off: the printed lines of no run and of failed runs, such as
`two runs of the challenger failed:`, keep their words. They are the rows of the `direction-check`
skill and the words of its description. The comments of those cases, which the human reads, take the
name of S2.

#### 3.2 The prompt and the reader

The prompt's opening sentence names the small-change check. Its verdict step answers `not small`
where it answers `change` today, and `small` in every other case. The answer lines become
`ANSWER: small` or `ANSWER: not small`. The `ITEM:` line asks for `8` when the answer is `not small`
because the edit alters when an agent asks the human, what the human approves or which commands the
guard lets an agent run.

`read_answer` takes, at the signal `protected-change`, a map of `small` and `not small` to `keep`
and `change`, in place of `ANSWER_OF_TEXT`. `_list_item` compares the stored answer, `change`, as
today. A report that answers `keep` or `change` at this signal fails, and `run_until_answered`
retries the run once.

#### 3.3 The demotion

`_act` demotes a tier-auto PR on `not small` with the trigger `list-item` and the reason of S6.
`TRIGGER_OF_SIGNAL` keeps `challenge` for the signal. `_to_human` takes the trigger as a parameter.
`_act` passes `list-item` at this signal, and `TRIGGER_OF_SIGNAL[case.signal]` at every other
signal. The paths of no run and of failed runs pass `TRIGGER_OF_SIGNAL[case.signal]` at every
signal.

`_ANSWER_REASON` of `tiers.py` takes both run names, so `moving_answer` reads old and new rows. The
dashboard's `_tier_signal` and the inbox read the signal through `moving_answer`, and keep working.

The line after the demotion reads, at this signal,
`the gate's check approval wants a yes on the PR that the human says after this answer, or a yes on an issue above the PR that covers item 8`.
At every other signal, the line stays as it is.

#### 3.4 The promotion

Today `_the_diff_clears` passes every `list-item` demotion but the spec item. A `not small`
demotion would then pass `devcycle tier promote` at once, which issue #1822 forbids. The function
passes a `list-item` demotion whose reason names a stored answer only when `cleared` holds it.

`cleared_demotions` keeps a row today when its reason quotes no item. After S6 every new row quotes
item 8, so the test moves to the stored report. `cleared_demotions` reads the `ITEM:` line of the
stored report with the existing `_answer_values` and `_list_item` of `direction.py`. It keeps a row
when the line names no item.

A report without an `ITEM:` line names no item. The prompt asked for the line from 2026-11-08 on,
and 34 of the 36 stored `change` answers came before. Their demotions quote no item, so the rule of
today clears them too.

Failure path: an `ITEM:` line that names neither `8` nor `none` raises `ReportRefusedError`.
`read_answer` refused such a report before the store, so the error marks a bug.

#### 3.5 The approval

`tier_reason` returns "the reason of the demotion" with item 8 for the new row, and the gate's
`approval_items` then holds 8. So a yes on an issue that covers item 8 passes the check
`approval`, as for the checkpoint's demotion on a protected path. The PR's own yes still fails after
a later `not small`, because `HUMAN_ANSWERS` keeps `change`. Question 1 of the head asks the human
to accept this.

#### 3.6 The instruction documents

The paragraph **Demotion.** of the cycle standard gains the rule for the small-change check, in these
words or shorter:

- The small-change check is the agent run that judges whether an edit of a process document is a
  small change. The gate's check `protected_paths` prints the command that starts it.
- Run the printed command from the worktree.
- On `small`, continue the cycle.
- On `not small`, the command has demoted the PR on item 8. Test each added instruction as
  *Test an added instruction* of the `writing-instructions` skill says. Then continue the cycle,
  and ask for the human's yes at stage F.

The section *The direction check* of the cycle standard leaves out the signal `protected-change`
for the printed command and the printed answer. It keeps the printed lines of no run and of failed
runs at every signal.

The `messages-to-the-human` skill renames the section *The challenger's report* to
*The report of the run*, and updates the two places that name it. The bullet **Demotion** and its
example name the small-change check. The sentence on the answer becomes: "The small-change check's
`not small` asks for the human's yes, and for no change of the PR."

#### 3.7 Two runs at once and line frequency

The design adds no writer. The answer row, the comment and the tier row keep their writers and
their order. A second run on the same event stops at the check "holds an answer already".

The comment and the printed lines appear once per run of the check, about 9 runs a day from
2026-10-27 to 2026-11-14. The demotion appears once per `not small`, 36 times in that window.

### 4. Size forecast

| Task | Net source lines |
|---|---|
| T1 | +35: `direction.py` +20, `challenge.py` +8, `tiers.py` +5, `gate.py` +2, `list_of_keeps.py` and `challenge_file.py` 0 |

The design adds no module, no table and no service.

### 5. Terms

- the small-change check: the agent run at the signal `protected-change`, which answers `small` or
  `not small`.
