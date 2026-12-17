# Run YesMerge on Linux, on native Windows and in WSL2: plan

## Design spec

`docs/specs/2026-12-14-linux-and-windows-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1: platform module, file locks, imports on Windows | section 3.1, *The platform module*, only `current_platform` and the doctor's line; section 3.2, *File locks*, except the three `pass_fds` callers; section 3.3, `KILLED_EXIT_STATUS` and the constants `_KILLED_STATUS` and `_MEMORY_KILL` | `platform.current_platform`; `take_lock` on POSIX and Windows; `command.KILLED_EXIT_STATUS`; every module imports on Windows | nothing |
| T2: child processes | section 3.1, `project_shell`; section 3.2, the three `pass_fds` callers; section 3.3, *Child processes* | `command.new_group` and `command.end_group`; the Python wrapper of `start_detached`; the project shell in every step; the dependency `psutil` | `current_platform`, `take_lock` and `KILLED_EXIT_STATUS` of T1 |
| T3: process readings | section 3.4, *Process readings* | the `psutil` readers behind each function of `origins/processes.py`; `runs` without `os.kill` | `current_platform` of T1; the dependency `psutil` of T2 |
| T4: scheduler interface and systemd | section 3.5, *The scheduler*, the interface and `LoadedJob`, the launchd and systemd columns, **Lingering**, **systemd in WSL2**, the job check, the worker's environment and the guard's unit folder | the scheduler interface `Scheduler` of `cli/service.py`, with the members of section 3.5; `origins/systemd.py`; `YESMERGE_JOB` | `current_platform` of T1 |
| T5: Task Scheduler | section 3.5, the Task Scheduler column, **Logon only**, **No console window**, **Locale**, and the guard's rule on `schtasks` | `origins/task_scheduler.py`; the entry point `yesmerge-job` | the interface of T4; `new_group` with `CREATE_NO_WINDOW` of T2; a closed T13 |
| T6: banner, reveal and editor | section 3.6, *Banner, reveal and editor* | the Windows banner; a reveal and an editor per platform; `_sends` without the banner on Linux and WSL2 | `current_platform` of T1 |
| T7: hooks, guard and install | section 3.1, the Windows values of `TOOL_COMMAND` and `_TOOL_FOLDERS`, and the WSL2 database check; section 3.7, *Hooks, guard and install* | the exec form of the guard's entry; `yesmerge hook message-display`; the guard's PowerShell refusal; junctions | `current_platform` of T1 |
| T8: portable tests and CI | section 3.8, *Tests and CI* | a suite that passes on three platforms; `.github/workflows/tests.yml` | T2 to T7, done |
| T9: check script | section 3.9, *The check script* | `scripts/platform_check.py` with its six phases | `service install`, `loaded_jobs` and `job_reports` of T4 and T5; the hook entries of T7 in the plugin of #2727; the plugin install of `yesmerge project add` and the uninstall command of #2727 |
| T10: Linux test day | section 3.10, *The test days*, row T10, **A new user.** and **The identities.** | the results of the Linux case on the issue; one issue per failure | T8; T9; T14 and T15 of the plan `platform-scenario`; #2727 and #3002 |
| T11: Windows and WSL2 test day | section 3.10, row T11, **A new user.**, **The identities.** and **The runner on native Windows**; the check of section 3.5, **WSL2 when no terminal is open** | the results of the four terminal cases on the issue; one issue per failure | T8; T9; T14 and T15 of the plan `platform-scenario`; #2717, #2727 and #3002 |
| T12: Desktop app test day | section 3.10, row T12 | the results of the two Desktop app cases on the issue; one issue per failure | T11; T14 of the plan `platform-scenario` |
| T13: background sessions on native Windows | section 3.10, **The runner on native Windows** | the result of `claude --bg` on native Windows; on a failure, a decision brief with options | #2717 |

T14 to T17, the Go sample, the driver, the macOS test day and the check script's phases in CI, stand in
the plan `docs/plans/2026-12-17-platform-scenario-plan.md`, whose delivery files them under #2726.

## Tasks

```yaml
name: linux-and-windows
tasks:
  - id: T1
    title: Name the platform, and take every file lock through take_lock on POSIX and Windows
    start_after: []
    forecast: 90
  - id: T2
    title: Start, group, end and detach child processes on Linux and Windows, and run project steps in the project shell
    start_after: [T1]
    forecast: 240
  - id: T3
    title: Read the processes, the memory and the open files through psutil on Linux and Windows
    start_after: [T1, T2]
    forecast: 190
  - id: T4
    title: Run the scheduled jobs behind one scheduler interface, with launchd on macOS and systemd on Linux and WSL2
    start_after: [T1]
    forecast: 230
  - id: T5
    title: Run the scheduled jobs under the Windows Task Scheduler, without a console window and without a stored password
    start_after: [T2, T4, T13]
    forecast: 220
  - id: T6
    title: Show the banner on Windows, and reveal a file and open the editor on Linux, WSL2 and Windows
    start_after: [T1]
    forecast: 50
  - id: T7
    title: Drop jq from the time-stamp hook; on Windows, write the guard's hook in exec form, refuse PowerShell calls, and install skills
    start_after: [T1]
    forecast: 140
  - id: T8
    title: Make the test suite pass on macOS, Linux and Windows, and run it in a workflow of the public repository
    start_after: [T2, T3, T4, T5, T6, T7]
    forecast: 10
  - id: T9
    title: Write the check script that runs the platform cases on one machine
    start_after: [T4, T5, T7]
    forecast: 340
  - id: T10
    title: Run the Linux test day in a systemd container on the Mac
    start_after: [T8, T9]
    forecast: 0
  - id: T11
    title: Run the native Windows and WSL2 test day on the Azure machine over SSH
    start_after: [T8, T9]
    forecast: 0
  - id: T12
    title: Run the Desktop app test day on the Azure machine
    start_after: [T11]
    forecast: 0
  - id: T13
    title: Check Claude Code's background sessions on native Windows, and pause the Windows work when they fail
    start_after: []
    forecast: 0
```

## Task 1

1. Add `src/yesmerge/platform.py` with the function `current_platform`, as section 3.1 says. Cache
   its answer with `functools.cache`. Give it a test for each of the four answers, with
   `sys.platform` and the text of `/proc/version` patched.
2. Give `take_lock` of `store/connection.py` a wait without a limit and the Windows branch of
   section 3.2. Import `fcntl` and `msvcrt` inside the branch of their platform, so that each
   platform imports only its own module. Remove the module's top-level `fcntl` import.
3. Let `append_log_line` of `store/logs.py`, `held_lock` of `store/slot_locks.py`, `runner_lock` of
   `cli/runner_lock.py`, `sole_launch` of `cli/review.py` and `move_locked` of `cli/service.py` take
   the lock through `take_lock`. Keep each one's waiting rule and its own error: blocking, one try,
   or tries until a limit. Remove each `fcntl` import.
4. Add `KILLED_EXIT_STATUS` to `origins/command.py`, the exit status of a run that `end_group` ends
   on Windows. On Windows, set `_KILLED_STATUS` of `origins/agent_clis.py` to it, and
   `_MEMORY_KILL` of `domain/failed_launch.py` to None. Keep both values of today on POSIX.
5. Let `yesmerge doctor` print the line `platform: <the platform>` first.
6. Add a test that imports every module of `src/yesmerge` in a fresh interpreter. Before the first
   import of YesMerge, the interpreter blocks any import of `fcntl`, sets `sys.platform` to
   `win32`, and removes the POSIX-only names: `signal.SIGKILL`, `signal.SIGHUP`, `os.killpg`,
   `os.getpgid` and `os.setsid`. The test fails on a module that
   imports a POSIX-only module at its top level, or reads one of these names at import. The
   Windows run of T8 runs the same imports on Windows.
7. Add a test that two processes take the same lock file with `take_lock`, and that the second
   waits until the first closes its handle. Add a test that a second process reads the content of
   a locked file.
8. Run the tests of each touched module. In the PR body, name the platform module with its closest
   existing part, as *New parts* of the head says.
