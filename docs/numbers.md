# The numbers

This page says how we counted the numbers of [the README](../README.md) and of
[yesmerge.dev](https://yesmerge.dev). [The feature reference](features.md) explains each feature that
the numbers name. An escape is a defect that a merged PR brought to the
default branch. We count an escape when a later PR repairs it.

A snapshot of 2026-12-11, except where a line names another date. One operator ran the tool on their
own projects. No team and no outside project took part.

- 1,187 PRs of YesMerge's own repository merged through the gate from 2026-09-27 to 2026-12-10.
- 810 of them, 68%, merged at tier auto, without the operator's yes.
- 64 of 824 reviewed PRs merged before 2026-11-13 later brought an escape, 7.8%. We cannot
  count a defect that nobody noticed yet, so the true rate is at least 7.8%. YesMerge itself found at least
  33 of these 64 escapes. The health monitor found 17 in the logs, and agents found 16 while they
  tested, reviewed or checked other work. The record of the other 31 names an audit, a session with
  the operator or no source.
- 37 errors from the logs of the operator's three projects, up to 2027-01-01, got a fix in the code
  with no human approval. The median time from the first log line to production was 36 minutes. Of the
  11 errors that came between midnight and 6:00, 10 were fixed within an hour. A further 48 merged
  fixes mostly lowered the log level of a false alarm, and do not count here.
- PRs with the operator's yes brought an escape more often than the others: 38 of 353, 10.8%, against 69
  of 931 PRs that merged at tier auto, 7.4%. They merged from 2026-09-27 to 2026-12-17, and the records
  were read on 2027-01-01. The operator gets the larger and riskier PRs, so the two groups differ. Without
  the 36 PRs that add more than 50 to the cognitive complexity, the rates are 24 of 332, 7.2%, and 64 of
  916, 7.0%. Of those 36 PRs, 19 brought an escape. PRs that merged on a yes for their issue do not count
  here.
- The guard gave 685 warnings in the operator's projects from 2026-10-05 to 2027-01-01. In 593 of these
  cases, the agent did not repeat the command. Most of the warnings, 442, concerned one rule, on how an
  agent reads the comments of an issue or a PR.
- On code, a blind judge accepted 82% to 98% of the reviewers' findings, across three reviewer
  models and two judges, on 35 PRs.
- The three reviewers together named 12 of 41 code escapes. So YesMerge does not rely on the review
  alone: the tests, the end-to-end check, the production check and the health monitor each look too.
