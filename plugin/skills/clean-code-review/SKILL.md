---
name: clean-code-review
description: >-
  Use when you review a pull request, code, a design spec, a plan or an instruction document, such
  as a standard, a skill or an LLM prompt. The skill says how a reviewer reads, what counts as a
  finding, and how to write and tag a finding.
---

# Clean-Code Review

As a reviewer, such as a session that `yesmerge review launch` started, leave the branch as it is:
make no edit, no commit and no push.

## Reviewing code

- **First-time reader**: Read the changed lines and the modules that hold them from top to bottom,
  as a reader who sees the code for the first time.
- **Clear on its own**: Report code that you understand only after you read the whole module.
- **Readers and callers**: Read each place that reads or calls a value, a state or a text that the
  diff changes, also outside the diff. An example is each reader of a changed table column. Check
  each such place against the row `Wrong result` of the table below.
- **Failed calls**: For each new call that leaves the process, such as a `gh` call or a network
  request, find what the code does when the call fails. Check that behavior against the row
  `Wrong result` and the rule **Fail loud** of the coding standard.
- **The coding rules**: Check the code against each rule of the coding standard, and of the file
  that `[review] coding_standards` of `yesmerge.toml` names, where no linter checks the rule.
- **The table**: Check the code against each row of this table. The row's name is the finding's
  Principle.

| Principle | The problem | The fix |
|---|---|---|
| Does what it says | The code's behavior differs from its name, its docstring or the intent that the PR states. | Rename to match the behavior, or change the code to match the intent. |
| Wrong result | A caller of today gets a wrong result, an exception or a lost write from the changed code. Name the input or the failing call that such a caller produces. | Change the code so that the caller gets the right result. |
| Fits the requirement | The diff does more than the task's requirement asks. | Cut the extra code. |
| Fits the requirement | The diff does less than the task's requirement asks. | Add what the requirement asks. |
| Fits the requirement | The diff leaves code that nothing calls. | Delete that code. |
| DRY, redundant work | New code produces an answer, such as the number of open issues, that an existing component already produces, whatever source the new code reads and whatever type it returns. The existing answer meets what the new code needs, such as how recent the answer must be. | Delete the new code and read the existing answer. Name the existing component, and the function or the table that holds its answer. |
| Reinvented part | The diff adds a new part, such as a label, and an existing part does the job, such as a label that already marks the same state. | Use the existing part, and name it. |
| Checks stay strong | The diff weakens a check that YesMerge runs before a merge, such as a test of `[checks]` of `yesmerge.toml`. The check now passes a change that the check failed before, and the task's requirement does not ask for a weaker check. The row covers a change to the check itself, and a change to a file or a value that the check reads or runs, such as a test fixture or a coverage threshold. | Restore the check. |
| Test proves the change | A test that the diff adds for its change also passes without the change, such as a test whose assertion holds on the default branch. | Change the test so that it fails without the change. |
| Test decides alone | The result of a test depends on the wall clock, the load of the machine, a fixed wait, such as `time.sleep(1)`, or the order of the fixtures or the tests. | Set the clock in the test, wait on the condition, or set up each fixture that the test reads. |
| Model id from YesMerge | The diff writes a model id that YesMerge gives a session, such as the model of a reviewer run, as a literal string. | Read the id from `yesmerge model <role>`. `<role>` is a name that `yesmerge model --help` lists, such as `claude-strong`. |

- **Sibling sites**: For each finding, check the other places in the PR's files that do the same
  thing, such as the other calls of the same function. Name in the finding's Problem part each such
  place that has the same problem.

## Reviewing a document

A document is a design spec, a plan or an instruction document. An instruction document is a
standard, a skill, an LLM prompt, `AGENTS.md` or `CLAUDE.md`. Follow the two sections below in
their order.

### The reader's walk

- **Whole document**: Read each changed document from its first line to its last, as the agent or
  the human that the document is for. Use only what that reader knows at each line. Run none of
  the document's commands.
- **Each step**: At each step and each rule, name for yourself the action of the reader. Then find
  the place where the document gives the reader what the action needs.
- **Report**: Report each place where the reader cannot act, acts wrongly, or needs a thing that
  the document gives only later, such as a term that only a later section defines. Write the
  Principle of such a finding as `Reader can follow`.

### The checklist

- **Invoke**: Invoke the skill whose section *Checklist* fits the kind of document: the
  `writing-design-specs` skill for a design spec or a plan, the `writing-instructions` skill for an
  instruction document.
- **Each row**: Check the document against each row of that *Checklist*. The row's name is the
  finding's Principle.

## What counts as a finding

- **A problem of today**: Report a finding only when it names a problem that the code or the
  document has today. Leave out a problem that only a later change could bring, such as a loop
  that turns slow on a list longer than any list of today.
- **A case that happened**: On a document, report that a rule misses a case only when a log, a
  commit or an issue shows that the case happened. For example, leave out a finding that a rule
  misses a value of `yesmerge.toml` that no project holds.
- **The simplest fix**: Propose an abstraction, an indirection or a new part only when no simpler
  fix removes the problem. Examples are a new base class and a new wrapper function.

### A defect outside the diff

A defect outside the diff is a defect that the default branch already has, and that the diff
neither introduced nor made worse.

- **Blame**: Before you report such a defect, check that the PR's diff neither adds nor changes its
  line.
- **Cleanup**: Report such a defect when its fix changes only lines that the diff already changes.
- **Must-fix only**: Report every other such defect only when *Writing a finding* gives its finding
  the tag **must-fix**. Start the Problem part of its finding with `Outside the diff:`, the defect's
  path and its line.

## Writing a finding

Write each finding as its tag and three parts:

1. **Principle**: for example `Checks stay strong` or **Once**.
2. **Problem**: what goes wrong today. Quote the line or the symbol.
3. **Fix**: for code, the change to the code. Add a code snippet when you know the exact code of
   the fix. For an instruction document, write what the reader must do after the fix, or which text
   must go, and leave the new words to the author of the change.

- **Fix at the cause**: When the problem comes from the requirement or the design, write as the
  Fix the part of the requirement or the design decision to change. An example is a
  rule of the design spec that leaves a case open, so that each fix of the code covers one more
  case.
- **Proof of a deletion**: In a finding on code that nothing calls, show that nothing calls the
  code and that the requirement does not name the code's behavior.
- **Writing standard**: Write the breaks of the writing standard's *Sentences* and *Terms and
  names* in a file as one finding, with the Principle `Writing standard` and each break's line.
  Give a break of another section, or one whose fix changes the reader's action, its own finding,
  whose Principle is the rule's bold name, such as **Once**.

The tag is **must-fix** or **nit**.

- **Code**: Tag **must-fix** a finding on code that names a bug, an unclarity, a duplication, or a
  problem of the row `DRY, redundant work`, `Checks stay strong`, `Test proves the change` or
  `Test decides alone`. Tag every other finding on code **nit**.
  - A bug is code that behaves wrongly.
  - An unclarity is a line that two readers can read in two ways that lead to two different
    outputs.
  - A duplication is the same logic in 5 or more lines at each of two places.
- **Document**: Tag **must-fix** a finding on a document when the fix of the finding changes what
  an agent or the human does. An example is a finding on the row `First read` of the checklist of
  the `writing-instructions` skill. Tag **must-fix** also a finding on a rule in the wrong place or
  in two places, which is a finding on the row `Owner` or on the rule **Once**. Tag every other
  finding on a document **nit**, such as a finding on the row `Need`.
- **End case**: An end-case finding is a finding whose problem occurs only in a rare state of the
  code, such as a race, a crash between two writes, or an input that no code produces today. Name
  its trigger, what must be running or true for the problem to occur. Leave out the finding when
  its problem cannot occur now, such as an input that no caller passes today. Name also each thing
  that already prevents the problem, such as a lock or a database constraint. Tag **nit** an
  end-case finding whose trigger you cannot name. Tag every other end-case finding as the bullet
  **Code** says.

Report the findings in the form that your prompt gives. When no prompt says how, post each finding
as an inline PR comment.

## Terms

- Principle: the first part of a finding, which names what the code or the document breaks.
- new part: a component, a table, a config key, a label, a scheduled job, an agent run, a
  command or a threshold that the work adds.
- threshold: a limit, a cap, a window or a count that a document, the code or a config key sets.
- design spec: the document of stage B that describes an architectural change and how to build
  the change.
- plan: the list of tasks, one PR each, that builds a design spec.
