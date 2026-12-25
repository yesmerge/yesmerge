---
name: direction-check
description: >-
  Use when a `yesmerge` command prints the challenger's answer, `two runs of the
  challenger failed:` or `every run of the challenger exited with an error:`, or when the gate
  prints a `yesmerge challenge pr` command at a signal other than `protected-change`. Use it also
  at the third failed fix, on a contradiction with a PR of another session, as the worker of an
  issue with the label `direction`, and when the human asks for other designs of a path. The
  skill owns the signals, the start of the challenger, of the inventors and of the judge, what to
  do on each answer, and the decision brief of a direction check.
---

# The direction check of a pull request

Follow this part when a signal fires on a pull request. A signal is a measured event that can show
that something is wrong in a pull request or in a file, such as three failed fixes of one failure.
The challenger is an agent run that judges whether the pull request or the file on which a signal
fired should keep its design or change it.

## The signals

The commands of YesMerge measure every signal except `failed-fixes` and `contradiction`, which you
find yourself. When a measured signal fires,
`yesmerge review record` or `yesmerge complexity checkpoint` runs the challenger and prints the
answer.

| Signal | Fires when |
|---|---|
| `escalation` | you record a finding of stage E as `escalated` |
| `forecast` | the added code lines of the pull request minus its removed code lines reach `[tiers] forecast_overrun_multiple` times the forecast. A code line holds code, outside a comment and a docstring. The forecast is the count on the `**Forecast:**` line of its backlog issue. |
| `failed-fixes` | you reach the third failed fix of one failure |
| `second-review` | round 2 of stage E holds a finding with the reply **fixed** and a score of 7 or more, on a line that a fix of round 1 changed. `RUBRIC.md` of the `independent-review` skill gives the score. The signal fires also after round 2 when you recorded a smell on a finding of stage E. |
| `complexity` | at tier auto, after the simplification pass of stage C, the pull request raises the cognitive complexity of its source files by more than `[tiers] auto_max_cognitive_delta` |
| `review-fixes` | the review-fix alarm still fires after the simplification pass of stage E |
| `contradiction` | you find a contradiction |

## Start the challenger

Run the challenger yourself when the gate prints a `yesmerge challenge pr` command at a signal of
*The signals*. Run it also at the third failed fix, and on a contradiction with a pull request of
the same repository. When the gate printed the command, run the printed command.

Run the command from the worktree of the pull request.

The command waits 1 to 5 minutes for a run, and starts up to four runs. Give the Bash call a timeout of 20 minutes.

The command posts the challenger's report as one comment on the pull request, and prints the
answer.

## Act on the printed answer

The challenger's report can hold notes under the heading `## Notes for the implementer`. At each
answer that continues the cycle, act on each note by your own judgment, such as by a backlog issue.
A note can say that a spelling of a command passes the guard. File a backlog issue from such a
note only when the human asked for its fix, or when a session ran the spelling outside a test.
Search for such a run in the session transcripts under `~/.claude/projects/` and in the excerpts
of the guard's log (`~/.local/state/yesmerge/logs/guard-*.jsonl`).

One command can run the challenger on several events. The result of each event starts at a line
`signal <the signal> fired`. Act on each result. When a line of the result names a row of this
table, act on that row, also when the result gives another answer. Stop for the human when one of
the rows says so.

| Printed | What you do |
|---|---|
| `keep` | Read the notes of the challenger's report under the heading `## Notes for the implementer`, act on each note by your own judgment, such as by a backlog issue, and continue the cycle. |
| `keep, apply the fix` | The challenger gives this answer only at the signal `escalation`.<br>- Apply the full fix of the escalated finding. Keep the commit of the fix when the reply on the finding names one.<br>- Leave the finding recorded as `escalated`.<br>- Continue the cycle. |
| `keep, leave the fix out` | The challenger gives this answer only at the signal `escalation`.<br>- File the defect of the escalated finding with `yesmerge backlog file` and the label `cleanup`. Give the links of the finding and of the challenger's comment in `--why`.<br>- Revert the commit of the fix when the reply on the finding names one.<br>- Continue the cycle. |
| `change, rewrite` | The challenger gives this answer only at the signal `second-review`, after round 2 of stage E.<br>- Rewrite the subject that the command printed under `the subject and its rule:`, such as a component. Make all of the subject's code follow the printed rule, such as "a report needs an answer line".<br>- Run round 3 of stage E over the rewrite.<br>- Continue the cycle. |
| `change` | The command moved a tier-auto pull request to tier human. Write the decision brief of a direction check from the challenger's report on the pull request. At the signal `escalation`, also revert the commit of the fix when the reply on the finding names one. When the challenger's own answer is `keep, leave the fix out`, on a finding that scores 9 or 10, ask the human in the brief whether the pull request merges without the fix. Then stop for the human. |
| `keep this choice` | The challenger gives this answer only at the signal `contradiction`.<br>- File one backlog issue with `yesmerge backlog file` and `--after <the pull request> <the other pull request>` that aligns the code of the other pull request with the verdict. When the other pull request has merged, file the issue only when the verdict names a place that still holds the other choice.<br>- Write the contradiction and the choice under **Decisions I made** in the PR body, also at tier human, so that a later challenger reads the settlement.<br>- Continue the cycle. |
| `take the other choice` | The challenger gives this answer only at the signal `contradiction`.<br>- Change the pull request as the verdict under `the choice to take:` says.<br>- Run the tests of the files that the change touches.<br>- Write the contradiction and the choice under **Decisions I made** in the PR body, also at tier human, so that a later challenger reads the settlement.<br>- Continue the cycle. |
| `ask the human` | The challenger gives this answer only at the signal `contradiction`. The command moved a tier-auto pull request to tier human on item 9 of the tier-human list.<br>- Write the decision brief of a direction check from the challenger's report on the pull request.<br>- Stop for the human. |
| `two runs of the challenger failed:` | The command posted the logs on the pull request, and moved a tier-auto pull request to tier human.<br>- Write the decision brief with the logs.<br>- Stop for the human. |
| `every run of the challenger exited with an error:` | Each run stopped on an error, such as an API error. The command posted the logs and the printed cause, and kept the tier.<br>- Write the decision brief with the logs and the printed cause.<br>- Stop for the human. |

## After the human's ruling

Correct the issue or the plan that states each requirement that the human's ruling changes.

# The direction check of a file

Follow this part as the worker of a direction issue, a backlog issue with the label `direction`.
A command of YesMerge files the issue when a signal fires on one file, and the line `**Where:**`
of the issue names that file. An issue on the file is a backlog issue whose line `**Where:**`
names the file. Three signals fire on a file:

- `sequence`: the pull request of an issue on the file changed the file, and the line `**From:**`
  of the next issue on the file named that pull request. This happened
  `[direction] sequence_issues` times in a row. A new issue starts at most one direction issue,
  for the first file of its line `**Where:**` on which the signal fired.
- `same-cause`: within `[direction] same_cause_days` days, `[direction] same_cause_answers`
  challengers of pull requests named the file as the cause of their signal, and the file lies
  outside their pull request.
- `repeated-problems`: in the week of a weekly health report, `[direction] repeated_problems` or
  more escape repairs and escalated findings fell on the file.

The waiting issues are the other issues on the file that the runner has not started yet. The runner
holds each waiting issue until the direction issue closes.

Read the body and every comment of the direction issue. The check changes only issues: it files
new issues, drops waiting issues or makes them wait. The check ends when `yesmerge challenge close`
has closed the direction issue.

## Start the challenger of the file

Run the command from your worktree, with the number of the direction issue:

```bash
yesmerge challenge file <issue>
```

The command waits 1 to 6 minutes for the run. Give the Bash call a timeout of 10 minutes.

The command posts the challenger's report as one comment on the direction issue. The report ends
with a verdict, which gives the answer, the cause, and the options of a change with the recommended
option first. A verdict of `change` also gives a fate for each waiting issue. The command prints
the answer, the cause, the answer id and the fate of each waiting issue. On a `keep`, the fate of
each waiting issue is `go`. The fates are:

- `go`: the issue goes ahead as it is.
- `wait`: the issue waits for the change that the verdict proposes.
- `close`: the change that the verdict proposes replaces the issue.

## Act on the answer of the file

| Printed | What you do |
|---|---|
| `keep` | Close the direction issue. |
| `change`, cause `code` | - File one issue with `yesmerge backlog file` that carries the option that the verdict recommends.<br>- Drop each waiting issue whose fate is `close` with `yesmerge backlog drop <waiting issue> --replaced-by <the new issue> --reason "<why the new issue replaces it>"`.<br>- Make each waiting issue whose fate is `wait` wait for the new issue with `yesmerge backlog after <waiting issue> --add <the new issue>`.<br>- Close the direction issue. |
| `change`, cause `requirement` or `design` | - Start the inventors and the judge with `--challenge`, as *Start the inventors and the judge* says.<br>- Write the decision brief of a direction check.<br>- Stop for the human. |
| `two runs of the challenger failed:` | The command posted both logs on the direction issue.<br>- Write the decision brief with both logs.<br>- Stop for the human. |

Close the direction issue with `yesmerge challenge close <issue> --note "<what the check concluded>"`.

## After the human's ruling on the file

- File the issues that the ruling asks for, with `yesmerge backlog file`.
- Leave each waiting issue, drop it or make it wait, as the ruling says, with the commands of the
  row `change`, cause `code`.
- Close the direction issue. After a run of the judge, add `--entry <the rank of the entry that the
  human chose>`, or `--entry none` when the human chose no entry of the judge's list.

# Other designs of a path

A path is a file or a folder of the checkout. An inventor is an agent run that proposes other
designs of a path, and names the one design that it would choose. One inventor runs for each
vendor of `[direction] inventors`, which `yesmerge doctor --project .` prints. Each inventor reads the
same path without the report of another.
A judge then checks the facts of the inventors' reports, and ranks every design in one list. When a challenger of a file answered `change`, the
judge also checks the challenger's report, and ranks each option of its verdict in the same list.

## Start the inventors and the judge

Run one of these commands from your worktree:

```bash
yesmerge challenge designs --challenge <answer id>
yesmerge challenge designs --path <path>
```

- After a `change` with cause `requirement` or `design`, pass as `--challenge` the answer id that
  `yesmerge challenge file` printed. The command posts the judge's report and each inventor's
  report on the direction issue.
- When the human asks for other designs of a path, pass the path as `--path`. The command prints
  the judge's report, and the folder that holds the report of the judge and of each inventor.

The command waits 5 to 28 minutes for the runs. Give the Bash call a timeout of 30 minutes. When
the command exits with an error, write the decision brief with the logs that the command printed.
In every other case, write the decision brief of a direction check.

## After the human's ruling on the designs of a path

After a run with `--path`, record the entry that the human chose with
`yesmerge challenge choice <the judge's answer id> --entry <the rank of the entry>`, or with
`--entry none` when the human chose no entry. `yesmerge challenge designs` printed the judge's
answer id.

# The decision brief of a direction check

Write this brief after the answer `change` of a challenger, and after the report of a judge. The
human reads the brief without the reports of the runs. Invoke the `messages-to-the-human` skill,
and check the links of the brief as its paragraph **Link check.** says.

Start each part on a paragraph of its own, with its name in bold. Write the seven parts in this
order:

1. **Decision**: two sentences.
   - The first sentence says what the human decides, by what the human will see, such as
     "whether the guard keeps the 73 lines that a worker added".
   - The second sentence says which job of the task still runs, or that nothing runs.
2. **The problem**: three things, in this order.
   - The events that led to the check, one numbered step for each event, in the order of time.
     Start at the request or the decision of the human from which the work came, and end at
     today. Give the event that started the check as one of the steps, such as the signal that
     fired or the human's request.
   - Why the events are a problem: what the challenger found, and the requirement or the design
     that the challenger questions. Say where that requirement or design came from, and whether
     the human decided it. After a check without a challenger, write the human's question instead.
   - What follows when nothing changes.

   On a pull request, write below the three things the lines of *Why it waits for you* of the
   `messages-to-the-human` skill.
3. **What each run recommends**: one bullet for each run of the check, such as the challenger,
   each inventor and the judge.
   - Say in each bullet what the run recommends, and the run's main reason.
   - Take the judge's reasons from the part "Verdict" of the judge's report. Take also what the
     part "First choices" says about the first choice of each other report.
   - Add each claim of the run that the judge marked wrong, when the recommendation rests on the
     claim.
   - For a run without a report, such as an inventor that passed its time limit, give the reason
     that the command printed.
4. **Options**: one numbered item for each different recommendation of part 3, with the option's
   name in bold.
   - After a check with one run, the challenger, write also one item for each other option of
     the challenger's verdict.
   - After a judge's report, each option is an entry of the judge's ranked list. The part "First
     choices" of the judge's report gives each report's first choice by letter, and the part "The
     reports" gives the run of each letter.
   - Note the rank of each option's entry in the judge's list, which `--entry` records after the
     ruling.
   - Say what the option changes for the human and for the agents.
   - Say what the option costs, such as a question to the human at a later change of the file.
   - The option that keeps the present design is the option "do nothing" of the brief. Add that
     option when no run recommends it.
   - Below the options, give the count of the designs that no run put first, with the link of the
     judge's report.
5. **Recommendation**: the option that you recommend. Say how sure you are, in one word of this
   list: unlikely, likely, very likely, almost certain.
   - Write one bullet for each other option, which says why your option beats that option.
   - Name each fact of the brief that you checked yourself, such as an example that you ran.
6. **Questions**: one numbered item for each choice of the human that your recommended option
   needs, such as the number of a limit.
   - After a judge's report, take the choices from its part "What only the human can decide".
   - Give each question the answer that your recommendation assumes. The human's yes then accepts
     each of these answers.
7. **Links**: the link of each report.
   - After `yesmerge challenge designs --challenge`, give the link of each comment that the
     command printed.
   - After `yesmerge challenge designs --path`, give the link of each file in the folder of the
     reports that the command printed.
   - After either command, give the tokens of the inventors and of the judge, from the line
     `tokens:` that the command prints.

Follow these rules in every part:

- **Example of a case**: Show each case on which the runs disagree as one example. Give the input,
  such as a command, the right result, and the result before and after the change. Run the
  example yourself when the run takes less than ten minutes.
- **The judge's measurement**: When the part "Verdict" of the judge's report names a measurement
  that settles a claim, take the measurement yourself when it takes less than ten minutes. An
  example is a count of rows with `yesmerge sql --readonly`. Write the measurement and its result
  in the judge's bullet of part 3, and weigh the result in part 5.
- **Named by its effect**: Name a pull request, an issue and a design by what it does, such as
  "the 73 lines that the pull request added". Give its number only as the link.
- **Words of the human**: Write the brief in the words of the code and of the human's requests.
  Leave in the report each word that only a report defines, such as "entry" or "rank".
- **Option of your own**: Add an option that no run proposed when the option joins parts of two
  recommendations. An example is the test of one run without the removal of another. Say in the
  option that no run proposed it.

# Terms

- review-fix alarm: the warning of `yesmerge complexity checkpoint` when the cognitive complexity
  that the review fixes add reaches `[complexity] review_fix_floor` and exceeds
  `[complexity] review_fix_ratio` times what the pull request added before stage E.
- ruling: the human's answer to a decision brief.
