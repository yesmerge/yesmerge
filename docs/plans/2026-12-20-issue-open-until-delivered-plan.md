# Keep an issue open until its delivery ends, and show what the delivery waits for: plan

## Design spec

`docs/specs/2026-12-20-issue-open-until-delivered-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S6 to S10 and S17; section 3.2, *The facts of a merged task*, and section 3.3, *The delivery wait* | the field `delivery` of `BranchFacts`, the field `delivery_wait` of `BoardRow`, the functions `delivery_wait` and `delivery_wait_words`, `FINISHED_STATES`, and a board row for each open delivery after the merge | nothing |
| T2 | S11 to S15 and S19; section 3.4, *The dashboard* | the statuses, the description lines and the hover of a merged task on the Tasks tab; the words of a waiting issue and of a parent; the plan of each open parent; the whole ask of a merged task | everything that T1 exposes |
| T3 | S1 to S5, S16, S18 and S20; section 3.1, *The close of issue n*, and section 3.5, *The cycle standard* | the close of issue n after the delivery; the commands that no session ran as sub-issues of issue n; the gate check that keeps issue n open at the merge; the comment after the merge; the sentences of the cycle standard | the dashboard of T2, so that each issue that T3 keeps open has its words |

## Tasks

```yaml
name: issue-open-until-delivered
tasks:
  - id: T1
    title: Give a merged task on the board the wait of its open delivery
    start_after: []
    forecast: 165
    where: [src/yesmerge/models/board.py, src/yesmerge/cli/board_facts.py, src/yesmerge/domain/board.py, src/yesmerge/domain/inbox.py, src/yesmerge/domain/deliveries.py, src/yesmerge/domain/after_the_merge.py, src/yesmerge/cli/supervisor.py, src/yesmerge/cli/board.py, src/yesmerge/dashboard/tasks.py, tests/test_board_rules.py, tests/test_inbox_rules.py, tests/test_board_command.py, docs/manual.md]
  - id: T2
    title: Show the delivery wait of a merged task on the Tasks tab, in waiting issues and in parents
    start_after: [T1]
    forecast: 130
    where: [src/yesmerge/models/board.py, src/yesmerge/dashboard/statuses.py, src/yesmerge/dashboard/tasks.py, src/yesmerge/dashboard/board.py, src/yesmerge/dashboard/graph.py, src/yesmerge/dashboard/templates/_list.html, src/yesmerge/cli/board_facts.py, src/yesmerge/cli/inbox.py, src/yesmerge/domain/board.py, tests/test_dashboard_rows.py, tests/test_dashboard_board.py, tests/test_dashboard_graph.py, tests/test_inbox_command.py, docs/manual.md]
  - id: T3
    title: Keep the issue of a PR open until its delivery ends
    start_after: [T2]
    forecast: 130
    where: [src/yesmerge/cli/deliver.py, src/yesmerge/cli/delivery_closing.py, src/yesmerge/cli/backlog.py, src/yesmerge/cli/supervisor.py, src/yesmerge/standards/cycle-standards.md, tests/test_deliver.py, tests/test_delivery_closing.py, tests/test_supervisor_step.py, docs/manual.md, docs/architecture.md]
```

## Task 1

1. Add the model `MergedTaskFacts` to `src/yesmerge/models/board.py` with the fields of section 3.2,
   *The facts of a merged task*, and the optional field `delivery` of that type to `BranchFacts`.
2. Add the type `DeliveryWait` with the five waits of section 3.3, *The delivery wait*, and the optional
   field `delivery_wait` to `BoardRow`.
3. Rename `MERGED_STATES` to `FINISHED_STATES`, and take `merged` out of it. Keep `merged` in
   `_CLOSED_STATES` of `dashboard/tasks.py`, and leave out of `task_rows` each row on no plan with a
   `delivery_wait`, so that the Tasks tab lists the same rows until T2.
4. Move `_OBSERVATION_SOURCE` of `cli/supervisor.py` to `domain/deliveries.py` under a public name.
5. In `cli/board_facts.py`, fill `delivery` for the branch of each open delivery at step 1 or later
   while `with_issue_plans` is true, and put the branch into `branches`. Read the delivery from
   `run.deliveries`, the owner from `SeenProcesses`, the merged PR from the cache, and the
   production-check issue from the open backlog issues.
6. In `domain/after_the_merge.py`, add a function that gives the last line of text above each command. In
   `domain/board.py`, add `delivery_wait` and `delivery_wait_words`. Return `merged` first in
   `_settled_state` for a branch with the field `delivery`, and `done` for a merged PR whose issue
   closed. Give each merged row its wait, its description line and its time. Give each branch with the
   field `delivery` a row in `unplanned_rows`, when no open PR shows the branch.
7. In `cli/board.py`, print the state of a merged row as `merged · <the wait>`.
8. Test each row of the table of rules of section 3.3 with a parametrized test of `delivery_wait`. Test
   also these cases:
   - a merged task whose work item closed as resolved, which is done
   - a closed issue whose delivery is still open, which is merged and checking
   - an open issue whose PR merged and whose delivery closed, which cannot start
   - a decision item of a merged task
   - a delivery row on no plan
   - a merged PR that is gone from GitHub
   - a production-check issue of the supervisor step while a command waits
9. Test the system flow with `yesmerge board` on a fixture with one open delivery at step 4 and one
   command.
10. Update the text of `docs/manual.md` on the states of `yesmerge board`.
