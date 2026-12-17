---
name: escape-line
description: >-
  Use in an escape PR, and in every other PR that repairs an escape, before you write the escape
  line of the PR body. The skill owns the two forms of the line, and the questions that pick the
  cause, the stage and the review class.
---

# The escape line

Your PR repairs a defect. The causing PR is the merged PR that brought the defect. The escape line
names the causing PR, the stage that should have caught the defect, the review class and the cause.
The review class says how the defect got past the review of stage E.
`yesmerge deliver` records the line for the weekly health report.

Write the escape line on a line of its own, after the tier line, in one of these two forms:

```text
Escape. Introduced by PR <pr>. Should have been caught by stage <stage>. Review <review class>. Cause <cause>.
Escape. None.
```

- **No causing PR**: Write `Escape. None.` when no merged PR brought the defect, for example a
  defect in an outside service, or in a machine's setup that no PR changed.
- **The causing PR**: Write the causing PR in place of `<pr>`, such as `#366` for a PR of this
  repository and `acme/gadget#12` for a PR of another repository.
- **Several causing PRs**: When two or more merged PRs together brought the defect, write the PR
  that merged last.
- **The cause and the stage**: Answer the questions of the cause table from the top row down, and
  stop at the first question that you answer yes. Write the cause of that row as `<cause>`, and
  its stage as `<stage>`.
- **The cause `other`**: After `other`, write a colon and the cause in your own words, in at most
  200 characters, such as
  `Cause other: the test's 5-second timeout was too short when the suite ran in parallel.`
- **The review class**: Run `yesmerge escapes trace <causing number> --repair <repair number>`,
  with the numbers of the causing PR and of your PR. The trace prints the review rounds, each
  finding on the files of your PR with its triage, and the commit that wrote each repaired line.
  For a causing PR of another repository, read its review comments and its conversation in place
  of the trace. Then answer the questions of the review class table from the top row down, and
  stop at the first question that you answer yes. Write the class of that row as
  `<review class>`.
- **The finding**: After the class `declined` or `fix-incomplete`, write a space and the URL of the
  review comment on the causing PR that named the defect, such as
  `Review declined https://github.com/acme/gadget/pull/12#discussion_r4469614626.`
- **Other mentions of the form**: Wherever else the PR body shows the form, quote it inside a
  sentence. The gate reads each line that starts with `Escape.` as an escape line, also
  inside a code block.

| Cause | Stage | The question |
|---|---|---|
| `requirement` | B, or C when the causing PR has no design spec | Did the issue, the PR body, the design spec and the plan of the causing PR all leave out what the code must do in the case that broke? |
| `environment` | G | Does the code work in the worktree and fail in production, because production has other data, another configuration, another version of a tool or another machine? |
| `failure-path` | D | Does the defect show only when something goes wrong, such as an error, a bad input or missing data, and did every test and every stage-D check skip that case? |
| `no-test` | D | Does the defect show in normal use, and did every test and every stage-D check skip the case that broke? |
| `weak-test` | D | Did a test or a stage-D check try the case that broke, and pass although the code was wrong? |
| `other` | the earliest stage that should have caught the defect | Is every answer above no? |

| Review class | The question |
|---|---|
| `none` | Did the causing PR merge without a review round of stage E? |
| `declined` | Did a review finding name the defect, and did triage decline the finding? |
| `fix-incomplete` | Did a review finding name the defect, and did the fix of the accepted finding leave the defect in the code? |
| `fix-caused` | Did a commit after the first review round write the defect, such as the fix of a finding? |
| `unseen` | Does a reviewer need more than the diff and the files of the causing PR to find the defect, such as production data? |
| `missed` | Is every answer above no? |
