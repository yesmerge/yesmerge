# Run one full test suite at a time on a machine, at low priority: plan

## Design spec

`docs/specs/2026-12-16-one-test-queue-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S5; section 3.1, *The queue*, and section 3.4, *The scope of the slot* | `test_slot(kind, pr)` of `cli/test_slots.py`, which yields the slot's descriptor; the queue loop with its position line | `take_lock` |
| T2 | S6, S7; section 3.2, *The holder line and the wait limit* | the holder line in the slot's lock file; `YesMergeError` after `SLOT_WAIT_LIMIT_MINUTES` | the queue loop of T1 |
| T3 | S8; section 3.3, *Low priority* | the check commands of `yesmerge evidence run` and of the delivery rerun at low priority | nothing of T1 or T2 |

## Tasks

```yaml
name: one-test-queue
tasks:
  - id: T1
    title: Queue the delivery rerun ahead of evidence runs for the machine's one test slot
    start_after: []
    forecast: 78
    where: [src/yesmerge/cli/test_slots.py, src/yesmerge/cli/evidence.py, src/yesmerge/cli/deliver.py, src/yesmerge/config/__init__.py, tests/test_test_slots.py, tests/test_evidence.py, tests/test_deliver.py, tests/conftest.py, docs/architecture.md]
  - id: T2
    title: Name the holder of the test slot, and end a wait for the slot after 60 minutes
    start_after: [T1]
    forecast: 40
    where: [src/yesmerge/cli/test_slots.py, src/yesmerge/cli/runner_lock.py, src/yesmerge/store/slot_locks.py, tests/test_test_slots.py, tests/test_runner_pass.py]
  - id: T3
    title: Run the checks of evidence runs and delivery reruns at low OS priority
    start_after: []
    forecast: 30
    where: [src/yesmerge/origins/command.py, src/yesmerge/project/commands.py, src/yesmerge/cli/evidence.py, src/yesmerge/cli/deliver.py, tests/test_origin_command.py, tests/test_project_commands.py]
```

## Task 1

1. In `cli/test_slots.py`, replace `evidence_slot` and `delivery_slot` with one context manager
   `test_slot(kind, pr)`. Its `kind` is the delivery rerun or the evidence run, and gives the rank
   of the ticket.
2. Make the one slot the lock file `test-slots/tests.lock`. Remove `DELIVERY_SLOT_NAME` and
   `evidence_lock_files`.
3. Build the queue of section 3.1, *The queue*: the ticket and its lock, the count of live tickets
   before the run's own, the try of the slot, and the removal of the run's own ticket.
4. Print the position line of S4 with `flush=True`. Keep the line of the wait in the log of tool
   runs for the evidence run.
5. In `cli/evidence.py`, take the slot inside `_tests_result`, around the tests command only. Give
   `_CheckPlace` the field `slot: int | None`, None outside the slot. Pass `_run_logged` a copy of
   the place with the slot's descriptor for the tests command alone.
6. In `cli/deliver.py`, run the setup steps and `precommit` of the merge-result rerun outside the
   slot. Run the `tests` step inside `test_slot` with the delivery's kind.
7. Remove the key `test_slots` from `MachineConfig` in `config/__init__.py`. Run `git grep` for
   `test_slots` and for `evidence-1`, and fix each hit outside `docs/history/`, such as the lines
   about the slots in `docs/architecture.md`.
8. In `tests/test_test_slots.py`, test the queue with two processes:
   - A delivery ticket that asks after an evidence ticket takes the slot first.
   - A ticket that nobody locks counts as no live ticket.
   - A new run leaves a free slot to an older run whose ticket is live. Free the slot while the
     older run sleeps between two looks.
   - A run behind one live ticket prints `number 3 in the queue`.
9. In `tests/test_deliver.py`, change
   `test_the_merge_result_rerun_takes_its_own_slot_while_evidence_runs_hold_every_other` to check
   that the rerun waits for the slot that an evidence run holds.
10. In `tests/test_evidence.py`, change `test_each_check_inherits_the_lock_of_its_test_slot` to
    check that only the tests command inherits the slot's descriptor. Change every other test that
    names `evidence_slot`, `delivery_slot` or `evidence_lock_files`.
