# A benchmark of YesMerge against bare Claude Code: plan

## Design spec

`docs/specs/2026-12-25-benchmark-against-bare-claude-code-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1, S3 and S10 for the arm `bare`. Of section 3.5, *The machine of a trajectory*: the container, the repository, production and the Claude token. Steps 1 to 4 of section 3.6, *A step*, with the id of an item and the answer to a `STOP:` line. Of section 3.5: the readiness check of the seed. The four record kinds of section 3.7, *The records and the measures*. | `benchmark run --arm bare`, the format of a roadmap folder, the format of each record kind with one example record, the container functions, the benchmark image and the toy roadmap | nothing |
| T2 | S7, S8, S9, S11 and S17. Of section 3.5, *The machine of a trajectory*: the audit, the failure path and the lock. Of section 3.6, *A step*: steps 5 and 6, the app task and the two caps. Of section 3.7, *The records and the measures*: the resume. Of section 3.9, *Publication*: the search for a secret. | the bug reports, the second checkpoint, `--resume`, the audit, the limit of the pilot, and `benchmark audit --secrets` | the step loop, the record format and the container functions of T1 |
| T3 | S2 and S4. Section 3.2, *The arms*, without the pick of the skill set. Section 3.3, *Stops and the scripted human*. Of section 3.5, *The machine of a trajectory*: the sign-ins of Codex and the Antigravity CLI, and the readiness check of the reviewers. | the arms `bare-review`, `skills` and `yesmerge`, the reader of `benchmark/skill_set.toml`, the answers to an early end and to a `yesmerge` stop, and the prompts of `bare-review` and `yesmerge` | the step loop, the record format, the image and the container functions of T1 |
| T4 | S12 and the report of S13. The measures of section 3.7, *The records and the measures*. The analysis of section 3.8, *The pilot and the full run*, with the rule of section 3.1, *The claims under test*, on when a claim holds. | `benchmark report` | the record format and the example records of T1 |
| T5 | S5, S6, S14 and S18. Section 3.4, *The seed and the roadmap*. Of section 3.2, *The arms*: the pick and the setup of the skill set. Of section 3.9, *Publication*: the bullets **Before the runs**, **The conflict of interest** and **One command**, and the last sentence of **A secret in a transcript**. | the preparation brief for the human, the roadmap repository at its frozen commit, `benchmark/skill_set.toml` and `docs/benchmark/protocol.md` | the format of a roadmap folder of T1, and the reader of `benchmark/skill_set.toml` and the prompts of T3 |
| T6 | S13 and S15. The pilot of section 3.8, *The pilot and the full run*. | the pilot's report, the decision brief on the full run, and the backlog issue of the full run and of S16 | every part of T1 to T5 |

## Tasks

```yaml
name: benchmark-against-bare-claude-code
tasks:
  - id: T1
    title: Run the bare arm over a toy roadmap in a container, and grade each task with hidden tests
    start_after: []
    forecast: 380
    where: [benchmark/__init__.py, benchmark/__main__.py, benchmark/run.py, benchmark/container.py, benchmark/grader.py, benchmark/roadmap.py, benchmark/toy_roadmap/, benchmark/image/Dockerfile, benchmark/README.md, tests/test_benchmark_run.py, docs/architecture.md, pyproject.toml]
  - id: T2
    title: File a bug report for each failing task, and add the step cap, the resume and the audit
    start_after: [T1]
    forecast: 240
    where: [benchmark/feedback.py, benchmark/audit.py, benchmark/run.py, benchmark/__main__.py, tests/test_benchmark_feedback.py, tests/test_benchmark_audit.py]
  - id: T3
    title: Add the arms bare-review, skills and yesmerge, and the scripted human that answers each stop
    start_after: [T1]
    forecast: 320
    where: [benchmark/arms.py, benchmark/human.py, benchmark/image/Dockerfile, benchmark/run.py, scripts/scenario_driver.py, tests/test_benchmark_arms.py]
  - id: T4
    title: Add benchmark report, which computes the measures and the paired analysis from the records
    start_after: [T1]
    forecast: 280
    where: [benchmark/report.py, benchmark/__main__.py, tests/test_benchmark_report.py]
  - id: T5
    title: Pick the seed, write the roadmap, show the preparations to the human, and freeze the protocol
    start_after: [T1, T3]
    forecast: 0
    where: [docs/benchmark/protocol.md, benchmark/skill_set.toml, benchmark/README.md]
  - id: T6
    title: Run the pilot of three blocks, and report its measures and the size of the full run
    start_after: [T2, T3, T4, T5]
    forecast: 0
    where: [docs/benchmark/pilot-report.md]
```

## Task 1

1. Add the package `benchmark/` at the top of the repository, outside `src/`, so that the wheel of
   YesMerge leaves it out. Add the folder to the paths of ruff and of the type check in
   `pyproject.toml`.
2. Add `benchmark/roadmap.py` with the model of a roadmap folder. The model holds the seed's
   repository and commit, the scripts `deploy` and `verify`, and the ordered tasks. A task holds
   its title, its body, the file count of upstream's change and its hidden test files. A hidden
   test holds its symptom line and the last task at which it is valid. The function that loads a
   folder refuses a task without a hidden test, and a task text or a symptom line that holds the
   canary.
3. Add the toy roadmap `benchmark/toy_roadmap/`. Its seed is a Python app of about 100 lines that
   serves an HTTP API with a health endpoint. The folder holds `deploy` and `verify`. It has two
   tasks with one hidden test each. The toy roadmap is public, and serves only the driver's own
   tests and a first try of a reader.
4. Add `benchmark/container.py` with seven functions:
   - one starts the container of a trajectory;
   - one runs a command in the container as the new user;
   - one writes the tokens through the input of `docker exec`;
   - one runs a script of the host through the input of `docker exec`;
   - one reads the served commit, as *The served commit* of section 3.5 says;
   - one copies a folder out;
   - one removes the container.

   Move a call out of `scripts/linux_scenario.py` only where both callers need the same function.
   Add `benchmark/image/Dockerfile`, which starts from the image of
   `scripts/linux_scenario/Dockerfile`.
5. Add `benchmark/grader.py` with the function of a checkpoint. The function takes the count of
   released tasks. It runs each hidden test from its own task through its last valid task against
   the deployed app, and runs a failing test a second time. It returns the result of each test.
6. Add `benchmark/run.py` with the step loop for the arm `bare`:
   - Create the trajectory's private repository from the seed. Add the file of project facts,
     `RISKS.md` and a copy of the roadmap folder's two scripts.
   - Run the readiness check with the scripts of the roadmap folder, not with the repository's
     copies.
   - For each task, append the `handover` record. Build the command of the headless session with
     `headless_command`, with the prompt of *Examples* of the head, and wait for its end.
   - Resume a session that ends with a `STOP:` line: build the command again with `--resume` in
     place of `--session-id` and the prompt "Yes, go on.", and note the stop.
   - Copy the transcripts out, and read the tokens of the step with the reader of
     `src/yesmerge/origins/transcripts.py`.
   - Append the step record to `records.jsonl`, run the first checkpoint, and append the checkpoint
     record with the served commit.
   - After the last task, measure the default branch, and append the trajectory record.
7. Add `benchmark/__main__.py` with the command `run` and its flags `--arm`, `--block` and
   `--roadmap`.
8. Write `tests/test_benchmark_run.py` with the fake Docker program of
   `tests/test_linux_scenario.py`:
   - one system test that runs `benchmark run --arm bare` over the toy roadmap, and checks the first
     launch, a resumed turn and the token counts of the records;
   - one test of the first and the last task of a hidden test's valid range;
   - one parametrized test of the refusals of the roadmap loader;
   - one test of the second run of a failing hidden test;
   - one test that a changed `./verify` of the repository leaves the driver's check as it was;
   - one test of a served commit that is unknown.
9. Add `benchmark/README.md` with the two commands of the head, and add the folder to
   *The building blocks* of `docs/architecture.md`.
10. Run `uv run pytest tests/test_benchmark_run.py tests/test_architecture.py`. Then run
    `uv run python -m benchmark run --arm bare --block 0 --roadmap benchmark/toy_roadmap` once
    against real Docker, and write what the records hold into the stage-D record.
