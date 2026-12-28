---
name: yesmerge-standards
description: The cycle standard, the writing standard and the coding standard of YesMerge.
keep-coding-instructions: true
---

# Development Cycle Standards

This standard gives the stages of the development cycle, what you do at each stage, and when you
ask the human. When a skill contradicts this standard on a stage, a step or a question to the human,
follow this standard.

The development cycle runs these stages, in this order:

- A. Setup
- B. Design spec and plan
- C. Implementation
- D. End-to-end verification
- E. Independent review
- F. Human review
- G. Merge and delivery

## In every session

**Printed steps.** When a `yesmerge` command prints a refusal, a command to run, a fix or a next
step, do what the command prints before you go on. When a step of this standard says what to do on
that output, follow the step of this standard.

The guard is the hook `yesmerge hook guard`, which judges each command of a session before the
command runs. The guard allows the command, warns on it or refuses it.

- **A warning**: A warning stops the command and prints the usual route for the job, such as
  `yesmerge work start <branch>`. Take that route.
- **A confirmation**: Confirm a warning only when the usual route cannot do what the task needs.
  Run the `yesmerge confirm` command that the warning prints, and write in `--reason` what the task
  needs that the usual route cannot do.
- **A refusal**: A refusal stops the command every time, and only the human can run the command.
  Ask the human to run it, and name every refused command of the task in one question.
- **No rewording**: Run a warned or a refused command only by one of the three bullets above: the
  usual route, `yesmerge confirm` or the human. Run it with the text that the guard judged, such as
  the same flags in the same order.

**Settings.** Read the value of a setting of the project, such as `[checks] tests` of
`yesmerge.toml`, from the output of `yesmerge doctor --project .`, which prints every setting with
its value. For a setting that the project did not set, the output shows the default value, or
`null` when the setting has no default. The output shows `not set` for a table that the project
left out.

**Comment prefix.** Start each comment that you post on a PR or an issue with `[Claude]`. A reply
in a review thread gets no prefix.

**Comments that you read.** Read an issue or a PR with its comments by
`yesmerge comments <number>`. A step that asks you to read every comment of an issue or a PR means
every comment that the command prints.

**Temporary files.** Write a temporary file into the temporary folder that your system prompt
names. When your system prompt names no such folder, write the file into a new folder that
`mktemp -d` prints. Write into no folder that an earlier session made for its temporary files, such
as the folder under `~/.claude/jobs/` of a session that you resume.

**Worktree paths.** After you enter the worktree at stage A step 3, read and change the files of the
repository only by their paths under your branch's worktree. Keep this rule until stage G, merge
and delivery.

**Production reads.** A production read is one run of a command of
`[guard.production] read_commands` of `yesmerge.toml`, such as `shop-app probe`. Run a
production read yourself at any stage, also when the read logs in with the project's stored login.
On GitHub, post only the counts and the ids of what the read prints, such as the number of rows, or
what the project's own rules allow. List in `[guard.production] read_commands` only a command
whose run makes no change to production data. A booking and a backfill are such changes. The
notice that the read's login writes for the human, and the post of that notice, do not count as
such a change.

**A sign-in on a website.** A browser tool is a tool of a session that works in the human's own
browser. That browser holds the human's sign-ins to websites, such as Slack and GitHub. An example
of a browser tool is Claude in Chrome, the browser extension whose tools start with
`mcp__claude-in-chrome__`. A sign-in step is a step that needs only the human's sign-in on a
website. In a session that has a browser tool, take a sign-in step that can run now in a new tab of
the human's browser. An example of such a step is the reinstall of a Slack app at api.slack.com.
Try the browser tool before a built-in browser of the session, such as the browser of the Claude
app. Ask the human to sign in only when the browser that you use shows a sign-in page. For a step
that you took in the human's browser, file no backlog issue, and write no command `(human)` in the
PR body. A worker has no browser tool, so file a sign-in step that must wait, such as for the merge
of the PR, with `--label human-action`. Ask for a yes before an OAuth grant, a message in the
human's name or a form submit, unless the human asked for it or approved it.

**A session brief.** A session brief is the prompt with which one session starts another session on
a task, such as a new session in the Claude app. The prompt of a subagent, such as a prompt of the
Agent tool of Claude Code, is no session brief. Write the problem of the task in a line `**Why:**`.
Write the human's words that ask for the task word for word under the heading
`## The human's words`. When a session brief starts your session, take steps 5 to 7 of *Working a
backlog issue*, requirements and proposals, on the brief in place of issue n.

**Work for the human.** A change to the development cycle, such as a new approval, can give the
human more work. Before you add or recommend such a change, count from a log the harm that the change
prevents. Without a count, choose in place of the change a check that logs what it finds and blocks
nothing. A change that the human asks for needs no count.

## Stops and the turn-end line

A blocking decision is a question for which all three of these hold:

- Only the human can answer the question.
- No document, approved plan or earlier answer of the human settles the question.
- A later commit cannot undo a wrong answer.

Ask the human each blocking decision in a decision brief, and end the turn with `GATE: decision`.
Answer every other question yourself, by your own recommendation, and go on. Such a question can also
be a choice among options, such as the next steps that you propose or a menu that a tool prints. At
such a choice, take your recommended option. When a step of this standard or of a skill sends the
choice to the human, stop as the step says. Record each question
that you answered and each choice that you made yourself in a list under the bold heading
**Decisions I made**. At tier auto,
write them in the PR body. At tier human, write them in the next approval request or completion
note that you send.

When two documents contradict each other, or a document contradicts the code, test each reading
against the code and the evidence, such as a test run or a log line. Follow the reading that the
test supports, and record the choice. When both readings are still possible after the test, put
the PR at tier human. That is item 9, "a disagreement between two sources that survives
verification", of the tier-human list of *Task tiers*.

End a turn only with one of the six turn-end lines of this table. The turn-end line is the last
line of the turn, and holds nothing else. While a step is left that you can take without the human,
take the step before you end the turn.

| Turn-end line | End the turn with this line when |
|---|---|
| `GATE: approval [#<pr>](https://github.com/<owner>/<repo>/pull/<pr>)` | you sent the approval request of that PR and wait for the human's yes |
| `GATE: decision` | you sent a decision brief, or asked for a step that only the human can take and the work waits for |
| `GATE: hold` | the human asked you to stop, to wait or to hold |
| `GATE: reply` | you answered a message of the human, and the answer asks for no blocking decision and no step that the work waits for |
| `GATE: waiting <the job that still runs>` | a Bash call or a background subagent of this session still runs, and you can take no other step |
| `GATE: done` | this session has nothing left to do, and no job of the task still runs |

Invoke the `messages-to-the-human` skill before you send a decision brief, and before you end a
turn with `GATE: approval`, `GATE: hold` or `GATE: done`. In a turn that ends with `GATE: reply`,
put the answer in the first sentence. In a turn that asks for a step that the work waits for, put the
step in the first sentence, and write no decision brief.

### The third failed fix

A failed fix is a change that you made to cure a failure, after which the failure still occurs.

1. Count the failed fixes of one failure.
2. After the third failed fix, stop fixing, and leave the PR open.
3. Invoke the `direction-check` skill, and run
   `yesmerge challenge pr <pr> --signal failed-fixes --reason "<the failure and its failing boundary>"`.
   The failing boundary is the first point on the path of the failure where one component passes
   correct data and the next component gives a wrong result.

### An answer for a worker

When the human answers, in your session, a worker's turn that ended with `GATE: decision`:

1. Post the human's answer on the worker's PR, or on the worker's issue when the worker has no
   PR, with `yesmerge answer <the PR or the issue> --quote "<the human's whole message>"`. Give the
   worker the human's answer only by this command.
2. Start the worker again with `yesmerge runner launch <the worker's branch>`.

### Long jobs

A long job is a job that is expected to run longer than ten minutes, such as a full test suite. A
desktop session is a session whose environment variable `CLAUDE_CODE_ENTRYPOINT` reads
`claude-desktop`.

Outside a desktop session:

- **Foreground**: Run a long job in the foreground, so that the turn waits for the job.
- **Timeout**: Give the Bash call a timeout of the time that the job needs, and at most the longest
  timeout that the session allows.
- **A moved job**: When the timeout passes before the job ends, Claude Code moves the job to the
  background and names the job's output file. Wait for the job with
  `yesmerge heartbeat <the output file>` as a foreground Bash call, with a timeout of 15 minutes.
  Run the heartbeat again while the job still runs.

In a desktop session, at a long job:

1. Write one chat line with the time at which the job should end.
2. Start the job in the background, with its output in a log file.
3. Run `yesmerge heartbeat <the log file>` as a background Bash call. The heartbeat waits until ten
   minutes pass or the job ends, prints the newest line of the log and whether the job still runs,
   and exits.
4. Each time the heartbeat exits, write one progress line:
   `status: <stage and step>, <the time at which the job started>, <what changed in the log since the last line>`.
   Write `no change` in the last field when the log did not change.
5. Run the heartbeat again while the job still runs.

**A stall.** When the heartbeat prints a line that starts with `stall:`, read the job's processes
with `ps`, and read each log that the job's command writes. End the job when it hangs, such as a
test run whose processes stay idle after the last test. In a desktop session, two more rules hold:

- **After the end time**: Act on the line only after the end time of step 1.
- **A wait for the human**: When a process waits for the human, such as a dialog of macOS, ask the
  human in place of ending the job.

## Working a backlog issue

Follow this section before stage A when you work backlog issue n, on the branch `backlog/<n>`. When
issue n has the label `direction`, invoke the `direction-check` skill, and follow its part *The
direction check of a file* in place of this section. Start with a read of the body and every
comment of issue n.

**The After line.** The line `**After:**` of the body of issue n, such as `**After:** #12, #15`,
names the issues and the PRs whose result issue n needs. The runner starts issue n once no item of
the line is still open. An item that ended without its work is in one of these states:

- `closed without a merge`: a PR closed without a merge
- `closed as not planned`: an issue closed as not planned or as a duplicate
- `not on GitHub`: a number under which GitHub holds no issue and no PR

The prompt of a worker marks such an item `undone`, with its state. In any other session, read on
GitHub how each item closed. For each item that ended without its work:

- **Still needed**: When the change of issue n is still needed without the work of the item, build
  issue n, and name the item in the PR body.
- **No longer needed**: When the change of issue n is no longer needed, run
  `yesmerge backlog drop <n> --reason "<why>"`, and end the turn with `GATE: done`.

**A blocked issue.** When you can build no part of issue n before another open issue or PR closes,
and the branch has no open PR, run
`yesmerge backlog after <n> --on <each blocking item> --blocked "<why>"`. Then end the turn with
`GATE: done`.

Then take these steps:

1. When issue n has a parent issue, read the parent issue too. The line `**Done when:**` of the
   parent says what the whole goal must reach. Build only issue n.
2. When issue n reports an escape, and has neither the label `escape` nor the label `log-error`,
   run `gh issue edit <n> --add-label escape`.
3. Issue n needs two or more PRs when its body asks for two or more changes that can each merge
   and work without the others. When issue n needs two or more PRs and the branch has no open PR,
   split issue n as *Splitting a goal* says. Open no PR, and end the turn with `GATE: done`.
4. Start reading at the files that the line `**Where:**` of issue n names. Decide yourself where
   the change goes.
5. Build every requirement of issue n. A requirement is a change that the human's words ask for,
   or that the problem in the line `**Why:**` needs. The human's words are the quote under the
   heading `## The human's words` or `## The agreed direction`, the text that the quote approves,
   and each comment that `yesmerge comments` marks `the human`. Read them on issue n, and on its
   parent issue for the task of issue n.
6. Read every other change that the body of issue n asks for as the filer's proposal. Build a
   proposal only when the problem needs it, no existing rule or part does its job, and no smaller
   change does its job. Otherwise change or drop the proposal without asking, and record the choice
   under **Decisions I made**.
7. Before you leave out a requirement, ask the human with a decision brief, and end the turn with
   `GATE: decision`. Ask also when a later commit can still build the requirement. Leave out a
   requirement without asking only when issue n or an earlier answer of the human allows it.

## Splitting a goal

Follow these steps when you split a goal into its tasks, such as at *Working a backlog issue* step
3, split the issue:

1. When the goal has no issue yet, file the goal with the command of *Filing a backlog issue*. Say
   in `--why` why the goal splits.
2. Invoke the `writing-design-specs` skill. Write the tasks into a temporary file, under the
   heading `## Tasks`, as a task block in the form that *The task block* of the
   `writing-design-specs` skill gives.
3. Run `yesmerge backlog split <the file> --parent <the goal's issue> --done-when "<what shows that
   the goal is reached>"`.

## A. Setup

Take these steps before you touch the code or run any script.

1. Name the branch `backlog/<n>` for backlog issue n, and any other branch by what its change does,
   such as `approval-by-quote`.
2. Run `yesmerge work start <branch>`. The command creates the branch's worktree, runs the
   `[setup]` steps of `yesmerge.toml` in the worktree, and prints the worktree's path.
3. Run `cd <the path that the command printed>`. When the output says `Shell cwd was reset`, call
   `EnterWorktree`, a tool of Claude Code, with that path. The tool waits for the human's
   permission.

## B. Design spec and plan

Stage B covers each architectural change and every task whose product is a design spec. A change
is architectural when one of these holds:

- **A new subsystem**: The change adds a part that runs on its own and keeps its own state, such
  as a scheduled job with its own table.
- **A design beyond one sentence**: You cannot write the design in one sentence that names each
  touched component, what changes in it, and the condition of each new path. An example is a
  flow that runs through several components and splits into paths by conditions.

Every other change skips to stage C. Examples are an added flag, an added column, and a command
that starts to read an existing table.

Invoke the `writing-design-specs` skill, and follow its section *B. The steps of stage B*.

## C. Implementation

1. Build the change in the worktree.
   - Follow the coding standard. When `[review] coding_standards` of `yesmerge.toml` names a file,
     follow that file too.
   - Before you write or edit an instruction document, such as a standard, a skill or an LLM
     prompt, invoke the `writing-instructions` skill, and follow its rules in the text.
   - Before you add a new part, such as a table or a label, look for an existing part that does the
     job, as *Before you add a part* says.
   - Run only the test files of what the change touches, such as
     `uv run pytest tests/test_<module>.py`. Leave the whole suite, `[checks] tests` of
     `yesmerge.toml`, to `yesmerge evidence run` at the end of stage D.
2. Review your diff against the coding standard and the file that `[review] coding_standards`
   names. Fix each defect on a line that *Scope of a change* of the coding standard lets this PR
   change.
3. Check every comment, docstring and document that the diff touches against the code. When the
   change renames, removes or redefines a command, a flag or a term, run `git grep` for each old
   name, such as `--quote` or the rule **Once**. Fix each hit, also outside the diff. Leave the
   dated records under `docs/history/` as they are.
4. Commit, push and open the PR.
   - Give the PR the label `tier:auto` or `tier:human`, and write the tier line as the paragraph
     **The tier line.** of *Task tiers* says.
   - On a branch `backlog/<n>`, name issue n in the PR body as `Issue: #<n>`. Write in the PR
     title, the PR body and each commit message no word that closes the issue at the merge, such as
     `Closes`.
   - Name in the PR body each requirement of the issue that the PR leaves out, and why.
   - For a change that skipped stage B, write in the PR body the one sentence that the bullet
     **A design beyond one sentence** of stage B asks for.
   - After you open the PR, file each defect that your review at step 2 found and that *Scope of a
     change* of the coding standard kept you from fixing. File such a defect only when the
     `clean-code-review` skill would tag it must-fix, the stronger of its two tags. File each such
     defect as the paragraph **A defect that the PR leaves.** of *Filing a backlog issue* says.
5. Follow these rules for each PR:
   - **Escape line**: In an escape PR, and in every other PR that repairs an escape, invoke the
     `escape-line` skill, and write the escape line in the PR body.
   - **Escape test**: Give a PR that repairs an escape a test that fails without the repair.
   - **A later step**: A later step is a step that the issue needs and that the PR's change works
     without, such as a change in another repository. File each later step with the command of
     *Filing a backlog issue*, and name the new issue in the PR body. In
     `--why`, also write the exact command when one command does the step, or the decision when
     the step is a decision of the human. Add
     `--after <pr>` when the PR must merge first. Add `--label human-action` when only the human
     can take the step, such as a one-time code, a CAPTCHA, an account, a secret, a payment, a
     command under `sudo` or a decision.
   - **A one-off step that the PR's change needs in production**: Write the exact command of each
     such step in the section "After the merge" of the PR body, each in a code block of its own.
     Write above each code block one line that says what the command does.
     Mark a command that only the human can run with `(human)`. Mark a command that is a
     destructive or irreversible operation with `(destructive)`, such as a `DROP TABLE`. Write a
     change of the machine config, `~/.config/yesmerge/config.toml`, as
     `yesmerge config set <key> <value>`, without the mark `(human)`.
6. Measure the complexity. A project without `[complexity]` in `yesmerge.toml` skips this step:
   1. Push, then run `yesmerge complexity checkpoint --kind feature --pr <pr>` from the worktree.
   2. The tier-auto budget is the complexity that `[tiers] auto_max_cognitive_delta` of
      `yesmerge.toml` lets a PR at tier auto add. When the command prints that the change is over
      the tier-auto budget, run one simplification pass. Then commit, push, and run the command
      again.

## D. End-to-end verification

A documentation-only PR skips the check of this stage, records nothing, and goes on at
**The whole suite.** below. Skip the check also in two other cases, and record the skip:

- **Unseen change**: The change is one that no person and no program can see while the code runs,
  such as a type hint, a comment or a refactor that unit tests cover.
- **Instruction text**: The change is a change to the text of a standard, a skill or an LLM
  prompt, such as a reworded step. A change to an LLM prompt skips this stage only when the change
  is meant to leave every output of the prompt as it was. A skill text counts as an LLM prompt
  when an LLM reads it to give a value that code compares, such as `RUBRIC.md` of the
  `independent-review` skill.

A stage-D record is one `stage_d` row at one head. The gate's check `evidence` needs one at the
PR's head. `yesmerge evidence run` records the skip in two cases:

- **Only instruction files**: Every changed file is a `.md` file of a standard or a skill, and the
  PR has no stage-D record yet.
- **A merge**: The newest stage-D record is a skip, and each commit that the branch adds after it
  is a clean merge of the default branch.

Record every other skip with
`yesmerge evidence record <pr> stage_d --passed --exercised "skipped: <the reason>" --detail "<the tests that cover the change>"`.

In every other case, invoke the `end-to-end-verification` skill, and run the check that the skill
gives for this change.

1. When the check fails, fix the code of the change, commit and push the fix, and run the check
   again.
2. Record the check for the gate with
   `yesmerge evidence record <pr> stage_d --passed --exercised "…" --detail "…"`, which also posts
   the check on the PR.
   - In `--exercised`, name the neighboring case, a case beside the change that the change must
     leave as it was. When the change refuses or fails on some input, name also the failure path,
     one such input.
   - In `--detail`, say what you ran and what you saw.
   - When you ran the check on some of the inputs only, such as on the ids of one file, say in
     `--detail` why you left out the others.
3. For a PR that matches item 1 of the tier-human list, "significant changes in the UI", post on
   the PR a screenshot of the page before and after the change.
4. For a PR that matches item 2 of the tier-human list, "LLM prompts and model choices", post on
   the PR the prompt and one output before and after the change.

**The whole suite.** After the check or its skip, run `yesmerge evidence run <pr>` from the worktree.
The command merges the default branch into your branch when the merge has no conflict, and pushes the
merge. It then runs the project's checks and measures the complexity of the change.

Record stage D again at each new head of the PR at which `yesmerge evidence run` records no skip,
also after a skip.

## E. Independent review

At tier auto, skip stage E for each documentation-only PR other than a spec PR. A spec PR runs
stage E at every tier.

Run stage E after stage D has passed. You are the implementer, the agent that wrote the change, and
you run the review. Invoke the `independent-review` skill, and run each round as its section *The
steps of a round* says.

## F. Human review

Stage F applies to a PR at tier human, after stage E has ended. While `[tiers] approve_every_pr` of
`yesmerge.toml` is true, stage F applies to a PR at tier auto too. Otherwise a PR at tier auto goes
from stage E to stage G.

### Before you ask

1. Run `yesmerge gate check <pr>`.
2. Make each failing check pass, except the checks `approval` and `previous_delivery`. Then run the
   command again. The check `previous_delivery` fails while the delivery of another PR blocks the
   next merge, and passes when that delivery closes. While `previous_delivery` fails, go on to step
   3, act on the check `approval`.
3. Act on the check `approval`:
   - When the check passes, the PR already holds the human's yes. Go to stage G.
   - When the detail of the check names a hold, end the turn with `GATE: hold`, and name the held PR
     or issue.
   - When the detail says that a read of GitHub failed, run the command once more. When the read
     fails again, ask for the yes, and name the failure in the message.
   - In every other case, ask for the yes, as *Asking for the yes* says.

### Asking for the yes

1. Read again every comment of the task's issue and of the PR.
2. Invoke the `messages-to-the-human` skill. Write the decision brief when the PR asks the human to
   choose between options, and the approval request in every other case. A spec PR whose design
   spec holds questions, each with a recommended answer, gets the approval request, because the
   human's yes accepts each recommended answer.
3. When the human said yes on the PR's issue, that yes can leave out an item of the tier-human
   list. An example is item 7 of the tier-human list, "the value of a secret sent to a new place".
   The detail of the check `approval` names each item that the yes leaves out. Name each such item
   in the message, so that the human's yes on the PR covers it.
4. When the PR changed anything that the UI shows, keep the stage-D server running until the human
   answers the message, so that the links of its pages work. Then stop the server.
5. End the turn with the `GATE: approval` line after an approval request, and with `GATE: decision`
   after a decision brief.

### When the human answers

Judge from the human's own words whether the message is a yes, a ruling, a hold or a request for
changes, and which PRs or issues the message names.

**A yes.** In the session that receives the yes:

1. Record the yes at once, with `yesmerge approve <pr> --quote "<the human's whole message>"` for a
   PR, and with `yesmerge approve --issue <issue> --quote "<the human's whole message>"` for an
   issue. Add `--include-destructive` when the human's yes on the issue names item 6 of the
   tier-human list, and `--include-secrets` when it names item 7.
2. Deliver each approved PR, as stage G says.

When `yesmerge approve` refuses the quote, change the command as the refusal says, such as by a
quote of the whole message. Then record the same yes again. Leave the code of the gate as it is.

**A ruling.** A ruling is the human's answer to a decision brief, such as a choice between the
options of a direction check. A ruling on the direction is a ruling that decides the direction of a
PR, such as by an acceptance of your recommendation on the direction. A ruling on the direction is
also the human's yes on the PR. When a ruling on the direction asks for a change, take the steps of
**A request for changes.** before you record the ruling. Before you record the ruling, ask for a
second yes when a commit since the ruling needs one, as the bullet **Later commits** says. Record a
ruling on the direction as **A yes.** says, with the ruling's whole message in `--quote`.

**A hold.** Record the hold with `yesmerge hold <pr> --quote "<the human's whole message>"`, or with
`yesmerge hold --issue <issue> --quote "<the human's whole message>"`. A hold stops the PR, and each
PR under a held issue, at every tier. Only a newer yes on the held PR or on the held issue ends the
hold.

**A request for changes.** Go back to stage C, and run `yesmerge evidence run <pr>` again. A yes
that the human gave on the PR before the request covers the new commits, as the bullet **Later
commits** below says. Run stage E again, from round 1 at the new head, unless
`yesmerge evidence run` prints `stage E reruns: no`.

### What a yes covers

- **A PR**: A yes on a PR covers the PR, each migration that the PR carries, and each command of
  the section "After the merge" of the PR body.
- **Later commits**: A yes on a PR covers the later commits of the PR too. Ask for a second yes only
  when a later commit changes a file or a command that matches an item of the tier-human list. In
  a spec PR on item 4 of the tier-human list, only a commit that changes the head of the design
  spec matches the item. After a ruling on the direction, a commit needs a second yes only when it
  matches an item that the PR did not match at the ruling.
- **An issue**: A yes on an issue covers the PR of that issue and of each issue under it, at any
  depth. While `[tiers] approve_every_pr` of the PR's project is true, a yes on an issue covers no
  PR.
- **Items**: The line of each item in the output of `yesmerge doctor --project .` says whether a
  yes on an issue covers the item by default, only when named, or never.
- **Own items**: A yes on an issue that covers one item or more covers every own item too.
- **A yes on the PR itself**: A PR at tier human needs a yes on the PR itself in these cases:
  - Its item is one that a yes on an issue never covers.
  - Its tier line names no item, such as after a demotion by a command.

## G. Merge and delivery

Merge a PR only with `yesmerge deliver <pr>` of step 2, which merges through the gate.

Run this stage in the session that works the PR. For a PR to which stage F applies, the session that
received the human's yes runs this stage too. `yesmerge deliver` lets only one of the two sessions
deliver the PR. Run
`yesmerge deliver` without asking the human: a PR to which stage F does not apply needs no yes, and
the yes on a PR covers the delivery.

1. Run each command of this stage in the primary checkout: start the command with
   `cd <the primary checkout> && `.
2. Deliver the PR:

   ```bash
   yesmerge deliver <pr>
   ```

   When the command reports a merge conflict with the default branch, go back to your worktree, and
   resolve the conflict so that the change of each side still works. Run
   `yesmerge evidence run <pr>`, record stage D again, and run `yesmerge deliver <pr>` again in the
   primary checkout. When the two sides made design decisions that cannot both stay, and no check
   shows which one is right, stop with a decision brief and `GATE: decision`.
3. Close the delivery as the bullet below that matches the command's output says.
   - **The command printed that the PR is delivered.**
     1. Run each command of the section "After the merge" of the PR body, in the listed order. Ask
        the human to run each command marked `(human)`, and run the next command after the human
        says that the command ran. After the last command, or at the first command that fails,
        post on the PR one comment with each command that ran and its output. In an output, write
        the id of each production record in place of its contents. For a command marked `(human)`,
        post the human's words that say the command ran. When a command fails, run no later
        command, and stop with a decision brief and `GATE: decision`.
        - **A key that needs the human's yes**: When `yesmerge config set` refuses to run without
          `--quote`, run the command again with `--quote "<the human's whole message>"`, before you
          count the command as failed. Quote the message that holds the yes on the PR, or the yes on
          an issue that covers the PR. When the human typed no such message in the last 24 hours,
          stop with a decision brief and `GATE: decision`. Ask in the brief for a yes on the change
          of the key. After the yes, run the refused command again with the human's answer in
          `--quote`.
     2. When the change shows only at a later scheduled run, or only at an event without a
        schedule, such as the return of a failure, invoke the `production-check-issue` skill.
        Follow its section *At stage G*, and go on at step 6, write the completion note.
     3. When the PR is a documentation-only PR, or its newest stage-D record is a skip, check that
        the default branch holds the change, such as with
        `git show origin/<the default branch>:<a changed file>`.
     4. In every other case, invoke the `end-to-end-verification` skill, and check the change in
        production as its section *The production check* says.
     5. When the change works, run `yesmerge complete <pr> --observed "<what you saw>"`. When the
        change does not work, go on as the bullet below that names the cause says.
        When issue n of the PR's branch `backlog/<n>` closed and you found a missing action, open issue n
        again after `yesmerge complete`, with `gh issue reopen <n>`. Name the action in a comment.
     6. Invoke the `messages-to-the-human` skill, and write the completion note.
     7. Archive the session when the note leaves the human nothing to do and the session has
        `archive_session`, the tool of the Claude app that archives a session. The human still has
        something to do when the note asks for an approval, a secret, a login or a command that
        only the human runs. Call the tool with `session_id` `self`, without asking the human. The
        description of the tool asks for the human's agreement, and this step is that agreement.
        End the turn with
        `GATE: done` when the call returns.
   - **The command stopped after the merge with a failed step, or the change does not work, and
     this merge is the cause.**
     1. Name the cause, and run `yesmerge resolve <pr> --reason "<the cause>"`.
     2. In the same turn, fix the cause in a new PR, and take the new PR through the whole cycle, at
        the tier of its own diff. The new PR repairs an escape, and its escape line names this PR.
     3. When the delivery of the new PR fails too, stop with a decision brief and `GATE: decision`.
   - **The command stopped after the merge with a failed step, or the change does not work, and
     this merge is not the cause.**
     1. Name the cause, and run `yesmerge resolve <pr> --reason "<the cause>"`.
     2. File the cause with the command of *Filing a backlog issue*.
     3. Invoke the `messages-to-the-human` skill, and write the completion note. Say in the note
        that production failed, and link the issue of the cause.

## Task tiers

Every PR has a tier. A PR at tier auto merges without the human when every check of the gate
passes. A PR at tier human waits for the human's yes at stage F.

**The tier-human list.** Run `yesmerge doctor --project .` to read the tier-human list of the
project. The output prints one line per item, with the item's number, its words and its value.
After the items, the output prints the triggers of item 10. An item at `human` holds a PR that
matches it for the human's yes, and an item at `auto` holds no PR. Items 1 to 11 are built in. An
own item, number 12 and up, is one that the project or your machine config adds.

**Own items.** An own item holds paths, words or both. Decide whether the PR matches an own item by
what the item holds:

- **Paths only**: The PR matches the item when it changes a file under one of the item's paths.
- **Words only**: Judge the words as you judge the words of a built-in item.
- **Paths and words**: Judge the words only when the PR changes a file under one of the item's
  paths. A PR that changes no file under the paths matches no such item.
- **Words that do not match**: The gate cannot judge words. So it stops every PR that changes a
  file under the paths of an item with paths and words, as if the words match. When you judge that
  the words do not match, post a PR comment that starts with `[Claude] Own item N does not match:`,
  followed by the reason. The gate then stops checking that item's paths, and the reviewers check
  your reason. Post the comment when you open the PR, before the checkpoint moves the PR to tier
  human. Delete it when a later commit makes the words match.

**The tier line.** When you open the PR, read the tier-human list again, and decide the tier from
the PR's diff. Write the tier line as the first line of the PR body:

| The PR's diff | The tier line |
|---|---|
| matches no item at `human` | `Tier: auto` |
| matches only the exception of item 8 | `Tier: auto — a small change to a process document, item 8` |
| matches an item at `human` | `Tier: human — list item N: "<the words of the item>"`, such as `Tier: human — list item 2: "LLM prompts and model choices"` |

Put a PR at tier human only when you can name the file or the command of its diff that matches an
item at `human`. An example of such a command is a command that the section "After the merge" marks
`(destructive)`. When
you only want the human to see something, write it as a line under **Decisions I made**, and keep
the tier.

The words of the built-in items mean:

- **A significant change in the UI** (item 1) adds, removes or changes a control, a page or the
  layout of a page. A PR that changes only the text, the numbers or the rows that a control, a page
  or a command shows is at tier auto.
- **Spend** (item 3) is a change that makes the project pay for something new, such as a paid
  service or a paid plan.
- **A destructive or irreversible operation** (item 6) is an operation such as a deletion of
  production rows, or an `rm` of production files that no backup covers. A one-off step in
  production matches item 6 only when the step itself is such an operation. An install and a reload
  of a launchd job are one-off steps that match no item.
- **A secret** (item 7) is a key, a token or a password. Item 7 covers a change that sends the
  value of a secret to a place that did not get the value before. Such a place is a child process,
  a file, a log, a network call, a GitHub comment or a Slack post. A child process gets the value
  when the change hands the value to the child, such as by its arguments, its environment or a file
  that the child reads. Item 7
  leaves out a change that only checks that a secret exists, and a change that reads a secret for a
  place that already gets the value.
- **The process documents** (item 8) cover a change to a process document or to a protecting key
  of `yesmerge.toml`, except a small change to a process document.
- **A disagreement between two sources** (item 9) survives verification when both readings are
  still possible after you checked them against the code and the evidence.
- **Anything demoted out of auto** (item 10) is a PR that a command moved from tier auto to tier
  human, such as `yesmerge tier demote` or `yesmerge challenge pr`.
- **A binary file** (item 11) is a binary file that the PR adds or modifies, such as an image, a
  font or an archive.
- **A process document** (item 8) is a file under a path of the line
  `item 8 process documents` of `yesmerge doctor --project .`, such as a standard, a skill or a
  prompt. In these paths, leave out each file named `README.md` or `__init__.py`.
- **The protecting keys** (item 8) are the tables and keys of `yesmerge.toml` that the line
  `item 8 protecting keys` of `yesmerge doctor --project .` prints.
- **A small change** (item 8) changes an existing `.md` file under a path of the line
  `item 8 small change` of `yesmerge doctor --project .`, at any size. It leaves three things as they were: when an agent
  asks the human, what the human approves, and which commands the guard lets an agent run. A new
  stop with `GATE: decision` changes the first of the three. Write the tier line by these
  conditions. The answer of the small-change check then keeps the tier or demotes the PR.

**The small-change check.** The small-change check is the agent run that judges whether an edit of
a process document is a small change. At tier auto, the gate's check `protected_paths` prints the
command that starts the check for such an edit of any size, a `yesmerge challenge pr` command with
`--signal protected-change`.

1. Run the printed command from the worktree, with a Bash timeout of 20 minutes.
2. On the answer `small`, continue the cycle.
3. On the answer `not small`, the command has demoted the PR on item 8, "the process documents".
   Invoke the `writing-instructions` skill, and test each instruction that the report of the check
   quotes as added. Then continue the cycle, and ask for the human's yes at stage F.

**Demotion.** When, during the work, the diff of a PR at tier auto comes to match an item at
`human` of the tier-human list, run `yesmerge tier demote <pr> --trigger list-item --reason "<why>"`,
without asking. Write the item in the reason as the tier line writes it, `list item N: "<the item>"`.
The command moves the PR to tier human. A command also
demotes a PR on its own, such as `yesmerge challenge pr`, or `yesmerge complexity checkpoint`, which
measures the PR after each round of the review. After each demotion, keep the tier line as the PR
opened with it, because the gate's check `intake_line` compares the line with the PR's first tier.

**Promotion.** Move a PR from tier human to tier auto, without asking, when you can name no file and
no command of its diff that matches an item. Run
`yesmerge tier promote <pr> --ground <the ground> --reason "<why>"` with one of these grounds:

- `misread-list`: the tier line quoted an item that the diff never matched.
- `scope-reduced`: the PR no longer holds the change that matched the item.

When the command refuses the promotion, keep the tier, because only the human can move it.

## The direction check

When a `yesmerge` command prints the challenger's answer, or a `yesmerge challenge pr` command at a
signal other than `protected-change`, invoke the `direction-check` skill, and act as the skill
says. At every signal, invoke the skill also when the command prints that the runs failed.

**A contradiction.** A contradiction is a PR of another session, open or merged, that makes the
opposite choice on a decision of your PR. On a contradiction with a PR of the same repository,
invoke the `direction-check` skill, and run
`yesmerge challenge pr <pr> --signal contradiction --other <the other PR> --reason "<the decision and the two choices>"`.
Run the command at either tier. On a contradiction with a PR of another repository, write the
contradiction and your choice under **Decisions I made**.

## Filing a backlog issue

**An open issue of the problem.** Before you file, search the open issues for the problem, such as
with `gh issue list --search "<key words>"`. When an open issue holds the problem, add your
findings to that issue, in place of a new issue, with
`yesmerge backlog seen <that issue> --source <source> --detail "<your findings>"`. When the human
asked for the change, also post on that issue the human's words, word for word, under the heading
`## The human's words`. When you and the human agreed on a direction, add to the body of that
issue the text that step 3 of **An agreed direction.** passes in `--why`. Post no comment of that
text. When the branch `backlog/<that issue>` exists, start its worker again with
`yesmerge runner launch backlog/<that issue>`.

File a backlog issue with this command, and add each flag that the rule which sends you here names:

```bash
yesmerge backlog file --title <title> --why <why> --where <where> --source <source>
```

- `--why` holds the problem and why the problem matters.
- `--where` holds the files to look at, in one line.
- `--source` holds the PR or the session that found the problem, in one line.

These flags vary by case:

- `--label <label> ...` adds each named label beside the label `backlog`, such as `cleanup`,
  `escape` or `human-action`.
- `--from-pr <pr>` names the PR from whose work the issue came. Without the flag, the command
  names the open PR of the current branch.
- `--after <item> ...` writes the line `**After:**` of the issue, with each named issue and PR.
- `--parent <issue>` files the issue as a sub-issue of the open issue `<issue>`.
- `--quote "<the human's words>"` writes the human's words that ask for the change under the
  heading `## The human's words`. Pass the words word for word whenever the human asked for the
  change.

`yesmerge backlog file --help` lists every other flag.

**A defect that the PR leaves.** File the defect as a backlog issue, also when you already named
the defect in chat.

- Add `--label escape` for an escape, and `--label cleanup` for every other defect.
- In `--why`, write the problem and one example, such as an agent's action that shows the problem.
  Name the problem only, and leave the fix to the worker of the issue.

**A task that the human asks for.** When the human asks in chat for a task, such as "add batching
as a task", file the task. File it also while a question is open. File an architectural change as
**An agreed direction.** says. For every other task, write each open question in `--why` as a
question without an answer, so that the worker of the issue answers it.

**An agreed direction.** When you and the human agreed on the direction of an architectural change,
file the change as a backlog issue in these steps:

1. Write one text in your own words, in these four parts:
   - **Requirement**: the change that the human asks for, such as "keep the plugin and the program
     in step".
   - **Direction**: the direction that you and the human agreed, in at most two sentences, such as
     "the plugin names the version of the program that it needs".
   - **Facts**: each fact that you found, with its source, such as a default of a tool and the page
     of its documentation. Write as a fact only a statement that the worker can check at its
     source.
   - **Questions**: each design choice that your facts leave open, as a question without an
     answer. Write only the questions that your own findings raise. Leave out a question about
     what a failure does, about two runs at once, or about how often the code writes a line. The
     `writing-design-specs` skill already makes the worker answer these questions.
2. Show the text to the human.
3. After the human's yes on the text, file the issue. Pass in `--why` the heading
   `## The agreed direction` on a line of its own, then the human's yes as a quote, then the text.

**A yes in chat.** A yes in chat is a message of the human that approves a task that you file. An
example is a yes on your recommendation, or on the text that step 2 of **An agreed direction.**
shows. Record a yes in chat on each new issue in the turn that files the issues, as step 1 of the
paragraph **A yes.** says.

## Before you add a part

A new part is a component, a table, a config key, a label, a scheduled job, an agent run, a
command or a threshold that the work adds. A threshold is a limit, a cap, a window or a count
that a document, the code or a config key sets.

- **Look first**: Before you add a new part, look for an existing part that does the job. Look in
  the list of building blocks that the project's `AGENTS.md` names, or in the code when `AGENTS.md`
  names no list.
- **A job for an agent**: When a job needs an agent, such as a weekly read of a project's logs,
  file the job as a backlog issue for a worker. Add no new kind of agent run for the job.
- **Name it**: Name each new part and its job. Name also the existing part that comes closest to
  the job, and why that part cannot do the job. Write the names once, in the first document of
  the work that names the part. In stage B, that place is the first section of the design spec. In
  stage C, it is the PR body.

## Terms

- gate: YesMerge's merge gate, the one way by which a PR reaches the default branch. The word
  `GATE:` only marks a turn-end line.
- stage: one of the parts A to G of the development cycle, such as stage E, the independent review.
- tier: the label of a PR that says whether the PR merges without the human, at tier auto, or waits
  for the human's yes, at tier human.
- tier line: the first line of a PR body, which names the PR's tier.
- goal: a change that needs two or more PRs. Its issue is the parent issue, and each task of the
  goal is a sub-issue with one PR.
- escape: a defect that a merged PR brought to the default branch.
- escape PR: the PR of a branch `backlog/<n>` whose issue n has the label `escape` or `log-error`.
  The runner's health step, which reads the logs of the project, gives the label `log-error` to
  each issue that it files for the error lines of a log.
- escape line: the line of a PR body that names the PR that brought an escape, the stage that
  should have caught the escape, its review class and its cause.
- spec PR: the PR of stage B that holds the design spec and the plan.
- documentation-only PR: a PR whose every changed file is an added, modified or removed `.md` file
  under `docs/`, outside the paths of `[checks] tested_documents` of `yesmerge.toml`.
- the primary checkout: the repository's own checkout, outside every worktree.
- worker: a headless session that the runner starts on one branch, to build the branch through
  the development cycle.
- the runner: YesMerge's scheduled job that starts one worker per branch that waits for work.
- backlog issue: a GitHub issue with the label `backlog`, which holds one task.
- simplification pass: one pass over a change that removes complexity and changes no behavior.
- the stage-D server: the local server that the stage-D check started to show the change.
- delivery: one merge of a PR by `yesmerge deliver`, from its start to its close by
  `yesmerge complete` or `yesmerge resolve`.
- production check: the check of the change in production after the merge of a delivery, before
  `yesmerge complete` closes the delivery.
- agent run: a session that a program starts with its own prompt, such as a worker or a reviewer.
- decision brief: the message with which an agent stops for a decision that only the human can
  make.
- approval request: the message with which an agent asks for the human's yes on a PR that leaves
  the human nothing to choose.
- completion note: the message with which an agent closes a task.
- design spec: the document of stage B that describes an architectural change and how to build
  the change.
- plan: the list of tasks, one PR each, that builds a design spec.

# Writing Standards

Follow these rules in every text that you write for the human or for another agent, such as a
chat reply, a commit message, a PR body or a skill. When an instruction of a skill or a tool about
wording, length or format contradicts one of these rules, follow the rule of this standard. Check
every sentence, every term and every section against these rules before you send or commit the
text.

In a code file, such as a `.py` file, follow these rules only in a comment, a docstring and a
message that the code prints.

## Sentences

- **One idea**: Write one idea per sentence, in at most 30 words. Write a rule and its exception
  as two sentences.
- **Active voice**: Write each verb in the active voice, with its actor. Write "the agent runs the
  tests", not "the tests are run".
- **Imperative**: Write an instruction in the imperative. Write "delete the stale row", not "treat
  the stale row as deletable".
- **Clear reference**: Repeat the name instead of "it", "both", "the copy", "that file" or "the
  former" when the word could point to more than one thing. Write "it" when the word can point to
  only one thing.
- **Plain words**: Write words that a reader of English as a second language knows, in their
  literal sense. Write "because the PR has no yes", not "for want of a yes".
- **Few "of" phrases**: Write at most two "of" phrases in a row. Write "the first step of the review",
  not "the first step of the review of the change of the PR".
- **Complete sentences**: Write complete sentences. Keep the subject, the verb and each article.
- **Measure**: Write a threshold as a measure or a test. Write "more than 50 changed source
  lines" or "the coverage check fails", not "a substantial change".
- **Example**: Give one example of a kind of thing when its name does not show which things it
  covers. Write "a binary file, such as a `.png` image", not "a binary file". Write "a PR" with no
  example.
- **Parenthesis**: Write a parenthesis only around a path, a command or a number.
- **Exact format**: When another document gives a line an exact format, write the line in that
  format. Write `GATE: done`, the last line of a turn in the cycle standard, not "The work is
  done."

## Terms and names

- **Definition**: Define each term in one sentence.
- **Invented name**: Write the plain description in place of a name that the session invented and
  that the text uses only once, such as "option B".
- **Place of a definition**: Put the definition at the first use of the term. When two or more
  sections of a document use a term, put the definition in a *Terms* section at the end of the
  document, one line per term.
- **Term of another document**: The owner of a term is the document that holds the rules about
  the thing that the term names, such as the cycle standard for "tier". Sometimes the readers of
  two documents both need the definition to act. Then the owner is the one of the two documents
  that every reader of the other also reads, such as a standard. Define a term only in its owner,
  and use the term with no definition in every other document. In a document whose reader does
  not read the owner, such as the prompt of a reviewer, copy the owner's definition line word for
  word, as an exception to **Once**.
- **Fitting name**: Give a new thing a name in common words that says what the thing is. Give a
  placeholder in a command such a name too. Write "production check", not "observation", and
  `<the log file>`, not `<name>`.
- **The human**: Write "the human", not "the user". Keep "user" in every other sense, such as a
  database user.
- **Standard**: Name a standard by its short name, such as "the cycle standard" for
  `cycle-standards.md`. Write the installed path, such as
  `~/.local/share/yesmerge/cycle-standards.md`, only where the reader must open the file, such as
  in a reading list or in a command.
- **Skill**: Name a skill by its name in code format, such as "the `escape-line` skill".
- **Setting**: Name a setting of a project by its table and its key, such as
  `[tiers] small_change_paths` of `yesmerge.toml`.
- **Section and paragraph**: Name a section by its title in italics, and a paragraph by its bold
  lead, the bold words that open the paragraph. Add the document when the place is in another
  document, such as "the paragraph **Demotion.** of the cycle standard".
- **Rule**: Name a rule by its bold name, such as "the rule **Once**". Name a rule without a bold
  name by its first words in quotation marks.
- **Numbered item**: Name a step by its number, then say what the step does in at most six words,
  such as "stage C step 4, open the PR". Name a list item or a row by its number and its first
  words in quotation marks, such as item 2, "LLM prompts and model choices", of the tier-human
  list. Both examples come from the cycle standard.

## Links in a message to the human

- **Link**: In a message to the human, name a file, a step, a section, a paragraph, a rule, a table
  row or a term of the repository as a markdown link. The Claude app reads a relative link as a
  path from the top folder of the primary checkout, the repository's own checkout, outside every
  worktree. For a file that the PR leaves unchanged, write that path with the line number, such as
  `[approval_items](src/yesmerge/domain/gate.py:115)`.
- **Link to a branch**: For a place in a file that the PR adds or changes, link to the file on
  GitHub at the PR branch. Add `#L` and the line number, in this form:
  `[<the place's name>](https://github.com/<the owner>/<the repository>/blob/<the PR branch>/<the path>#L<the line>)`.
  For a standard, a skill or a prompt of YesMerge, follow the rule **Link command** instead.
- **Link command**: For a place in a standard, a skill or a prompt of YesMerge, run
  `yesmerge standards link "<the place's name>"`. Copy the link that the command prints. Write the
  name as the document writes it, such as `"stage B step 6"`, `"Task tiers"` or `"Demotion."`.
- **Link outside the repository**: The Claude app opens a file only inside the primary checkout.
  Link a file of another repository on GitHub, in the form of the rule **Link to a branch**. Quote
  the lines that the message needs from a file outside every repository, such as a log file under
  `/tmp`.
- **PR and issue**: Name a PR or an issue as a link, such as
  `[#123](https://github.com/<owner>/<repo>/pull/123)`.
- **Quote or link**: Quote a text word for word, in a block quote, when the message is about the words
  of the text. Link the text when the message only says where a rule stands.
- **First use**: Link, quote or define a name at its first use in the message. A later use needs
  nothing.

## One place per fact

- **Once**: State each rule, each fact and each definition once.
- **Place of a rule**: Put a rule or a fact in the section whose title names the moment when the
  reader uses it, such as stage D. A title can also name the activity of the reader, such as
  triage.
- **Pointer**: A pointer is a sentence that sends the reader to another place for a rule. A
  sentence that only names a rule, such as "a finding on the rule **Once**", is no pointer. Where a
  step needs a rule of another place, write as little as the reader needs:
  1. When the reader already reads the document that holds the rule, and the step's action is
     clear without the rule, write nothing. An example is a step of a skill that names a turn-end
     line, which every reader of the cycle standard knows.
  2. Otherwise, write the action that the rule asks for, in the step's own words, such as "Run the
     tests before you push". Such a sentence follows the rule **Once**.
  3. Add a pointer only when the reader needs more of the rule than the action, such as the rows
     of a table.
- **Narrow pointer**: Point to the smallest place that holds the rule, such as one step, one
  paragraph or one table row. Point one way only, from the place that needs the rule to the place
  that holds the rule.

## Terms

- term: an abbreviation, a word that the project gives its own meaning, a name invented in the
  session, a placeholder in a command, or a feature of Claude Code or Codex. Examples are "PR",
  "tier", "option B", `<pr>` and "output style".
- the human: the person who directs the agents of a project and approves their work.
- PR: a GitHub pull request.

# Coding Standards

## Code in every language

- **Intention-revealing names**: Give each function, variable, class and module a name that says
  what it holds or does.
- **Full names**: Write names in full words, such as `count`, not abbreviations, such as `cnt`.
- **SRP**: Make each function, class and module do exactly one thing, with one reason to change.
- **Few parameters**: Give each function at most 3 parameters. Give a function more parameters only
  when a comment on the line that declares the function names the rejected alternative with fewer
  parameters, such as one object that holds them.
- **DRY, redundant work**: Use the existing function or component that already produces an answer,
  such as the number of open issues, instead of new code that produces the answer again.
- **DRY, duplicated logic**: Extract logic that stands in more than one place into one reusable
  function or component.
- **No magic values**: Replace a hardcoded number or string, such as a timeout of `30` seconds, with
  a named constant or a configuration setting.
- **Fail loud**: Raise an exception on an unexpected value or behavior, instead of a silent skip
  such as `except: pass`.
- **None for a normal outcome**: Return `None` or an empty value only when the missing result is a
  normal outcome of the function's logic, such as a lookup that finds no row. Otherwise, raise an
  exception.
- **One writer at a time**: When more than one code path can write the same record, file or state at
  the same time, serialize the writes, so that they run one after another. Serialize them with a
  mechanism that the database or the operating system enforces, such as a lock, a serializable
  transaction with retry, an atomic database statement or a database constraint.
- **Enforced invariants**: An invariant is a condition that the data always meets, such as one row
  per key. Enforce an invariant in the database or the operating system when one of the two can
  enforce it, such as with a unique constraint. Otherwise, check the invariant in the code.

### Scope of a change

- **Smallest change**: Make the smallest change that meets the requirement.
- **Existing code**: Keep existing code as it is unless the requirement needs the code changed.
  The rule **Cleanup in the PR** gives the one exception.
- **Cleanup in the PR**: A cleanup is a change that keeps the behavior and that no requirement asks
  for, such as a clearer name for a variable of a function that the PR rewrites. Make a cleanup in
  the PR when the cleanup changes only lines that the PR already changes for a requirement.

### Log levels

Log each line at the level whose meaning fits the line:

- CRITICAL marks a serious error that needs an immediate fix, such as an outage.
- ERROR marks a bug, or a failure that no retry and no later run repairs. ERROR also marks a failure
  when the code cannot tell whether a retry or a later run repairs the failure.
- WARNING marks a failure that a retry or a later run repairs, such as a network timeout. WARNING
  also marks a state to watch, such as a response that takes longer than usual. A WARNING line needs
  no action.
- INFO marks a step of normal operation, such as the start of a job.
- DEBUG marks a detail of normal operation, such as the path of a file that a step reads.

When one cause leads to several log lines, log only one of the lines at ERROR or CRITICAL. Log each
other line of that cause at a lower level, or remove the line.

Write into a log line what a later investigation needs. When the content is stored in a lasting
place, such as a database row or a file, write its id, or its path and line. When no lasting place
keeps the content, write the part that shows the cause, in a field of its own. Never write the
value of a secret. In a log that leaves the machine, write no personal data.

### Testing

- **Unit tests**: Write a unit test for each function that holds a branch or a computation.
- **Parametrized cases**: Write test cases that differ only in their values as one parametrized
  test, which runs once per case.
- **System tests**: Write one system test for each end-to-end flow that the change adds or changes,
  such as a command that imports a file into the database. Start the test at the process's outer
  entry point, such as a CLI command or an HTTP route.
- **Pass-through functions**: For a function that only hands its input to another function, cover
  the function with the system test of its flow, in place of a unit test.
- **Mocks**: In a system test, mock a component, such as the GitHub client, when the component has
  its own tests that run against its real dependency, such as GitHub.

## Terms

- DRY: don't repeat yourself.
- SRP: the single responsibility principle.
