---
name: independent-review
description: >-
  Use at stage E, and when a comment is a reviewer's finding, or quotes one. The skill says how the
  implementer runs a review round: launching the reviewer runs, triaging each finding through the
  three gates, recording the round, and deciding whether another round runs. The
  `clean-code-review` skill says how a reviewer reviews.
---

# The independent review

You are the implementer, the agent that wrote the change. The two companion files of this skill,
`RUBRIC.md` and `vendor-outage.md`, stand beside this file in
`~/.local/share/yesmerge/skills/independent-review/`.

## The steps of a round

1. Launch the reviewer runs of the round, as *Launching a round* says.
2. When a reviewer run or the run of the reuse reviewer failed, such as a run that timed out, read
   `vendor-outage.md` and follow that file before the next step.
3. Read the section *`score`* of `RUBRIC.md`. Then triage every finding of the round, as *Triage*
   says.
4. Record each smell, as *The smell of a complicated change* says.
5. Record each reviewer run of the round, as *Recording the round* says. When `yesmerge review record`
   prints an answer of the challenger, write each decision brief of the answer as
   *The brief at a stop of stage E* says. Invoke the `direction-check` skill, and act on the answer
   as its section *Act on the printed answer* says.
6. Run pre-commit and the test files of the modules that the fixes touch. Run the stage-D check
   again when a fix changed what a person or a program sees while the code runs, such as a printed
   message.
7. Commit and push the fixes.
8. Measure the new head with `yesmerge complexity checkpoint --kind review_round --label round<k>`,
   such as `--label round1`.
9. When the checkpoint prints that a simplification pass is due, run one pass over the review
   fixes. Commit and push the pass, and run the checkpoint again as the printed line says.
10. Decide whether another round runs, as *Round policy* says.
11. After the last round, when a round changed the head, run `yesmerge evidence run <pr>`. When it
    prints that the PR has no stage_d record at the new head, record stage D at that head:
    - When step 6 of a round ran the stage-D check again, record the newest result.
    - Otherwise run `yesmerge evidence record <pr> stage_d --carry-over`, which copies the
      `--exercised` text of the last stage-D record and names that record's head in `--detail`.

## Launching a round

Launch every reviewer run of the round with one command, from the worktree, at the pushed head of
the PR:

```bash
yesmerge review launch --pr <pr> --review-number <k>
```

The launch picks the vendors of round `<k>`, starts their reviewer runs and waits for them. A later
round runs one vendor. The launch posts the findings of each reviewer run on the PR. It prints the
path of each run's log and of its launch file, `<vendor>_launch.json`.

- **Long job**: Run the launch as a long job. When the timeout of the call passes before the launch
  ends, run the same command again, which waits for the same reviewer runs.
- **Unchanged worktree**: Leave every file of the worktree as it is until the launch ends, also when
  you would commit or push the edit later. The reviewer runs read the files of the worktree.
- **Spec PR**: At a spec PR of stage B, add `--spec-pr` to every launch. Round 1 then also runs
  the reuse reviewer.
- **The human's round**: When the human authorizes a round, such as by the option "authorize
  another round" of a brief, add `--quote "<the human's whole message>"` to every launch of that
  round.
- **Steer**: A steer is a request to pay particular attention to a part, a claim to test, or a
  hint about what an earlier round found or about a smell. Launch each round without a steer. When
  the human asks for a steer, pass it with `--files <the files to review>` or `--prompt <file>`.
- **Prompt file**: The file of `--prompt` replaces the review request, the part of the reviewer's
  prompt that says what to review. The launch fills each word of the file that starts with `$`,
  such as `$pr` with the number of the PR. Write `$$` for a dollar sign.
- **Say why**: Say on the PR why a round ran with `--files` or `--prompt`.

## Triage

Put every finding of the round through *The 3-gate protocol*, and reply on its thread as *The reply
on a finding* says. Triage a finding of the reuse reviewer, a comment that starts with `[Reuse]`,
as every other finding.

### Two findings on one defect

Two findings report one defect when one fix cures both, such as a finding at the call site and a
finding at the signature of one function.

- **One triage**: Put the defect through the gates once.
- **Both threads**: Say in the reply on both threads which fix you applied.

### The 3-gate protocol

Put each finding through the three gates in order, and stop at the first gate that the finding
fails.

1. **Correct?** Verify the finding's claim before you accept or reject the finding.
   - **Code**: For a finding on code, check the claim about an API, the syntax or the runtime
     behavior against the library's documentation or the Python docs, or run the code.
   - **Document**: For a finding on a document, read the quoted text and the rule that the finding
     cites, and check that the text breaks the rule.
2. **Worth it?**
   - **A problem today**: Decline a finding that names no problem that the code or the document has
     today, such as "might need it later".
   - **Reader's action**: Decline a finding on a document unless the reply names an action of the
     document's reader that the fix changes, such as a step that an agent takes. Let such a finding
     pass this bullet when its fix only removes text. Apply this bullet also to a finding that cites
     the writing standard on a comment or a docstring of a code file. The reader of a comment or a
     docstring is an agent that reads the code, such as a caller of the documented function. Apply
     this bullet whatever the finding's tag.
   - **Abstraction**: Decline a finding that proposes an abstraction, an indirection or new
     machinery when the finding shows no benefit in the code of today. An example of a benefit is
     two copies of one logic that a new function joins.
   - **Occurrence**: For an end-case finding and for a finding outside the PR's task, search the
     project's logs, the git history and the issues for an occurrence of the problem.
   - **End case**: For an end-case finding, name in the reply each state that triggers the problem,
     such as each caller that passes an empty list. Name also what already rules the problem out,
     such as a lock or a database constraint, and the occurrence that the search found. Decline the
     finding when its problem cannot occur now.
   - **Hidden spelling**: Decline a finding that a spelling of a command passes the guard when no
     session ran the spelling outside a test. An example is a PowerShell spelling of a scheduler
     command. Search the session transcripts (`~/.claude/projects/`) and the excerpts of the
     guard's log (`~/.local/state/yesmerge/logs/guard-*.jsonl`) for such a run, and name the
     result in the reply. File no backlog issue for a finding that this bullet declines. When the
     human asked for its fix, file the issue as the bullet **The human's request** says.
   - **Rarity**: Pass to gate 3 every other end-case finding whose problem can occur now, also
     when the problem is rare. Name in the reply the cheapest fix, such as one guard, with its
     source lines.
   - **Fix at the cause**: Pass a finding whose Fix names the requirement or the design to gate 3,
     also when its Fix lies outside the PR's task.
   - **Outside the task**: Decline every other finding outside the PR's task. *A finding outside
     the PR's task* defines such a finding and says when you also file it.
   - **Nit on an instruction document**: Decline a finding with the tag **nit** on a
     standard, a skill, an LLM prompt, `AGENTS.md` or `CLAUDE.md`. Let such a finding pass this
     bullet when the fix that the finding proposes only removes text.
   - **Undecided**: When you cannot decide this gate, decline the finding.
3. **Doesn't complicate?** Judge the simplest fix that you have: the reviewer's fix or a fix of
   your own.
   - **Cost**: Decline the finding when that fix complicates the code or the document more than
     the defect costs, such as a new helper function for a finding of score 2.
   - **Undecided**: When you cannot decide whether the fix complicates more than the defect
     costs, leave the text unchanged and decline the finding.

### Applying a fix

Apply the fix of each accepted finding:

- **Your own words**: Write the fix of a finding on a document in your own words, as the shortest
  text that cures the defect.
- **Writing standard**: Check each sentence that the fix adds or changes against the writing
  standard.
- **Section**: After a fix that adds or rewords a sentence of a document, read the whole section of
  the fix again. Change the fix when the section now states one fact twice or contradicts itself.
- **Second copy**: After such a fix, search the standards, the skills, the LLM prompts, `AGENTS.md`
  and `CLAUDE.md` of the repository for a second statement of the fact. When the search finds one,
  give that statement the wording of the fix.
- **Measure**: Measure the fix with `yesmerge complexity fix --comment <the URL of the finding's
  comment>`, before you apply the next fix.

### A finding outside the PR's task

A finding is outside the PR's task when the task does not ask for its fix, and the fix changes a
line that the PR's change does not already change.

- **Filed defect**: When the finding is must-fix and the search of gate 2, **Occurrence**, found an
  occurrence, file the defect with `yesmerge backlog file`. Name the issue in the reply.
- **The human's request**: When the human asked for a fix of the problem, file the issue, whatever
  the tag of the finding and the result of the search.

### The reply on a finding

Reply on the thread of every finding with the decision, the first gate that the finding failed or
"none", and one line of reason. Name the gate by its number and its name, such as `2, Worth it?`,
and a score band by its numbers, such as `4–6`:

| Decision | When | Also write |
|---|---|---|
| **fixed** | the finding is accepted and not escalated | the line that `yesmerge complexity fix` printed |
| **rejected** | the finding failed gate 1, Correct? | how you verified the claim |
| **declined** | the finding failed gate 2, Worth it?, or gate 3, Doesn't complicate? | the finding's score band, which the reviewer of a later round reads |
| **escalated** | the finding is escalated, as *Escalated findings* says | the line that `yesmerge complexity fix` printed, and the finding's score band |

- **Opposite directions**: The line of `yesmerge complexity fix` gives two measures of the fix:
  cognitive complexity, which counts nested branches, and cyclomatic complexity, which counts the
  paths through the code. When one measure rises and the other falls, say in the reply why, such
  as an early return that removes one level of nesting and adds one path.
- **Smaller alternative**: When a fix leaves a function with more than 3 parameters or adds a
  source file, name in the reply the smaller alternative that you rejected.

### Escalated findings

An accepted finding is escalated when one of these holds:

- `yesmerge complexity fix` prints `escalate the finding` for its fix.
- The fix would change the PR's tier, or would add an item to the tier-human list of the cycle
  standard.
- The finding is on code and names the requirement or the design as its fix, such as a rule of the
  design spec to change.

Take these steps for an escalated finding:

1. For an end-case finding whose full fix adds 20 or more source lines, offer assert-and-accept in
   the reply beside the full fix. Assert-and-accept adds an assertion that the rare state does not
   occur, and the human accepts the risk in place of the full fix.
2. Undo the fix after `yesmerge complexity fix` measured it, so that the commit leaves the fix out
   until the challenger or the human decides on the finding.
   - **Escalated by the measure**: Keep the fix in its commit when `escalate the finding` of
     `yesmerge complexity fix` is the only reason of the escalation. Name the commit in the reply.
   - **Fix at the cause**: For a finding whose Fix names the requirement or the design, apply no
     fix, and run no `yesmerge complexity fix`. Name in the reply the part to change, in place of
     the line of `yesmerge complexity fix`.
3. Record the finding with the `fix_disposition` `escalated` and its `escalation_reason` when you
   record the round. `yesmerge review record` then runs the challenger once on each defect, and
   prints the challenger's answer. The answer holds for each finding of the defect.

## The smell of a complicated change

After the triage of a round, group the accepted must-fix findings by their subject. Look for
breadth and concentration in round 1, and for a repeat in each later round.

| Smell | The pattern of the groups | It suggests |
|---|---|---|
| **Breadth** | two or more groups whose fixes share no code and could merge as separate PRs | the PR is several PRs |
| **Concentration** | three or more distinct defects on one subject, each with a fix of its own | that subject is too complicated |
| **Repeat** | a finding that scores 7 or higher, touches a fix of an earlier round, and needs a fix outside the test files, such as outside `tests/` | the earlier fix treated one case, and the cause of the defects lies in the requirement, the design or the code around the fix |

- **Record**: Write each smell that holds in the field `smell` of each finding that shows it. Breadth
  and concentration tag each finding of their groups.
- **Two smells**: When a finding shows breadth and concentration, write `concentration`.
- **Triage**: Triage and escalate a finding that shows a smell as every other finding. After round
  2, `yesmerge review record` raises the signal `second-review` on each recorded smell.

## Recording the round

Record each reviewer run of the round, and the run of the reuse reviewer from
`claude-reuse_launch.json`, once the triage of the round ends. Record them also while a finding
waits for the human. Write one triage file for each run:

```bash
yesmerge review record --launch <the launch file of the reviewer run> --triage <the triage file>
```

- **Triage file**: Write the triage file as the example of `yesmerge review record --help` shows.
- **Model**: Write in `implementer_model` the model id that the system prompt of your session
  names.
- **Fields of a finding**: Write `score`, `gate_failed`, `fix_disposition` and `escalation_reason`
  of each finding as `RUBRIC.md` says.
- **Comment URL**: Take the `comment_url` of each finding from `comment_urls` of the launch file.
- **Dedup key**: Give each finding the `dedup_key` `<pr>-<artifact>-<nn>`. `<artifact>` is `code`,
  `spec` or `plan`, the kind of file that the finding is on. `<nn>` numbers the keys of the PR from
  `01`, across every round of the PR.
- **One defect**: Give two findings of two runs on one defect one `dedup_key` and one
  `gate_failed`, such as a Claude finding and a Codex finding. Give each finding of one run its own
  `dedup_key`.
- **One defect in one run**: Give each later finding of one run on one defect the field
  `same_defect_as`, with the `dedup_key` of the first finding of the defect.
- **Independence**: Write `independence` `contaminated` when the log of the reviewer run or a
  finding shows that the reviewer read a finding of another reviewer. Leave the field out
  otherwise.
- **Later round**: After round 1, record only the reviewer runs that the round launched.

## Round policy

- **Round 2**: Run round 2 when round 1 holds an accepted finding that scores 7 or higher. On a
  high-risk PR, run round 2 when round 1 holds an accepted finding of any score. Otherwise stage E
  ends after round 1.
- **Round 3**: Run round 3 when the challenger answers `keep` or `change, rewrite` at the signal
  `second-review`, which `yesmerge review record` can raise after round 2. Run round 3 also when
  the human authorizes another round. Otherwise stage E ends after round 2.
- **Why round 3**: Say on the PR why round 3 ran.

## The brief at a stop of stage E

When stage E stops for the human, such as on the challenger's answer to an escalated finding,
invoke the `messages-to-the-human` skill, and write in the Evidence part of the decision brief:

- the accepted must-fix findings of each round
- the subject that these findings share, with the link of each finding on the subject. When the
  findings share no subject, say so.
- the findings that touch a fix of an earlier round

In the Options part, give the options of the challenger's comment on the PR. When no challenger
answered, give these five options, from the least work to the most:

1. split the PR
2. reduce or drop the requirement
3. simplify the implementation in place
4. fix the design document
5. authorize another round

When you recorded a smell, put its lead option first:

| The smell | Lead option |
|---|---|
| breadth | split the PR |
| concentration or a repeat on a requirement that the change does not need | reduce or drop the requirement |
| concentration or a repeat on a design decision that the design left open | fix the design document |
| concentration or a repeat on the implementation of a settled decision | simplify the implementation in place |

## Terms

- vendor: Claude, Codex or Gemini, the three coding agents that review.
- reviewer run: one session of the Claude, the Codex or the Gemini reviewer of a round on one PR
  head, other than the run of the reuse reviewer.
- round: one review of one PR head by the reviewer runs of one `--review-number`.
- `<pr>`: the number of the PR.
- `<k>`: the number of the round, such as `1`.
- the reuse reviewer: the run that `--spec-pr` adds to round 1, which asks of each part that a
  design adds whether an existing part serves the job.
- triage file: the JSON file that `yesmerge review record` reads with `--triage`, which holds the
  fields of each finding of one reviewer run.
- score: the field `score` of a finding, which the section *`score`* of `RUBRIC.md` defines.
- accepted finding: a finding that passed all three gates of *The 3-gate protocol*.
- high-risk PR: a PR for which `yesmerge complexity checkpoint` prints `high-risk PR`, because its
  feature added 10 or more to the cognitive complexity.
- end-case finding: a finding whose problem occurs only in a rare state of the code, such as a race, a
  crash between two writes, or an input that no code produces today.
- occurrence: a record that the problem of a finding happened, beyond the text that the finding
  quotes, such as a log line or an issue.
- must-fix: the stronger of the two tags that a reviewer gives a finding. The other tag is `nit`.
- score band: one of the four score bands in the table of `RUBRIC.md`, such as 7–8.
- subject: what a group of findings is about, such as a component, a requirement or a design
  decision.
- smell: a pattern in the groups of a round's findings that suggests that the change is too
  complicated, a row of the table in *The smell of a complicated change*.
- touch a fix: a finding touches a fix of an earlier round when the finding's line is among the
  lines that the commits since the head of that round changed. A finding without a line touches no
  fix.
