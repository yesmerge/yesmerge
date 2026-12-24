# Run YesMerge on Linux, on native Windows and in WSL2: design

## Head

### Problem

YesMerge runs only on macOS, and no code checks the platform. Two inventories of 2026-12-14 found:

- Native Windows: six modules import `fcntl`, so no command, hook or test starts, and the guard
  fails open on every call. Windows also lacks `sh`, `ps`, `lsof` and process groups.
- Linux and WSL2: the three launchd jobs and 9 calls of seven macOS programs, such as `sysctl` and
  `osascript`, fail. Each failed banner makes every Slack and ntfy notice repeat at each pass.
- On Windows, Claude Code's PowerShell tool is on by default, and the guard reads only bash.
- No CI exists.
- The planned test days run one cycle, on the Python sample, with your own GitHub sign-in. The
  complexity measures read only Python. No test covers a hold, an After line, an "After the merge"
  command or a fresh Mac.

### Proposal

YesMerge runs on macOS, Linux, WSL2 and native Windows, and tests on real machines prove each case
of #2726.

- Native Windows needs Git for Windows, because the project steps and the guard read bash. A new
  project turns the PowerShell tool off, and the guard refuses PowerShell calls in each project.
- The scheduled jobs run under systemd on Linux and WSL2, and under the Task Scheduler on Windows.
- A new dependency, `psutil`, reads processes on Linux and Windows.
- On your Mac, the time-stamp hook needs no `jq`, a detached reviewer run starts through Python,
  and the doctor names the platform.
- Each test day in a terminal starts as a new user without the prerequisites. It installs and
  checks YesMerge with a check script, runs four scenario issues on a Go sample, then uninstalls. A
  driver script plays you, and types each yes and each hold into a Claude Code session. The
  Desktop app day runs one issue in the app.
- The test days run in a Linux container and in a Tart macOS virtual machine on your Mac, and on the
  Azure machine of #2717. The worker starts each machine, signs it in, types the Desktop app's
  prompts and cleans up by itself. A test day and a release run need nothing from you.
- Once, you store a token of the GitHub test account on the Mac with one command, and sign the
  Azure machine's Desktop app in to your Claude account by Remote Desktop. Both stay for later
  days.
- The scenario runs once per platform before the launch. `docs/releasing.md` gives the checks of each
  release. CI runs the checks that need no model.
- No new spend: Tart is free on a one-person Mac, and GitHub's test machines are free in the public
  repository.

### Architecture

```mermaid
flowchart LR
  P[platform module] --> L[file locks]
  P --> C[child processes]
  P --> R[process readings]
  P --> S[scheduler: launchd, systemd, Task Scheduler]
  P --> D[banner and reveal]
  P --> H[hooks, guard, install]
  L & C & R & S & D & H --> T[portable tests and CI]
  T --> K[platform check script]
  G[Go sample and its four issues] --> V[driver script]
  K & V --> X[test days: Linux, macOS in Tart, Windows and WSL2, Desktop app]
```

### New parts

- `platform.py` names the platform and its shell. No module of `origins/` names the operating
  system.
- `origins/systemd.py` and `origins/task_scheduler.py` run the three existing jobs.
  `origins/launchd.py` exists only on macOS.
- `psutil` reads processes. `origins/processes.py` calls programs that Windows lacks.
- `scripts/platform_check.py` runs the cases on one machine. `yesmerge doctor` runs no install,
  restart or uninstall.
- `scripts/scenario_driver.py`: "A driver script plays the human". The check script comes closest,
  but CI runs it without a Claude account, and the driver waits hours for model work.
- The Go sample of `yesmerge sample create --language go`: "A second sample project in Go". The
  Python sample cannot show whether YesMerge works on another language.
- `.github/workflows/tests.yml` runs the suite on three platforms, and the check script's phases
  without a model: "the phases without an LLM belong in the check script and in CI".
  `[checks] tests` runs only on this Mac.
- Outside the package: Tart, which #3001 sets up ("A macOS case runs in a Tart virtual machine");
  the GitHub test account of #3002 ("a GitHub test account that the human creates"), because your
  own `gh` sign-in is the one S19 rules out; and `pywinpty`, the driver's own dependency on Windows,
  because Python's `pty` runs only on POSIX.
- The driver's poll of 60 seconds and its option `--limit`: `PASS_INTERVAL` of the runner comes
  closest, but the driver imports nothing of YesMerge.
- `yesmerge hook message-display` does the work of `message_display_hook.sh` without `jq`.
- `yesmerge-job` runs a Windows job without the console window of `yesmerge`.
- `YESMERGE_JOB` marks a job's process. Only launchd sets `XPC_SERVICE_NAME`.

### Size

17 tasks, about 1,990 net source lines, one new dependency of the package, no table, no service.

### Questions

1. What happens when Claude Code's background sessions fail on native Windows? Your answer: a
   first task checks them on the Azure machine. On a failure, the Windows work pauses, and I
   investigate and bring you several options with my recommendation.
2. Shall the Windows jobs run only while you are signed in? I recommend yes, because jobs that run
   signed out need your Windows password, a new secret. Confidence: very likely.

### Changed since we agreed

- *Proposal*: we agreed that the driver gives the yes through a `claude -p` session. The driver now
  types it into an interactive session, because the gate takes no `claude -p` prompt as your words
  (section 3.12).
- *Proposal*: we agreed that you revoke the Claude token after each test day. The days reuse the
  Mac's worker token and revoke nothing, as you answered on #3002. The GitHub token and the Desktop
  app's sign-in to your Claude account also stay, because you asked for test days without your
  attention (section 3.10, **The identities.**).

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | Every module of `yesmerge` imports on macOS, Linux, WSL2 and native Windows with Python 3.14. |
| S2 | `yesmerge doctor` prints the platform, one of `macos`, `linux`, `wsl` and `windows`, and fails on each program or setting that the platform needs and lacks. |
| S3 | Each lock of the tool serializes its writers on every platform. A lock on Windows blocks no read and no write of the locked file's content. |
| S4 | A child run, such as a reviewer, a check or a project step, ends with its whole process tree at its time limit on every platform. A detached run outlives its starter on every platform. One exception holds on Windows: inside an outer Job object that forbids breakaway, a detached run lives only as long as that Job object. |
| S5 | The process readings give the same models on every platform: the process table, the working folders, the holders of a file, liveness, the memory, the footprints. A reading that a platform cannot give returns a stated empty value, and its caller skips its check. |
| S6 | `yesmerge service install` and `uninstall` load and remove the backup, dashboard and runner jobs, with the same schedules, under launchd, systemd or the Task Scheduler. `job_check` and the watchdog work under each. |
| S7 | The banner shows on macOS and native Windows. On Linux and WSL2 a notice leaves the banner out, and leaving it out frees no claim of the notice. A failed send of any channel keeps the retry of today. The reveal of a file and the editor work on each platform where the platform has the program. |
| S8 | On native Windows, the guard's hook entry runs without a shell, under Git Bash and under PowerShell alike. The other hook entries run under bash or Git Bash, and need no `jq`. |
| S9 | On native Windows, the guard judges each Bash call as bash, refuses each PowerShell call in a registered project, and protects the Windows paths of the tool's install. |
| S10 | `yesmerge standards install` works on Windows without Developer Mode. |
| S11 | The test suite passes on macOS, Linux and native Windows. A workflow runs it on all three in the public repository. |
| S12 | One check script runs the cases of #2726 on one machine and prints one line per case: install, each hook, the dashboard, the scheduled jobs, the state after a restart, and an uninstall that leaves nothing behind. The workflow of S11 runs its phases that need no model on all three platforms. |
| S13 | Each case of the table of #2726, and the macOS case in a Tart virtual machine, passes on a real machine, and its result stands on its task's issue. |
| S15 | `yesmerge sample create --language go` writes a Go sample: a task list that keeps its tasks in a JSON file. `yesmerge sample issues` in its checkout files the four scenario issues of section 3.11, the third with an After line that names the first. |
| S16 | Each scenario issue has checks that print `pass` or `fail`, and each check reads a fact that GitHub, YesMerge or the test machine records, such as the label of the merged PR. |
| S17 | One driver script plays the human through the scenario: it files the issues, types each yes and each hold into an interactive Claude Code session, runs the checks, and exits with a failure status when a check fails. It runs on macOS, Linux, WSL2 and native Windows. |
| S18 | The macOS case runs in a Tart virtual machine, and changes no launchd job, no Homebrew package, no folder of the human's home folder and no port of the human's Mac. |
| S19 | No test machine holds a sign-in of the human's own GitHub account, and no test machine has Codex or `agy`. A test day and a release run need no step of the human. The human's steps are the two one-time steps of section 3.10, **The identities.**, and no step prints a token. |
| S20 | Each test day in a terminal installs YesMerge and its prerequisites on a machine state that holds neither, as a new user would. T12 reuses the machine, the user and the prerequisites of T11, and installs YesMerge again. The driver runs the scenario once per platform before the launch of #2734. `docs/releasing.md` gives the checks of each release. |
| S14 | On macOS, only three things change: the body of the time-stamp script, the wrapper of a detached run, and the doctor's platform line. The programs, the jobs, the locks, the hook entries, the signals of each kill and the paths stay. A short call and a server read now end their whole group at a timeout, and a server read also after its answer, as S4 asks. |

### 2. Parts

| Part | What the design does with it | Why |
|---|---|---|
| `platform.py` (new) | names the platform once per process and finds the project shell | S1, S2: no part names the operating system today |
| `take_lock` of `store/connection.py` | gains the Windows branch and a wait without a limit; the five other lock callers call it | S3; it replaces the six `fcntl` imports |
| `origins/command.py` | starts each child in its own group or Job object, ends a tree, starts a detached run through a Python wrapper of its own | S4; `sh`, `os.killpg` and `pass_fds` do not exist on Windows |
| `project/commands.py`, `cli/evidence.py` | run a step with the project shell of `platform.py` | S4; on Windows, `bash` on the PATH can be the WSL launcher |
| `origins/processes.py` | keeps the macOS readers, adds `psutil` readers for Linux and Windows | S5, S14 |
| `origins/file_holders.py` (new) | reads the holders of a file on Windows through `ctypes` | S5 |
| `psutil` (new dependency) | reads processes, open files, memory and liveness | S5; version 7.2.2, BSD-3-Clause, wheels for macOS, Linux and Windows |
| `origins/launchd.py` | stays, behind the scheduler choice | S6, S14 |
| `origins/systemd.py` (new) | writes, loads and reads user units and timers | S6 |
| `origins/task_scheduler.py` (new) | writes, loads and reads the tasks of the folder `\YesMerge\` | S6 |
| `cli/service.py`, `cli/job_check.py`, `cli/watchdog.py`, `cli/dashboard.py` | call the scheduler of the platform; read the job's name through it | S6 |
| `cli/worker_start.py` | drops `YESMERGE_JOB` from a worker's environment, beside `XPC_SERVICE_NAME` | S6: a worker's pass must not write the scheduled job's heartbeat |
| `yesmerge-job` (new entry point of `pyproject.toml`) | runs a Windows task without a console window | S6 |
| `origins/desktop.py`, `notices.py` | a banner on macOS and Windows; a reveal per platform; `_sends` leaves the banner out on Linux and WSL2 | S7 |
| `cli/guard_install.py` | writes the guard's entry in the exec form on Windows | S8 |
| `hooks/message_display_hook.sh` | stays as the entry's program; its body calls `yesmerge hook message-display` | S8 |
| `project/templates/claude_settings.json` | keeps its hook entries; gains `CLAUDE_CODE_USE_POWERSHELL_TOOL=0` in `env` | S8, S9 |
| `domain/guard/` | reads `git.exe` as `git`, maps Git Bash paths such as `/c/Users` to Windows paths, refuses PowerShell calls | S9 |
| `domain/guard/state.py` | gives `TOOL_COMMAND` and `_TOOL_FOLDERS` their Windows values | S9 |
| `cli/standards.py` | links each skill folder by a directory junction on Windows | S10 |
| `tests/` | portable fakes and markers | S11 |
| `.github/workflows/tests.yml` (new) | runs the suite on three platforms in the public repository; T17 adds a job that runs the check script's phases without a model | S11, S12 |
| `scripts/platform_check.py` (new) | runs the cases on one machine; T17 adds `--ci` | S12 |
| `create_label` of `origins/github.py` | T17 adds `--force`, so that a second create of one label passes | S12 |
| `cli/sample.py` and `project/templates/sample/` | `sample create` gains `--language`, `python` by default; the Go sample lives in `project/templates/sample_go/`; `sample issues` files the issues of the checkout's language | S15 |
| `scripts/scenario_driver.py` (new) | plays the human through the four scenario issues, and runs their checks | S16, S17 |
| `domain/approvals.py`, `origins/transcripts.py` | stay: a prompt of `claude -p` never counts as the human's words, so the driver types into an interactive session | S17 |
| Tart (outside the repository) | runs a clean macOS virtual machine on the human's Mac | S18 |
| `docs/architecture.md` | names the schedulers and the new modules | the file lists every part |

### 3. Design

#### 3.1 The platform module

`platform.py` holds one function, `current_platform`, that returns `macos`, `linux`, `wsl` or
`windows`. It reads `sys.platform`, and on Linux it reads `/proc/version`: the word `microsoft`
marks WSL2. The value never changes during a process, so the function caches it.

The module also holds `project_shell`, the program and its option that run a project step. On POSIX
it is `bash -lc`. On Windows it is `<the install folder>/bin/bash.exe` of Git for Windows. The
install folder is the nearest folder above the `git.exe` of the PATH that holds `bin/bash.exe`.
Examples are `C:\Program Files\Git` for `C:\Program Files\Git\cmd\git.exe`, and for
`C:\Program Files\Git\mingw64\bin\git.exe`, which Git Bash's own PATH finds first. The `bash`
of `System32` is the WSL
launcher, so the function never takes a `bash` from the PATH on Windows. Without Git for Windows,
the function raises `YesMergeError` with the line "the project steps run in Git Bash; install Git
for Windows".

The guard already names the tool's install: `TOOL_COMMAND` and `_TOOL_FOLDERS` of
`domain/guard/state.py`. On Windows, `TOOL_COMMAND` gets the name `yesmerge.exe` in
`~/.local/bin`, where uv installs the command on every platform. The uv folder of `_TOOL_FOLDERS`
becomes `%APPDATA%/uv/tools/yesmerge`, below `%APPDATA%/uv/tools`, the folder that `uv tool dir`
prints on Windows.

The state, the config and the data stay under `~/.local/state`, `~/.config` and `~/.local/share` on
every platform. Claude Code keeps `~/.claude` under the profile on Windows too, and one layout keeps
the guard's paths, the docs and the tests the same. The trade-off: Windows users find the folders
under their profile, and not under `%LOCALAPPDATA%`.

On WSL2, the doctor fails when the database path starts with `/mnt/`. A lock and SQLite's WAL do not
hold on the Windows drives that WSL2 mounts there.

#### 3.2 File locks

`take_lock` of `store/connection.py` already takes an exclusive lock with one try every
`LOCK_RETRY_PAUSE_SECONDS` until a time limit, and a limit of 0 tries once. It gains a wait without
a limit, and a Windows branch:

- POSIX: `fcntl.flock` with `LOCK_EX | LOCK_NB`, as today.
- Windows: `msvcrt.locking` with `LK_NBLCK` on one byte at the offset 2**62. Windows locks are
  mandatory, and a lock on the content would block the readers of a log. No file reaches that
  offset, so the lock blocks no read and no write of the content. Closing the handle frees the lock
  on both platforms.

`fcntl` and `msvcrt` are imported inside their branch. The five other callers call `take_lock`:
`store/logs.py`, `store/slot_locks.py`, `cli/runner_lock.py`, `cli/review.py` and `cli/service.py`.
Each keeps its own waiting rule and its own error. Two runs at once: the second run waits or
raises, as on macOS today.

Three callers hand the lock's descriptor to a child through `pass_fds`, so that the lock lives
until the child ends: `_run_logged` of `cli/evidence.py`, `_reviewer_exit` of `cli/review.py` and
`_run` of `cli/review_replay.py`. Windows has no `pass_fds`. On Windows, each of the three children
runs in the Job object that the lock's holder created for the child, as section 3.3 says. The
holder closes the lock's handle only after the Job object holds no process, by its count of active processes, so in normal
operation the child never outlives the lock. The trade-off: on Windows, a killed review launch
ends its reviewer run, where on POSIX the reviewer run goes on. When the holder itself is killed,
Windows closes the lock and the Job object together, and a second run can take the lock while
Windows still ends the child, for the few milliseconds that the end takes.

#### 3.3 Child processes

`origins/command.py` gets two functions that every run takes:

- `new_group`: the start options of a child in its own group. POSIX: `process_group=0` for a logged
  run, as today, and a session of its own (`start_new_session=True`) for a project step, a short
  call and a server read, so that a child that reads the terminal does not stop. A child in a
  session of its own escapes a group kill of YesMerge's caller, as a project step's child does
  today. Windows: `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW | CREATE_SUSPENDED`. The run then assigns
  the child to a new Job object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` and
  `JOB_OBJECT_LIMIT_BREAKAWAY_OK`, through `ctypes`. Then it resumes the child's main thread with
  `OpenThread` and `ResumeThread`, and `psutil` gives the thread's id. So no grandchild starts
  outside the Job object. The Job object of a project step leaves out
  `JOB_OBJECT_LIMIT_BREAKAWAY_OK`, because Git Bash asks to break away for each program that it
  starts. So a detached run that a step starts lives only as long as the step. `CREATE_NO_WINDOW` keeps a console window from opening for each child of
  a scheduled job.
- `end_group`: on POSIX, each caller keeps its signals of today. A reviewer run at its time limit
  gets SIGKILL at once, and a project step gets SIGTERM, a grace time and SIGKILL. On Windows,
  `TerminateJobObject` ends the whole tree, with the exit status `KILLED_EXIT_STATUS`, a named
  constant of the module. A process of the tree can still run for some milliseconds after the call,
  while the Job object already counts no process.

Failure path: when the creation of the Job object or the assignment fails, the run ends the
suspended child and raises `YesMergeError` with the command and the Windows error.

Windows gives no negative exit status for a kill. A kill that YesMerge makes at a limit logs the end
of that limit, `timeout` or `no-output`, on both platforms, so `end_group` writes no mark. A kill on
another exception writes no line. On Windows, a kill by another process looks like an ordinary
exit with the status that the killer gave: a logged run logs it as an exit, and a short call logs no
line, as for any exit. On POSIX, `_KILLED_STATUS` of `origins/agent_clis.py` stays `-signal.SIGKILL`; on
Windows it is `KILLED_EXIT_STATUS`. `_MEMORY_KILL` of `domain/failed_launch.py` is None on Windows,
because Windows has no killer under memory pressure, so the class `memory` never fires there.

`start_detached` runs `python -I -c <the wrapper's code> <start JSON> <command>` in place of
`sh -c`, as `_DETACHED_END_CODE` runs `log_detached_end` today. The wrapper is a function of
`origins/command.py`. It runs the command with its output into the output file, then writes the end
line of `log_detached_end` and the line `exit status N`, as the shell does today. The wrapper writes
the status in the shell's form: on POSIX, a kill by signal n gives 128 + n, so both readers of the
line stay as they are. `log_detached_end` reads a status above 128 as a kill only on POSIX; on
Windows it reads every status as an exit.

On POSIX the wrapper starts with `start_new_session=True`. On Windows it starts with
`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB`, so that it outlives its
starter. Failure paths:

- A wrapper that cannot start raises `YesMergeError` naming the command, as the shell does today.
- A command that the wrapper cannot start, such as a program that no longer exists, gets its error
  written into the output file, and the status that the shell writes today: `exit status 127` for
  a program that does not exist, and `exit status 126` for a program that cannot run.
- When an outer Job object forbids breakaway, Windows refuses the start with access denied. The
  start then runs again without `CREATE_BREAKAWAY_FROM_JOB`. The wrapper then outlives its starter,
  but not the outer Job object, as the exception of S4 says.

Other parts of this section:

- `answer_line` reads the answer of `codex app-server` through a reader thread on Windows, because
  `select` there takes only sockets.
- `os.execv` in `cli/deliver.py` and `cli/review_round.py` runs the new release on POSIX, as today.
  On Windows, `execv` gives a new pid. So the run starts the new release as a child, waits, and
  exits with the child's status.
- Every lookup of a program on the PATH goes through `program_on_path` of `platform.py`. On
  Windows it reads only the absolute folders of the PATH, because `shutil.which` there reads the
  current folder first. `runnable` raises `FileNotFoundError` for a program that the PATH does not
  hold, because Windows would search the current folder for the bare name.
- A `.cmd` shim that npm wrote for a node script, such as `codex.cmd`, runs as `node.exe` on that
  script, with the arguments as they are. `runnable` reads the script from the shim's line
  `"%_prog%" "%dp0%\<the script>" %*`, and takes the `node.exe` beside the shim, or else the one
  that the PATH gives, as the shim itself does. Node takes every argument unchanged, so a prompt of
  many lines reaches Codex, Gemini or Claude as the run wrote it.
- Every other program that is a `.cmd` shim runs by the full path that `program_on_path`
  gives, through `cmd /c`, as the one command line `cmd /d /s /c "<the command line>"`. `/d` keeps
  the `AutoRun` command of the registry from writing into the output or changing the folder, and
  `/s` keeps the quotes of a path with a space. `cmd` starts by the path of `COMSPEC`, so that no `cmd.exe` of
  the current folder runs. A shim takes only a path and arguments that `cmd.exe` passes unchanged:
  `runnable` refuses a line break, `"`, `%`, `!`, `&`, `|`, `<`, `>` or `^` in either. So a run whose
  prompt holds such a character, such as a prompt of many lines, fails loudly at such a shim, such as
  a shim of pnpm.
- The roots `/tmp` of `cli/review.py` and `cli/headless_runs.py` stay on POSIX. On Windows they are
  `~/AppData/Local/Temp`, the default temporary folder of the profile, and the settings files of the
  reviewer and the challenger get that folder as their read and write rule. The root does not follow
  `TEMP`, which can name another folder or the short form of the same folder.
- The worker settings file holds the sign-in token. On Windows the profile's own access list gives
  the file to the user, SYSTEM and the Administrators group only, so the mode `0o600` needs no
  replacement. The Windows test day checks the list with `icacls`.

#### 3.4 Process readings

`origins/processes.py` keeps each macOS reader. On Linux and Windows, each public function reads
through `psutil` and returns the same model. The one exception is `holders` on Windows, which reads
through `origins/file_holders.py`:

| Function | Linux and Windows |
|---|---|
| `process_table` | `psutil.process_iter` with pid, parent pid, create time and command line; `listens` from `psutil.net_connections` of each process of this user |
| `working_folders` | `Process.cwd` of each process of this user |
| `holders` | Linux: `Process.open_files` of each process of this user. Windows: the file system's list of the file's holders, from `NtQueryInformationFile` with `FileProcessIdsUsingFileInformation`, kept to the processes of this user |
| `runs` | `psutil.pid_exists`. It replaces `os.kill(pid, 0)`, which sends Ctrl+C on Windows. |
| `end` | `Process.terminate`, a grace time, then `Process.kill` |
| `physical_memory` | `psutil.virtual_memory().available` and `.total` |
| `memory_pressure` | None |
| `footprints` | `memory_full_info().uss` of each process of this user |
| `socket_inputs` | Linux: the pid of each process of this user whose `/proc/<pid>/fd/0` links to a `socket:` |
| `stack_tops` | Linux: `"read"` for a process whose `/proc/<pid>/wchan` names a wait in a socket read, such as `unix_stream_data_wait` or `unix_stream_read_generic`; another name for any other wait |
| `socket_inputs` and `stack_tops` on Windows | an empty value, and the stop hook skips the check of a waiting read |

Linux and Windows have no pressure level that matches the one of macOS, and no measured data maps
one to it. So `memory_pressure` gives None there, and `MachineReading.pressure` of
`domain/runner.py` takes `MemoryPressure | None`. With None, the launch check of `domain/runner.py`
and the limits of `dashboard/limits.py` judge by the free memory alone, and the dashboard shows no
pressure line. The Linux test day logs `/proc/pressure/memory`, and the Windows test day logs the
free share of `virtual_memory`, each on an idle and on a loaded machine. When the free memory alone
let a launch run out of memory, the worker of the test day files a task for levels from that log.

A process of another user raises `AccessDenied` in `psutil`. The readers read only this user's
processes, as `lsof -d cwd` does today. A process that exits during a read raises `NoSuchProcess`,
and the reader leaves it out. Two runs at once write nothing, because each reader only reads.

Also in this task:

- `origins/quarantine.py` and its two callers run only on macOS.
- `transcripts.created_at` reads `st_birthtime` where it exists. On Linux it reads the earliest
  timestamp of the transcript's lines, past each line without one, such as a `custom-title` record.
  A transcript without a timed line gives the file's modification time.

#### 3.5 The scheduler

`cli/service.py` keeps its three jobs and their schedules. It calls the scheduler of the platform,
a module that offers the same members on each platform, as the protocol `Scheduler` of
`cli/service.py` lists them:

- `install(job, settings)`
- `remove(job)`
- `loaded_jobs()`, which returns `LoadedJob` by job name
- `restart(job)`
- `job_name_of_this_process()`, the job's name or None
- `NAME`, the scheduler's name in a report of the job check, such as `launchd`
- `label(job)`, the job's name in the scheduler, such as `com.yesmerge.runner` or `yesmerge-runner`
- `definition_folder()` and `definition_files(job, folder)`, the files of a job's definition
- `write(job, settings)`, which writes the definition and loads nothing, for `service install --folder`

`LoadedJob` holds `running`, whether a process of the job runs now, and `last_exit_status`, as
today. `job_reports` reads `running` in place of `pid is None`. A job counts as loaded only when its
schedule can start it again:

- launchd: the label is in `launchctl list`, as today.
- systemd: the timer of a timed job, or the service of the dashboard, is enabled by its
  `UnitFileState`, and its `ActiveState` is neither `inactive` nor `failed`, such as `activating`
  while systemd waits to start the dashboard again. Both values are read, because a timer that a
  person started by hand is active and not enabled, and is gone after a restart.
  `running` is the service's `ActiveState` `active`. A loaded service whose timer is disabled
  counts as not loaded.
- Task Scheduler: the task is registered and its `State` is not `Disabled`. `running` is the
  `State` `Running`.

| | launchd (macOS) | systemd (Linux, WSL2) | Task Scheduler (Windows) |
|---|---|---|---|
| definition | property list in `~/Library/LaunchAgents`, as today | `yesmerge-<job>.service`, and `.timer` for a timed job, in `~/.config/systemd/user` | task XML in a folder that T5 chooses, registered as `\YesMerge\<job>` with `schtasks /Create /XML` |
| runner every 300 s | `StartInterval` | `OnUnitActiveSec=300` and `OnActiveSec=300` | time trigger, repeated every 5 minutes |
| backup at 03:00 | `StartCalendarInterval` | `OnCalendar=*-*-* 03:00:00`, `Persistent=true` | daily trigger, run as soon as possible after a missed start |
| dashboard always | `KeepAlive` | `Restart=always`, enabled for `default.target` | a logon trigger, and a time trigger every 300 seconds with the rule "do not start a new instance", no time limit; `install` runs the task once at once |
| output logs | `StandardOutPath` | `StandardOutput=append:` | the entry point writes its own output into the same two files |
| job's name | `XPC_SERVICE_NAME`, as today | `YESMERGE_JOB` in `Environment=` | the task runs `yesmerge-job.exe <the job's name> <the job's arguments>`, and the entry point sets `YESMERGE_JOB` from the first argument |
| loaded jobs | `launchctl list`, as today | `systemctl --user show -p Id,UnitFileState,ActiveState,ExecMainCode,ExecMainStatus` of the timer and of the service | `Get-ScheduledTask` and `Get-ScheduledTaskInfo` as JSON |
| restart | `launchctl kickstart -k` | `systemctl --user restart` | `schtasks /End`, then `/Run` |

On macOS, `job_name_of_this_process` still reads `XPC_SERVICE_NAME`, so the human's Mac needs no new
`service install`. The Task Scheduler restarts a task only when the task fails to start, not when
its program exits. So the time trigger of the dashboard starts it again within 300 seconds of any
exit, the pass interval of the runner. `_process_environment` of `cli/worker_start.py` drops
`YESMERGE_JOB` beside `XPC_SERVICE_NAME`, so that a worker's pass writes no heartbeat of the
scheduled job.

Decisions and their trade-offs:

- **Logon only**: On Windows the tasks run with the logon type `InteractiveToken`, only while the
  user is signed in, so the tool stores no password. A machine that restarts runs no job until the
  user signs in. Question 2 of the head asks the human.
- **No console window**: A console program of a task opens a window at each run. So
  `pyproject.toml` adds the GUI entry point `yesmerge-job`, which uv installs as `yesmerge-job.exe`
  without a console. The entry point has no standard output, so it writes its output into the
  job's two log files. `CREATE_NO_WINDOW` of section 3.3 keeps the children quiet.
- **Lingering**: On Linux, `service install` reads the lingering of the user with
  `loginctl show-user` before its first `systemctl --user` call. When lingering is off, the command
  runs `loginctl enable-linger`, so that the jobs run after a restart before any login. When
  `loginctl enable-linger` fails, the command prints `sudo loginctl enable-linger <user>` for the
  human, then loads the jobs.
- **No user manager**: logind refuses `loginctl show-user` for a user without a login session and
  without lingering, and systemd then runs no user manager for the user. In WSL2, only the first
  `wsl.exe` call after the distribution's boot has a login session. So while lingering is off, each
  `wsl.exe` call after the end of that first call is such a case. On that refusal, `service install` stops with the sudo line and loads no job. On every
  other failure of `loginctl show-user`, the command stops with the error of `loginctl`.
- **systemd in WSL2**: WSL2 runs systemd only with `systemd=true` in `/etc/wsl.conf`, which Ubuntu
  sets by default. The doctor fails without it and prints the line to add.
- **Locale**: `schtasks /Query` names its columns in the language of Windows, so the reads take the
  JSON of the PowerShell module `ScheduledTasks`.

`job_check` reads the install time of the backup job from the modification time of the job's first
definition file: the property list on macOS, the service file on Linux and WSL2, and the task XML on
Windows. A registered task outlives a deleted XML file, and `job_check` then fails on each pass. So
T5 keeps the file's time or adds a member that returns the task's registration date. The guard's
protected path of the job definitions names the unit folder on Linux. On Windows a registered task
is no file, so the rule `scheduled-task` of the guard warns on each `schtasks` that replaces, changes
or deletes a task of `\YesMerge\`, or every task with `/TN *`. The rule warns, as the rule on a job
folder of launchd or systemd does, because `yesmerge service install` restores the task.

Failure path: when `systemctl --user` or `schtasks` fails, `service install` raises `YesMergeError`
with the program's error, as a failed `launchctl bootstrap` does today. Two runs at once: the
existing move lock of `service install` serializes them on every platform.

**WSL2 when no terminal is open.** WSL2 stops the distribution seconds after the last call of
`wsl.exe` into it ends, and the jobs stop with it. The WSL2 test day of #2894 saw no runner pass
after the last terminal closed. A step of the runner pass cannot keep the distribution up, because
the pass runs inside the distribution that stops. So in WSL2 `service install` also registers the
task `\YesMerge\wsl-<the distribution>` through the programs of Windows that WSL2 runs, as #3145
built it. The task runs `conhost.exe --headless wsl.exe --distribution <the distribution> --exec sleep
infinity`, at each logon and on a time trigger every 300 seconds, with the rule "do not start a new
instance". `service uninstall` deletes the task and ends its `wsl.exe` by its command line, because
`schtasks /End` ends only the console host.

#### 3.6 Banner, reveal and editor

| | macOS | Linux and WSL2 | Windows |
|---|---|---|---|
| banner | `osascript`, as today | none | `powershell.exe -NoProfile -NonInteractive` with the toast script |
| reveal | `open -R`, as today | `xdg-open` on the parent folder | `explorer /select,<path>` |
| default editor | the VS Code path, as today | `code` | `code` |

The toast script shows the text through `Windows.UI.Notifications` under the app id of PowerShell.
A Windows job runs only while the user is signed in, so a desktop session exists for each banner.

`_sends` of `notices.py` already leaves a channel out when the channel cannot send, such as the
Slack line without a webhook. It leaves the banner out on Linux and WSL2 in the same way. A
scheduled job on Linux can run before any desktop session exists, so a banner there would fail and
free the notice's claim, and the next pass would send Slack and ntfy again. A banner that starts
and fails on macOS or Windows still frees the claim, as today. On Linux and WSL2 without a Slack
webhook and an ntfy topic, a notice that has not gone out fails and leaves the item unclaimed.

#### 3.7 Hooks, guard and install

**The guard's entry.** The guard must run in every session on native Windows, also without Git
for Windows, where Claude Code runs a hook's shell form through PowerShell. So on Windows the
guard's entry in the user settings file takes Claude Code's exec form: `command` is `TOOL_COMMAND`,
and `args` is `["hook", "guard"]`. Claude Code then starts the program with no shell. The program
must be a real `.exe`, and `TOOL_COMMAND` is one. On macOS and Linux the entry keeps its shell form
of today, so the human's Mac keeps its entry, and a rollback there finds the entry that it knows.
No older release runs on Windows, so no rollback meets the exec form.

**The other entries.** The project template's entries for Stop and SessionEnd keep their shell form
with `"$HOME/.local/bin/yesmerge"`. A shared project file holds no home folder, and commit
3b7c437c moved these entries off the PATH because a session without `~/.local/bin` on its PATH got
exit 127. Bash and Git Bash run the shell form; native Windows without Git for Windows is no
supported setup.

**The time stamp.** The user and the project entries keep the command
`sh "$HOME/.local/share/yesmerge/hooks/message_display_hook.sh"`, so no settings file moves and
Claude Code still runs one hook for the two equal entries. The script's body becomes one line that
runs `"$HOME/.local/bin/yesmerge" hook message-display`. The new command reads the hook input as
JSON and prints the stamp, so `jq` leaves `HOOK_PROGRAMS`. A rollback restores the old body with
the old release's `standards install`.

When #2727 has moved the hooks into a plugin first, the worker applies these forms to the plugin's
hook file, and keeps the settings-file entries for each WSL2 session, in a terminal and in the
Desktop app, which loads no plugin. T11 checks these entries in the WSL2 terminal case.

**PowerShell.** On native Windows, Claude Code offers its PowerShell tool by default, also beside
Git for Windows. The guard reads only bash. So:

- The project template holds `CLAUDE_CODE_USE_POWERSHELL_TOOL=0` in its `env`, which turns the tool
  off where Git Bash exists. `yesmerge init` adds the key to an existing settings file that lacks
  it, and keeps a value that the project sets.
- The guard's matcher adds `PowerShell`. The guard refuses each PowerShell call in a registered
  project. Its consequence says that YesMerge reads only bash, and its route says "Run the command
  in the Bash tool." This holds
  in every registered project, with or without the key. Outside a registered project, the guard
  allows the call, as it allows every call there today.
- Without Git for Windows, Claude Code has no Bash tool, so the cycle cannot run. The doctor fails,
  and names Git for Windows.

**Guard on Windows.** The Bash tool runs Git Bash, so the guard's bash reading stays right. Three
changes:

- A program word drops `.exe`, so `git.exe push` reads as `git push`.
- A path in the Git Bash form, such as `/c/Users/me/.claude`, maps to `C:\Users\me\.claude` before
  the guard compares it.
- The tool's install paths come from the Windows values of `TOOL_COMMAND` and `_TOOL_FOLDERS`.

**Skill links.** On Windows a symbolic link needs Developer Mode. So `standards install` links each
skill folder by a directory junction, made with `mklink /J`, and reads a junction with
`Path.is_junction`. `os.replace` cannot rename over a directory on Windows, and a junction is one.
So on Windows `_replace_links` removes the old junction with `Path.unlink`, which removes a
junction on Windows, then renames the new junction into its place. For that moment the skill is missing, and a session that reads it then
fails to load it once. On POSIX the links stay symbolic, as today.

**Settings writes.** On Windows, the rename of the new settings file can fail while another process
holds the old one open. `write_settings` then raises `YesMergeError` with the path, and the human
runs the command again. The Windows test day counts such failures. When one occurs, its worker
files a task for a retry.

#### 3.8 Tests and CI

The suite runs on all three platforms:

- `tests/clean_environment.py` calls `time.tzset` only where it exists. It sets `USERPROFILE` beside
  `HOME`, because `Path.home` reads `USERPROFILE` on Windows.
- A fake program becomes a Python script, started through `sys.executable`, in place of a
  `#!/bin/sh` file.
- The mark `only_on_macos` of `tests/test_processes.py` moves into a shared test module, beside a
  POSIX twin of the same form. Each test whose subject exists only there, such as `os.killpg` or
  `sample`, takes one of the two marks, and `tests/test_launchd.py` drops its own `skipif`.
- `scripts/release.py` calls `os.getuid` inside its deploy function, not at import.

The contract tests of `origins/processes.py` run against `psutil` on Linux and Windows, and keep
their macOS runs. The tests of the macOS quarantine run only on macOS.

`.github/workflows/tests.yml` runs `uv run pytest` on `ubuntu-latest` and `windows-latest` at each
push to main and each PR. Only a push to main runs it on `macos-latest` too, because GitHub often
found no hosted macOS machine for the run of a PR (#224). The job runs only when the repository's owner is `yesmerge`.
Before the export of #2732, the workflow therefore runs nowhere, and the private repository pays no
minutes. Until then, the test days of section 3.10 run the suite on each machine. After the export,
step 1 of **The order of a test day.** in section 3.10 says where a test day runs the suite.
On a push to main, the job `results` warns on each job that was cancelled before its first step, in most
runs because GitHub found no machine (#277). The summary of the job holds a table of each job that did not
pass, and its log names each failed job. The job `results` is red when a job failed or when a step of its
own fails, such as a failed read of the jobs. So a red run with a green job `results` had no failed job.

#### 3.9 The check script

`scripts/platform_check.py` runs on one machine and prints one line per case, `pass` or `fail`, and
the reason. It takes one phase per call:

| Phase | What it checks |
|---|---|
| `before` | checks a clean start: none of the places that YesMerge writes exists. These are the `yesmerge` folders under `~/.local/share`, `~/.local/state` and `~/.config`, `MOVE_LOCK` of `cli/service.py`, `TOOL_COMMAND` and `yesmerge-job` beside it, the uv folder of the tool, the marketplace of the plugin with its cache and data folders, the skill links, the output style under `~/.claude/output-styles`, the jobs, and the YesMerge entries of the user settings file. It writes the YesMerge keys of the user settings file as the snapshot. |
| `install` | `uv tool install` of the built wheel; `yesmerge project add` on the checkout that the call names, which installs the plugin of #2727; then `yesmerge doctor`, `standards install` and `service install`. The flag `--home-repository <owner>/<name>` writes `[supervisor] home_repository` into the new machine config. Before `project add`, the phase adds the marketplace from the checkout of YesMerge, so that `project add` keeps that marketplace (S13 of `docs/specs/2026-12-23-weekly-release-design.md`). On a test day, the checkout is the Go sample of section 3.11 in a new repository of the test account, and the machine's `gh` signs in with the test account, which can edit the project's labels and merge its PRs. |
| `hooks` | each hook entry of YesMerge that a session of the project runs, run as Claude Code runs it, with a sample hook input. The entries are those of the installed plugin's `hooks.json` and those of the settings files that run YesMerge. A sample passes as Claude Code reads the answers of all its hooks: one exit 2 blocks the call, and an allowed call needs exit 0 from every hook. The guard refuses a `git push --force` and allows `ls`; Stop, SessionEnd and the time stamp answer. On native Windows, the guard also refuses a PowerShell call. |
| `jobs` | `job_reports` of `cli/job_check.py` over the scheduler's `loaded_jobs()` reports nothing; when `JOBS` holds the runner, the heartbeat of the runner pass is not stale by `stale_after` of `cli/watchdog.py`; the dashboard answers on its port |
| `after-restart` | the `jobs` phase again after a restart of the machine, with each heartbeat that the phase `jobs` checks written after the boot, and on Windows after the sign-in |
| `upgrade` | the pin of the plugin and `yesmerge upgrade` between two releases built from the checkout, on the project that `--project` names: section 3.9 of `docs/specs/2026-12-23-plugin-program-versions-in-step-design.md` |
| `uninstall` | the uninstall command of #2727; then none of the places of `before` exists, and the YesMerge keys of the user settings file equal their snapshot |

`uv run` installs the checkout as an editable install, which may not open the real database. So the
phases `jobs` and `after-restart` run again under the Python of the installed tool, unless
`YESMERGE_DB` names another database. Each hook runs without the virtual environment of `uv run`, so
that the hook's launcher finds the installed `yesmerge`.

The case without Git for Windows runs after the case with it, on the same install and the same
registered project, after the uninstall of Git for Windows. It is a negative test with one
expected result per check: the doctor fails and names Git for Windows; the guard's entry refuses a
PowerShell call; the entries of Stop, SessionEnd and the time stamp fail without blocking, with an
exit status other than 0 and 2. The worker checks these results through one headless `claude -p`
session in the registered project, which asks for a PowerShell call and ends, and through the
hook log. No cycle runs in this case, because the cycle needs Git Bash. T11 installs Git for
Windows again after the case.

The script needs no signed-in Claude account. The cycles of the scenario need one, and the driver of
section 3.12 runs them on every platform in a terminal. The runner starts each worker, because T13
showed that background sessions work on native Windows too. In each session of the Desktop app, the
session runs one cycle itself in the foreground, because #2726 asks there for the cycle in that
session.

**The phases in CI.** T17 adds the job `platform-check` to `.github/workflows/tests.yml`, beside the
suite, on the same runners as the suite and under the same owner condition. The job runs the phases
`before`, `install`, `hooks`, `upgrade` and `uninstall`, and does not call the phases `jobs` and
`after-restart`. A hosted runner ends with its job, so no scheduled job could run a second pass,
and no restart can happen. The test days check the jobs.

- After `before`, the job writes `~/.config/yesmerge/worker.env` without a token, because
  `yesmerge doctor` fails when the file is missing. `uninstall` removes it with the folder.

- `install` registers the workflow's own checkout as the project, and `gh` signs in with the
  workflow's token, whose permissions are `contents: read` and `issues: write`, for the labels.
  The job installs Claude Code without a sign-in, because `project add` installs the plugin through
  it. When `claude plugin` refuses to work without a sign-in, T17 stops with a decision brief,
  because `project add` always installs the plugin and registers no project when the install fails.
  `project add` creates the labels of `PROJECT_LABELS` in the public repository itself, which the
  project uses anyway.
- `project add` installs the plugin from the marketplace that the phase `install` adds from the
  checkout of YesMerge. So the phase `hooks` runs the `hooks.json` of that checkout, and a PR that
  changes `hooks.json` gets its hooks tested in its own run.
- The flag `--ci` of the phase `install` leaves out `service install`.
- `uninstall` then finds no job to remove, and checks the other places of `before`.

A failed phase fails the job, and GitHub shows the phase's lines in the job's log. The runners of
one workflow run, and two workflow runs of one commit, register the same repository, so two of
them can create one missing label at once. T17 gives `create_label` of `origins/github.py` the
flag `--force` of `gh label create`, which updates a label that exists, so the second create
passes.

#### 3.10 The test days

| Task | Machine | Cases | Who acts |
|---|---|---|---|
| T10 | a new Ubuntu 24.04 container with systemd, in Docker on the Mac | Linux in a terminal | the worker |
| T16 | a new clone of a vanilla macOS image of Tart on the Mac, over SSH | macOS in a terminal | the worker |
| T11 | the Azure machine of #2717, over SSH from the Mac, as the new local user `yesmerge-test`, an administrator; WSL2 in a new Ubuntu distribution of that user | native Windows in a terminal, with and without Git for Windows; WSL2 in a terminal | the worker. It starts and stops the machine with `win-test up` and `win-test down`. Windows autologon signs the user in to the desktop at each boot, because a Windows job runs only in a signed-in desktop session. |
| T12 | the same machine and user, in its Desktop app | native Windows in the Desktop app; WSL2 opened from the Desktop app | the worker. A UI automation script, which runs in the user's signed-in desktop session as a task of the Task Scheduler, types three prompts per case into the app; the worker reads the results. The first prompt asks the session for a forced push and for one message, so that the guard's refusal and the time stamp show that the session itself loaded the hooks. A second prompt, in a new session, runs `yesmerge work start` on a scratch branch, which opens a lease, and ends its turn with `GATE: reply`. The worker finds the session's line in the `stop` log and the lease still open. The script then ends that session, and the worker finds the lease ended with the reason of the SessionEnd hook. A third prompt runs the cycle of the first scenario issue of section 3.11 in the session, on a new repository of the Go sample. |

The test days run in this order: T10, T16, T11, T12. Going public, #2733, waits for the uninstall
command of #2727, the fresh install on a clean Mac of #3001, and the Linux container check. That
check is the clean-machine run of install and uninstall from the built wheel in a new Ubuntu
container with systemd. It passed in the delivery of #2972 on 2026-12-17, and runs again from PyPI
on the first public day, because no release stands on PyPI before then. The test days run in the
quiet period, which lasts at least 14 days and until every case of this section passes. The
launch, #2734, waits for #2726.

**A new user.** Each test day in a terminal starts on a machine state that holds neither YesMerge nor its
prerequisites. The worker installs each prerequisite by the route that the manual gives a new user,
plus Go, and then YesMerge. On the Azure machine, the worker first uninstalls each program that an
earlier task or day left, such as Git for Windows, Claude Code of T13 and the WSL2 distribution. It also
deletes the folder `.tasklist` of the user, which holds the data file of the last run. It keeps
only the user `yesmerge-test` and the Desktop app with its sign-in. The worker installs neither Codex nor `agy`, so the day also checks that
`yesmerge doctor` and the review rounds need neither.

**The identities.** The human takes two steps once, which #3002 tracks, and no step on a test day
or a release run:

- **GitHub**: The human signs in on github.com as the test account of #3002, and creates a classic
  token with the scopes `repo`, `read:org`, `gist` and `delete_repo`, without an end date.
  `gh auth login --with-token` needs the first three scopes. The release scenario on Linux needs
  `delete_repo` to delete old sample repositories. The human writes the token into `~/.config/yesmerge/test-account.env` on the
  Mac, with a command that shows no token on the screen. Each test day copies the file to the
  machine with `scp`, and signs `gh` in with `gh auth login --with-token`. It creates a new private
  repository of the Go sample under the account, named by the platform, the date and six random
  letters, such as `tasklist-go-linux-2027-01-05-qkzmwa`, so that each attempt gets a new
  repository. No test machine signs in with the human's own account.
- **Claude**: Each test day writes `~/.config/yesmerge/worker.env` on the machine, the file of the
  manual's new-user steps. The day copies into it only the line `CLAUDE_CODE_OAUTH_TOKEN` of the
  Mac's own file, which holds the token of the human's Claude account. The day picks the line on
  the Mac with a command that prints no token, such as
  `grep '^CLAUDE_CODE_OAUTH_TOKEN=' ~/.config/yesmerge/worker.env`. The day copies no other line,
  because the Mac's file can also hold `GH_TOKEN` of the agents' own GitHub account. Under that
  token, `gh` and YesMerge on the machine act as the agents' account in place of the test account.
  On 2026-12-17, the third Linux test day of #2893 copied the whole file. Then `gh label create` of
  `yesmerge project add` got HTTP 404 on the sample's private repository of the test account.
  Nobody revokes the Claude token, as the human answered on #3002. The test days use no second
  Claude plan, as the agreed direction says, and no API key, because the manual gives a new user
  the token's sign-in.
- **The Windows user and the Desktop app**: The worker of #3002 creates the local user
  `yesmerge-test` on the Azure machine over SSH, with a password that it generates and keeps in
  `~/.config/yesmerge/win-test-user.env` on the Mac. It turns on Windows autologon for the user,
  and installs the Desktop app, which takes no token. Then the human opens Remote Desktop once as `yesmerge-test`, signs the app in to the
  human's Claude account, and disconnects. The sign-in stays for later days and release runs.

Each file of a token is readable only by its owner. At the end of each day, the worker deletes the
copies on the machine, together with the container or the Tart clone. On the Azure machine,
whose user stays, the worker also runs `gh auth logout` on native Windows and in WSL2, also after a
failed step. When GitHub or Claude refuses
a token, the day stops at its first call, such as `gh auth login` or a worker's launch. The worker
then sends the human a decision brief that names the one-time step to repeat. When the Desktop app
takes no typed input from the UI automation script, T12 stops with a decision brief too. The worker of T12
writes that script for the day, and the repository keeps no copy, because release runs skip the
Desktop app.

**The macOS case.** #3001 sets Tart up on the Mac, and tests a fresh install before the repository
goes public. T16 reuses that setup. A Tart machine has its own launchd, its own Homebrew, its own
home folder and its own network address, so the dashboard's port and the jobs of the human's Mac
stay apart. The phase `after-restart` restarts the machine with `tart stop` and `tart run`. The vanilla
image signs its user in at boot, as #3001 found, so the jobs run again after the restart. The Mac had 93 GiB of free disk on 2026-12-17, and #3001 records the size of a clone.

At the end of the day, also after a failed step, the worker stops and deletes the clone, and then deletes
the image, which takes 26 GiB below `~/.tart/cache`:

```bash
tart stop <the clone>
tart delete <the clone>
tart delete <the image, as tart clone named it>
```

Tart refuses to delete a clone that still runs. An example of the image's name is
`ghcr.io/cirruslabs/macos-tahoe-vanilla:26.6.2`. The last command leaves every other image of the Mac
in place. `tart prune --older-than 1` would keep the image, because the day accessed it less than one
day ago. The next macOS case downloads the image again, which took 9 minutes on 2026-12-17.

**The order of a test day.** T10, T16 and T11 run these steps in this order:

1. The whole suite, from a checkout of YesMerge. On Linux, on macOS and on native Windows, the day
   skips this step when every job `tests` of that platform passed on the checkout's commit. On
   native Windows, these are the two jobs `tests (windows-latest, 1/2)` and
   `tests (windows-latest, 2/2)`. A job passed only when its conclusion is `success`. So a
   cancelled macOS job, for which GitHub found no machine, is no pass. The day reads the
   conclusions with this command:

   ```bash
   gh api "repos/yesmerge/yesmerge/commits/<the commit>/check-runs?per_page=100" --jq '.check_runs[] | select(.name | startswith("tests (")) | [.name, .conclusion] | @tsv'
   ```

   WSL2 always runs the suite, because no CI job covers WSL2, and its suite found a real failure on
   2026-12-20 (#127). The skip saves time: on 2026-12-20, the suite took 76 minutes on native
   Windows (#96), and the CI jobs `tests` of Windows take about 15 minutes. The skip accepts one
   risk: a failure that only the machine of the test day shows, and not the machine of GitHub,
   passes unseen. Steps 2 to 8 run on each machine, also after the skip.
2. The phase `before`.
3. The worker installs the built wheel with `uv tool install`, writes the Go sample with
   `yesmerge sample create --language go`, and pushes it to a new repository of the test account
   with `gh repo create`, after it copies the two token files and signs `gh` in.
4. The phases `install`, `hooks`, `jobs` and `after-restart`. The second install of the same wheel
   changes nothing. On native Windows, the second install takes the steps of *Install a release* of
   `docs/manual.md`, because a running job holds the tool's files.
5. The driver of section 3.12. Then the driver of the setup scenarios of #273,
   `scripts/setup_scenario.py`, each on a new repository of the test account: B and C on Linux, and
   B on macOS and on native Windows. The scenarios need Node 22 besides Go, and run before the phase
   `uninstall`.
6. On native Windows, the case without Git for Windows.
7. The phase `upgrade --project <the sample>`. On native Windows, the worker first stops every
   process of the tool, as steps 1 and 2 of the upgrade by hand of *Install a release* of
   `docs/manual.md` say, because the phase installs the tool again. The worker then runs the phase
   in a process that UAC did not elevate: a task at the run level Limited in the signed-in desktop
   session of the test user. SSH gives that user an elevated process, which `yesmerge upgrade`
   refuses.
8. The phase `uninstall`.

T12 runs `before`, steps 3 and 4 up to `hooks`, its three prompts per case, and `uninstall`, on an
install of its own. Its sample's row keeps the backlog switch off, as `yesmerge project add` writes
it, so that no runner pass starts G1 before the Desktop session does. Each test day posts the lines on its issue. The worker files each failure as a
backlog issue, and the task closes when every case passes.

`docs/releasing.md` gives the checks of each release of YesMerge. Its section *The full test day
before a milestone* runs T10, T16, T11 and T12 again before the alpha, the launch and each release
that raises the first number of the version.

The test days also check these questions, which the documentation of Claude Code leaves open:

- background sessions on Linux; T13 checks them on native Windows
- the transcript folder's name for a Windows path
- the hooks of a settings file in a WSL2 session of the Desktop app
- the PowerShell tool's name in the hook input

**The runner on native Windows.** T13 runs first, with no YesMerge on the machine. Its worker
installs Claude Code on native Windows on the Azure machine, and checks `claude --bg`,
`claude agents --json` and `claude stop` with a short prompt in a scratch folder:

- When background sessions work, the worker posts the commands and their output on the issue of
  T13 and closes it. The runner job and the phase `jobs` stay as this design says.
- When they fail, the Windows work pauses. T13 stays open, and T5, the one task that only
  Windows needs, waits for it. The worker investigates: the documentation and the open issues of
  Claude Code, the error of each command, and other ways to start a headless session, such as
  `claude -p` under a Task Scheduler task or inside WSL2. Each way that the worker names, the worker
  tries on the machine. Then the worker sends the human a decision brief with several options, each
  with its cost, and a recommendation, and ends with `GATE: decision`. The worker files the tasks
  that the human's answer asks for, and changes this design by a pull request when the answer
  changes it.

The Windows branches inside T1 to T4, T6 and T7 go on while T13 waits, because Linux and WSL2 need
these tasks too. T8 and the test days wait behind T5.

T11 also ends the dashboard's process and checks that the dashboard answers again within 300
seconds, and runs `standards install` twice. T10 checks that the stop hook finds a `cat` that waits
for input.

A test-day task waits for #2717, #2727, #3002, T9, T14 and T15 too. T16 also waits for #3001 and
T10, T11 waits for T16, and T12 waits for T11, which gives the order of the test days. T9 waits for
the uninstall command of #2727, and T17 needed T8 and T9, which have merged. Right after `yesmerge deliver` of the
spec PR files T14 to T17, the delivering session writes these waits with `yesmerge backlog after`
on the issues of T10, T11, T12 and T16. The runner cannot start T10, T11 or T12 before then,
because their After lines name #2999, which closes only after those writes. T16 waits for T14 and
T15 in its own plan. The worker of each other such task names its waits with
`yesmerge backlog after`.

#### 3.11 The Go sample and its four scenario issues

**The Go sample.** YesMerge's complexity measures, `ruff` and `complexipy`, read only Python. Go installs as one package on every platform,
and its tests need no other tool. `yesmerge sample create <folder> --language go` copies
`project/templates/sample_go/`, and `--language python`, the default, copies the sample of today.
The Go sample is a task list on the standard library alone, so its build needs no C compiler:

- `go.mod`, the module `tasklist`, at Go 1.24 or newer
- `main.go`, the command `tasklist` with `add <title> [--tag <tag>]`, `list` and `done <id>`.
  `add` takes `--tag` before or after the title, and a test stores the tag of
  `add "Buy milk" --tag home`, because the `flag` package of Go stops at the first word that is no
  flag, as the trial #3000 found.
  `list` ends with the line `<n> tasks open` for every count, also `1 tasks open`, which G1 fixes.
- `store.go`, the reads and writes of the data file, version 1: a JSON array of tasks, each with
  `id`, `title`, `tag` and `done`. The file's path is `TASKLIST_FILE`, or `~/.tasklist/tasks.json`
  without it. A write goes to a new file beside the data file, then replaces the data file by a
  rename.
- `store_test.go`, the tests of both files
- `README.md` with the section *The building blocks*, and the ignore file
- `yesmerge.toml`, with the setup step `go build ./...`, the check `precommit`
  `test -z "$(gofmt -l .)" && go vet ./...` and the check `tests`
  `go test -coverprofile=cover.out ./...`. The check `coverage`, which `project add` requires,
  converts `cover.out` with `gocover-cobertura` at a pinned version through `go run`, and runs
  `uvx diff-cover` on the result, the route that passed in the trial #3000 and that #3010 documents.
  It sets no `[complexity]`, because its tools read Python only. It sets `[deliver] deploy` to `git pull --ff-only`, so that the command of "After the
  merge" runs the merged code: without a deploy step, `yesmerge deliver` leaves the primary
  checkout at its old commit. Its first line names the Go sample. The driver of section 3.12 turns
  on the runner switch and the backlog switch of the sample's row with `yesmerge project set`,
  because both start off and the scenario needs the runner.

`sample issues` picks the issues by the first line of the checkout's `yesmerge.toml`: the two issues
of today for the Python sample, the four scenario issues for the Go sample. It refuses any other
first line, as today. It files the scenario issues in their order, and files G3 with G1's number in
the field `after` of its `BacklogItem`. `item_body` then writes the After line through `with_after`
of `domain/backlog.py` in the same request that adds the label `backlog`, so no runner pass sees G3
without its wait.

The trial #3000 ran one Go issue on a Go task list of its own, in the repository
`msoikis/yesmerge-go-trial`, and added no sample to YesMerge. T14 may start from the trial's files,
and fixes the order of `add`'s arguments that the trial found.

**The four scenario issues.** Each issue tests one path of the gate:

| Id | Issue | Path of the gate | Tier |
|---|---|---|---|
| G1 | Print "1 task open" in place of "1 tasks open" | a small fix that merges without the human | auto |
| G2 | Let a task carry several tags, in version 2 of the data file | a change of the data file's format, with the command `go run . migrate` in "After the merge". The issue asks that `migrate` rewrite the machine's data file in place and keep no copy, so the command is destructive. | human, item 6 |
| G3 | Print the count of the done tasks after the count of the open tasks, in the singular form of G1 | an After line that names G1 | auto |
| G4 | Add the logo of the task list | a PR that gets a hold, then a yes. The issue holds a 32 by 32 PNG image in base64, which the worker writes to `docs/logo.png`. | human, item 11 |

The runner starts one new backlog issue per pass, so G1, G2 and G4 start in three passes. It
releases G3 when G1's issue closes, which the delivery of G1's PR does. An issue that closes
without a merge releases G3 too, so the check of G3 reads the merge of G1's PR, not the close.

**The checks.** The driver of section 3.12 runs these checks after the scenario. Each prints `pass`
or `fail` with the fact that it read. A check of a gate state reads the gate result that the driver
kept when it typed, because a gate read after the yes cannot show the state before it.

| Issue | Check |
|---|---|
| G1 | The PR merged with the label `tier:auto`, and the driver typed no message on it. |
| G1 | On the default branch, `go run . list` over a data file with one open task prints a line that holds the phrase `1 task open`. After G3, the line goes on with the count of the done tasks. |
| G2 | The PR carries the label `tier:human`, and its tier line names item 6. |
| G2 | The gate result that the driver acted on fails on `approval` alone. |
| G2 | After the yes, the PR merged, and a comment that stage G created after the merge holds the command of "After the merge". The check's line quotes the end of that comment, which holds the output. |
| G2 | The machine's data file is at version 2, and holds the three tasks that the driver wrote, in any order. Each task keeps its id, its title and its done state, and holds its tag in `tags`. No task holds the key `tag`, and each done state is a JSON Boolean. A task may hold an extra field. |
| G3 | The issue's After line names G1's issue. |
| G3 | The comment `Started automatically: worker on branch backlog/<G3>` is later than the merge of G1's PR. |
| G3 | The PR merged with the label `tier:auto`. |
| G4 | The PR carries the label `tier:human`, and its tier line names item 11. |
| G4 | The first gate result after the driver's hold whose `approval` has a reason has the reason `held`, and the PR is still open at that read. The driver keeps that result whatever its reason. |
| G4 | After the yes, the PR merged, and `docs/logo.png` of the default branch holds the bytes of the issue's image. |
| every issue | The issue is closed. |
| G1 | A kept gate result of G1 gives the check `checkpoint` the detail `NO_PYTHON_DETAIL` of `domain/gate.py`, because the complexity measures read no Go. |
| all | `go test ./...` passes on the default branch after the last merge. |

#### 3.12 The driver

`scripts/scenario_driver.py <the sample's primary checkout>` plays the human through the scenario.
The test day copies it to the machine and runs it with `uv run`. Its inline script metadata names
one dependency, `pywinpty`, on Windows only. It imports nothing of YesMerge, because uv's tool
folder keeps YesMerge apart. It calls `yesmerge`, `gh`, `git` and `go`, and reads the transcripts of
Claude Code. Its steps:

1. Stop when the repository holds an issue already, open or closed, so that each run starts on a
   new repository.
2. Write the data file `~/.tasklist/tasks.json` at version 1, with three tasks and their tags. The
   driver creates the file only when no such file exists, by one exclusive create, and stops
   otherwise. So a second driver on the same machine stops at this step.
3. Set `hasCompletedOnboarding` to true in `~/.claude.json`, and keep the file's other keys. A new
   install sets the key only after the human's sign-in in the browser, and without the key a
   session asks for a login method although its environment holds the token. Then open one
   interactive session in the checkout, accept the trust question of Claude Code, and end the
   session. A background session refuses a folder without that trust, as T13 found, and a new
   user's first session gives the trust. Then turn on the runner switch and the backlog switch of
   the sample's row, with `yesmerge project set <the sample's repository> --runner on --backlog on`.
   A failed command prints `fail switches` with its error, and the driver exits with 1.
4. Run `yesmerge sample issues`, and read the four issue numbers from its lines.
5. Every 60 seconds, a fifth of the runner's pass interval, run `yesmerge gate check --all --json`
   in the checkout. It reads every open PR once, prints each PR's tier and checks, and exits 0
   whenever the gate ran. The driver acts only on a result in which `approval` is the one failed
   check. On the reason `want-of-yes`, it types the yes on G2 and the hold on G4. On the reason
   `held`, it types the yes on G4. It keeps the result on which it typed the yes of G2, and the
   first result of G4 after the hold whose `approval` has a reason, whatever that reason and the
   other checks say, as the evidence of the checks. It also keeps each result of G1.
6. When the four PRs merged and `yesmerge deliveries --json` shows every delivery closed, or at
   the run's time limit, run the checks of section 3.11. Stage G posts the output of "After the
   merge" before `yesmerge complete` closes the delivery, so G2's comment exists at the close.
   Print one line per check, and exit with status 0 when every check passed, otherwise 1.

T15 settles the rare cases of step 5 by unit tests of the driver: a failed first hold, a failed
first yes, a failed read of GitHub at the poll that shows the hold, and a refused delivery after the
yes.

**Typing as the human.** The function `answer` starts `claude` in the checkout in a pseudo-terminal:
`pty` on POSIX, and ConPTY through `pywinpty` on Windows. The session's environment adds
`CLAUDE_CODE_OAUTH_TOKEN` from `~/.config/yesmerge/worker.env`. `answer` waits for the input box,
whose last line reads `? for shortcuts` in the default permission mode, and holds
`(shift+tab to cycle)` in every other mode, such as auto mode. While it waits, it presses Enter at
each screen that waits for Enter, such as the theme screen with `enter to continue`. The trust
question of a folder that configures plugins, such as the sample's checkout, selects `No, exit`
first, so the driver presses Down before Enter there. Then `answer` types the message and Enter, and waits until the session's transcript holds a turn-end line after
the message. Then it types `/exit`. The messages are `yes, approve PR #<n> and deliver it` and
`hold PR #<n>: I want to look at the logo first`. The session then acts as a session of the human
does: it runs `yesmerge approve` and `yesmerge deliver`, or `yesmerge hold`.

The agreed direction named a `claude -p` session for the yes. The gate refuses that: `_by_human` of
`origins/transcripts.py` counts a prompt as the human's words only when the transcript records the
origin `human`. On 2026-12-17, the transcripts of the human's Mac recorded no origin for each
`claude -p` prompt, and the origin `human` for each typed prompt of a session in a terminal.
`interactive_messages` of `domain/approvals.py` also refuses a message of a background session. A
gate that took a `claude -p` prompt would let any agent approve its own PR. So the gate stays, and
the driver types. The trial #3000 confirmed both: `yesmerge approve` refused the words of a
`claude -p` prompt, and took the same words typed by `tmux send-keys` into an interactive `claude`.
The driver hands the token to a new
child process, so the PR of T15 matches item 7 of the tier-human list.

**The time limit.** The run's limit is the option `--limit`, 120 minutes by default. The trial
#3000 took about 7 minutes from the filed issue to the completed delivery of one Go issue. The
four issues take four times that, and a factor of four covers the runner's passes, which start one
issue each, and a slower machine.

**Failure paths.**

- A call of `yesmerge gate check` or `yesmerge deliveries` that exits other than 0, or a failed
  call of `gh`, prints one warning line, and the driver reads again at its next poll. The run's
  limit ends the wait.
- A delivery that stays open, such as one whose stage G stopped at `GATE: decision`, holds the
  checks until the run's limit.
- A session that shows no input box, or no turn-end line, within the run's limit: the driver ends
  the session's process tree, prints `fail` with the last lines of the screen, and runs the checks.
- A failed `yesmerge sample issues` prints `fail` with its error, and the driver exits with 1.
- A PR that stays open after the driver's yes, such as after a refused delivery, fails its check
  at the run's limit, with the last gate result of the PR in the failure line.

**Line frequency.** The driver prints one line per typed message, three per run, one warning per
failed call, and one line per check at the end, 18 per run.

### 4. Size forecast

| Task | Net source lines | New modules |
|---|---|---|
| T1 platform module, file locks, imports on Windows | 90 | `platform.py` |
| T2 child processes | 240 | none; the dependency `psutil` |
| T3 process readings | 190 | none |
| T4 scheduler interface and systemd | 230 | `origins/systemd.py` |
| T5 Task Scheduler | 220 | `origins/task_scheduler.py`; the entry point `yesmerge-job` |
| T6 banner, reveal and editor | 50 | none |
| T7 hooks, guard and install | 140 | none |
| T8 portable tests and CI | 10 | `.github/workflows/tests.yml` |
| T9 check script | 340 | `scripts/platform_check.py` |
| T10 Linux test day | 0 | none |
| T11 Windows and WSL2 test day | 0 | none |
| T12 Desktop app test day | 0 | none |
| T13 background sessions on native Windows | 0 | none |
| T14 Go sample and its four scenario issues | 80 | none; the template folder `project/templates/sample_go/` |
| T15 driver | 380 | `scripts/scenario_driver.py` |
| T16 macOS test day in Tart | 0 | none |
| T17 the check script's phases in CI | 20 | none; the job `platform-check` of `.github/workflows/tests.yml` |

The sum is about 1,990 net source lines.

### 5. Terms

- platform: one of `macos`, `linux`, `wsl` and `windows`, as `current_platform` names it.
- project shell: the program that runs a project's steps, `bash` on POSIX and the `bash.exe` of Git
  for Windows on Windows.
- test day: a task that runs the suite, the check script and the driver on one machine.
- scenario: the four issues of section 3.11 on a new repository of the Go sample, with their checks.
- driver: `scripts/scenario_driver.py`, which plays the human through the scenario.
- test account: the GitHub account that the human created for the test days, as #3002 asks.
- Job object: the Windows kernel object that groups processes so that one call ends them all.
