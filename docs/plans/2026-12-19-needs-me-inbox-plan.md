# List and answer the tasks that wait for the human, from any device: plan

## Design spec

`docs/specs/2026-12-19-needs-me-inbox-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S6; section 3.1, *The list of Needs you*, and section 3.2, *`yesmerge inbox --all --json`* | `every_project_board`; the JSON of `yesmerge inbox --all --json`, with its task ids | `board_page`, `project_rows`, `with_page_reads`, `TaskRow` |
| T2 | S7 to S9; section 3.3, *`yesmerge inbox open <task>`* | `yesmerge inbox open <task>`; `stop_the_live_worker` | the task ids and the rows of T1 |
| T3 | S10, S10a, S11 | `yesmerge answer <owner>/<repo>#<number>`; the takeover after an answer; `yesmerge backlog done <issue>` | `finish_step`, the quote check of `yesmerge approve`, `is_human_stop` |
| T4 | S12, S13, S16; section 3.4, *The skill `needs-me`*, and section 3.7, *The documents and the old skill* | the plugin skill `needs-me` | the JSON of T1, the command of T2, `yesmerge backlog done` of T3 |
| T5 | S14; section 3.5, *The test of Remote Control* | the report; the functions that turn Remote Control on and off, when a route works | none |
| T6 | S15; section 3.6, *The sync's own design spec* | the design spec and the plan of `yesmerge inbox sync` | the JSON of T1, the skill of T4, the report and the functions of T5 |

## Tasks

```yaml
name: needs-me-inbox
tasks:
  - id: T1
    title: List the waiting tasks of every project as JSON with yesmerge inbox --all --json
    start_after: []
    forecast: 160
    where: [src/yesmerge/dashboard/board.py, src/yesmerge/dashboard/server.py, src/yesmerge/cli/inbox.py, src/yesmerge/cli/runner.py, src/yesmerge/cli/__init__.py, src/yesmerge/cli/parser.py, tests/test_inbox_command.py, tests/test_runner_launch.py, docs/manual.md, docs/architecture.md]
  - id: T2
    title: Open the session of a waiting task with yesmerge inbox open
    start_after: [T1]
    forecast: 60
    where: [src/yesmerge/cli/inbox.py, src/yesmerge/cli/parser.py, src/yesmerge/cli/session_open.py, src/yesmerge/dashboard/server.py, src/yesmerge/origins/desktop.py, tests/test_inbox_command.py, tests/test_dashboard_backlog_actions.py, docs/manual.md, docs/architecture.md]
  - id: T3
    title: Record an answer for another project and a finished step from any session
    start_after: []
    forecast: 80
    where: [src/yesmerge/cli/answers.py, src/yesmerge/cli/backlog.py, src/yesmerge/cli/runner.py, src/yesmerge/domain/board.py, src/yesmerge/cli/__init__.py, src/yesmerge/cli/parser.py, tests/test_runner_launch.py, tests/test_answer_command.py, tests/test_backlog.py, docs/manual.md, docs/architecture.md]
  - id: T4
    title: Answer the waiting tasks in the plugin skill needs-me
    start_after: [T1, T2, T3]
    forecast: 0
    where: [plugin/skills/needs-me/SKILL.md, docs/manual.md, docs/architecture.md]
  - id: T5
    title: Find whether a session gets Remote Control with nobody at the computer
    start_after: []
    forecast: 40
    where: [src/yesmerge/origins/claude.py, tests/test_claude.py, docs/history/investigations/]
  - id: T6
    title: Design yesmerge inbox sync from the report of the test of Remote Control
    start_after: [T1, T4, T5]
    forecast: 0
    where: [docs/specs/, docs/plans/]
```

## Task 1

1. Move the threaded read of `_all_boards` of `src/yesmerge/dashboard/server.py` into
   `every_project_board` of `src/yesmerge/dashboard/board.py`. Keep `kept_through_refusal` in the
   server's `_all_boards`.
2. Write the new module `src/yesmerge/cli/inbox.py`. Read the boards, call `with_page_reads` with no
   Start now statuses, then `project_rows`, then `board_page` with the filters of section 3.1.
3. In the same module, write a model of one task: the `TaskRow`, and beside it the task id of S4, the
   primary checkout, the session id, the whole ask of section 3.2, the Remote Control link and the
   interactive session. Write a model of the whole output with `tasks` and `problems`.
4. Move the search of `_refuse_an_interactive_session_in_the_worktree` of `src/yesmerge/cli/runner.py`
   into a function that returns the session that it finds. Let the refusal and the JSON call it.
5. Add `--all` and `--json` to the parser of `yesmerge inbox` in `src/yesmerge/cli/__init__.py`.
   Refuse `--all` without `--json`. Send a call with `--json` to `cli/inbox.py`, and a call without
   flags to `board.inbox`, as before.
6. Test the JSON of each row of the table of section 3.2, of a task without a session, of a row
   without an issue and a PR, of a project whose read failed, of a PR body whose read failed and of
   a session file that cannot be read. Test the interactive session of a task.
   Test the order over two projects, with a tie on the unblocks count. Test that `yesmerge inbox`
   without flags prints what it printed before.
7. Document `--all` and `--json` in the section *The board and the inbox* of `docs/manual.md`. Name
   `cli/inbox.py` in `docs/architecture.md`.
8. At stage D, run `yesmerge inbox --all --json` on this machine. Compare the selection and the order
   of its tasks with `board_page` over the same boards at the same moment. Then compare them with the
   dashboard's group Needs you, and explain each difference by an input of section 3.1 or by the age
   of the dashboard's board.
