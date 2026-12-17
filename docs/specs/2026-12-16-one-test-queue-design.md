# Run one full test suite at a time on a machine, at low priority: design

## Head

### Problem

On 2026-12-16 at 20:31 local time, the Mac (10 cores, 16 GB) reached a load average of 139. Two
full suites ran, each under `pytest -n auto`: the merge-result rerun of `yesmerge deliver` for
#2943, and the evidence run of #2917.

Evidence runs already wait for one test slot, and none overlapped in December. The delivery rerun
has a slot of its own, and 29 of 55 reruns in December ran beside an evidence run.

A waiting run prints nothing until it takes the slot, waits without a limit, and runs at normal
priority.

### Proposal

Every full run of `[checks] tests` on a machine waits in one queue for the machine's one test slot.

- The delivery rerun loses its own slot. It waits in the same queue, ahead of every evidence run.
- A waiting run prints its place, such as `waits for a test slot, number 2 in the queue`, which
  the heartbeat and the dashboard's worker log show.
- A run that waits 60 minutes fails with a message that names the run that holds the slot: its
  PR, its checkout, its process id and its start time.
- Each check of `yesmerge evidence run` and of the delivery rerun runs at low OS priority: under
  `nice` on Linux and macOS, and at the below-normal priority class on Windows.
- Only the run of `[checks] tests` holds the slot. `[checks] precommit` and the coverage report
  run outside it, and a single test file that an agent runs never enters the queue.
- The key `test_slots` of the machine config goes. A machine config that still sets it fails to
  load, and the error names the key. `worker_cap` keeps its job.

### Architecture

```mermaid
flowchart LR
  E[yesmerge evidence run] -->|ticket, rank 1| Q[queue folder of tickets]
  D[merge-result rerun of yesmerge deliver] -->|ticket, rank 0| Q
  Q -->|first in the queue| S[slot lock file with its holder line]
  S --> T["[checks] tests, at low priority"]
```

### New parts

- The queue folder `test-slots/queue/` holds one ticket per waiting run, because "a delivery's
  rerun goes before a worker's evidence run in the queue". The slot's lock file comes closest, but
  a lock file shows only whether someone holds it, not who waits and in which order.
- The holder line in the slot's lock file names the run in the slot, because "a suite whose wait
  ends fails with a message that names the holder of the lock". The time in `runner.lock` comes
  closest, and the task of the holder line moves its write and read into functions that both locks
  call.
- The wait limit is 60 minutes, twice the longest wait in the log, 28.4 minutes. The `timeout` of
  `[deliver.merge_result]` comes closest, but evidence checks have no time limit.
- The test slot of `cli/test_slots.py` and its lock `take_lock` replace the new machine-wide lock
  of the agreed direction.

### Size

Three tasks, about +148 net source lines, no new table or service.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | The merge-result rerun of `yesmerge deliver` and `yesmerge evidence run` take the same one slot, the lock file `test-slots/tests.lock`. The files `delivery.lock` and `evidence-<k>.lock` go, and so does the key `test_slots` of the machine config. |
| S2 | A waiting delivery rerun takes the slot before every waiting evidence run. Runs of the same rank take the slot in the order in which they asked. |
| S3 | A run tries for the slot only while no live ticket stands before its own ticket. |
| S4 | A run whose first look does not take the slot prints `waits for a test slot, number <p> in the queue`, and prints the line again each time `<p>` changes. It flushes standard output at once. `<p>` is 2 plus the count of live tickets before the run's own ticket, because the run in the slot is number 1. |
| S5 | Only the command of `[checks] tests` runs under the slot, in `yesmerge evidence run` and in the delivery rerun. An evidence run whose tests do not run, such as a carried result, takes no slot. |
| S6 | The run that holds the slot writes its holder line into the slot's lock file: the program, the PR, the checkout, the process id and the start time. |
| S7 | A run that waits `SLOT_WAIT_LIMIT_MINUTES` (60) raises `YesMergeError` with the holder line. |
| S8 | Each check command of `yesmerge evidence run` and each check step of the delivery rerun starts at low OS priority, and its children inherit the priority. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `cli/test_slots.py` | changes: one entry `test_slot(kind, pr)` for both programs, the queue, the position line, the limit | it already owns the slots and their wait |
| `store/connection.py` `take_lock` | reuses for the tickets and the slot | it locks on POSIX and on Windows, and the OS frees the lock of a dead holder |
| `store/slot_locks.py` `held_lock` | keeps for the slots of `cli/challenge_rule.py` only | one slot needs one try of `take_lock(file, 0)`, not a search of a list |
| `cli/runner_lock.py` | T2 moves the write and the read of its holder text into shared functions | S6 writes and reads the same kind of text |
| `test-slots/delivery.lock`, `test-slots/evidence-<k>.lock` | removes | S1 |
| `test-slots/tests.lock` | adds, in place of the two files above | S1 |
| `test-slots/queue/` | adds | S2, S3, S4 |
| `test_slots` of the machine config | removes | S1: the agreed direction asks for one lock that needs no setting |
| `origins/command.py` `new_group` | changes: an option for the below-normal priority class on Windows | S8 |
| `cli/evidence.py` `_tests_result` | changes: holds the slot around the tests command only | S5 |
| `cli/deliver.py` merge-result rerun | changes: holds the slot around the tests step only | S5 |

### 3. Design

#### 3.1 The queue

A ticket is named `<rank>-<asked>-<pid>.ticket`. `<asked>` is the time of the request in
nanoseconds, zero-padded to 20 digits, so that the order of the names is the order of the queue.

A run first creates its ticket and locks it with `take_lock(handle, None)`, which waits until the
lock is free. A reader's test of the new ticket can hold the ticket's lock for a moment, and the
wait keeps that test from failing the owner. The run holds the ticket's lock until it closes the
ticket.

Then the run looks at once, and again every `SLOT_WAIT_SECONDS` (5). At each look, it lists the
queue folder and counts the live tickets whose names sort before its own. It tests a ticket with
`take_lock(handle, 0)`, and closes the handle at once. When the count is 0, the run tries the slot
once with `take_lock(file, 0)`. Otherwise, or when the try fails, it waits for the next look.

Decision: tickets in files, not rows of the database. The OS frees the lock of a killed waiter, so a
dead ticket never blocks the queue. A row would need a sweep of dead rows. Trade-off: a killed
waiter leaves a small file in one more folder beside the database.

Decision: the queue stays under the folder of the database, as the slots are today. A test that
sets `YESMERGE_DB` then gets a queue of its own, and never waits for the suite that runs the test.

Failure path: a ticket that disappears between the list and the try counts as gone. A run closes
and then removes its own ticket in a `finally` block, when it takes the slot, fails at the wait
limit or ends in another way. Windows needs the close first, because there a process cannot remove
a file that it holds open. A killed waiter leaves its ticket, which nobody locks, so the ticket counts as no live
ticket and blocks nobody. No reader removes another run's ticket. On Windows, a reader that has the
ticket open for its test makes the owner's removal fail with `PermissionError`. The owner then
leaves the ticket, which also counts as no live ticket. Any other `OSError` raises.

Two runs at once: each run writes and removes only its own ticket, whose name holds its process id.
Only the holder of the slot writes the holder line.

Line frequency: the position line comes once at the start of each wait and once at each change of
`<p>`. The line `took the test slot` stays, once per run.

#### 3.2 The holder line and the wait limit

After it takes the slot, the run truncates the slot's lock file and writes one line, such as
`yesmerge evidence run, PR #2917, /path/to/checkout, pid 4121, since 18:26:49 UTC`. On Windows the
lock covers one byte at a far offset, so the text stays readable.

When a run has waited `SLOT_WAIT_LIMIT_MINUTES`, it raises `YesMergeError`:
`waited 60 minutes for a test slot, number <p> in the queue; held by: <the holder line>`. The lock
file keeps the line of the last holder after that holder ends. So a `<p>` above 2 says that a live
ticket also blocks the run, and the named holder may have ended. When no holder has written a line
yet, the message holds `a run that has not written its holder line yet` in place of the holder
line. The evidence run then exits 1, and the delivery
closes its row before the merge, as any failed step of the rerun does.

Line frequency: none in normal operation. The longest wait in the log of tool runs since
2026-11-03 is 28.4 minutes, in 229 waits.

#### 3.3 Low priority

On POSIX, the check command starts as `nice -n 10 <the shell> <the command>`. Every child, such as a
pytest-xdist worker, inherits the niceness. On Windows, `new_group` adds
`BELOW_NORMAL_PRIORITY_CLASS` to the creation flags. A child of a below-normal process inherits
that class.

Decision: `nice`, not `taskpolicy -b`, on macOS. The background policy of `taskpolicy` keeps a
process on the efficiency cores of Apple silicon and throttles its disk, so a suite would run
several times slower. Trade-off: `nice` gives the CPU to other processes only when they compete,
and does not lower the disk priority.

Failure path: on a machine without `nice`, the check cannot start, and the launcher raises
`YesMergeError`, which names `nice`. `nice` ships with macOS and with the coreutils of every Linux.

#### 3.4 The scope of the slot

`yesmerge evidence run` takes the slot inside `_tests_result`, around the run of `[checks] tests`
only, and the command inherits the slot's descriptor as today. The delivery rerun runs its setup
steps and `precommit` first, then takes the slot for the `tests` step only.

### 4. Size forecast

- T1, the queue with the delivery first, the position line, the one slot and the narrower scope: +78.
- T2, the holder line and the wait limit: +40.
- T3, low priority: +30.
- No new module, table or service.

### 5. Terms

- ticket: the file of one waiting run in the queue folder `test-slots/queue/`.
- rank: the first part of a ticket's name, 0 for a delivery rerun and 1 for an evidence run.
- reader: a waiting run that tests the tickets before its own.
- live ticket: a ticket whose lock another process holds, so that a reader's try of its lock fails.
- position line: the line `waits for a test slot, number <p> in the queue` of a waiting run.
- holder line: the line that the holder of the slot writes into the slot's lock file.
