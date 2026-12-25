# A benchmark of YesMerge against bare Claude Code: plan

## Design spec

`docs/specs/2026-12-25-benchmark-against-bare-claude-code-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1, S3 and S10 for the arm `bare`; section 3.5, *The machine of a trajectory*, without the audit; steps 1, 3 and 4 of section 3.6, *A step*; the records of section 3.7, *The records and the measures* | `benchmark run --arm bare`, the format of a roadmap folder, the format of a record, the functions that start a container and run a command in it, and the toy roadmap | nothing |
| T2 | S7, S8, S9 and S11; the audit, the failure path and the lock of section 3.5; steps 5 and 6 and the step cap of section 3.6 | the bug reports, the second checkpoint, `--resume`, and the audit of a step's transcripts | the step loop, the record format and the container functions of T1 |
| T3 | S2 and S4; section 3.2, *The arms*; section 3.3, *Stops and the scripted human*; the tokens and the readiness check of section 3.5 | the arms `bare-review`, `skills` and `yesmerge`, the stop rows of a record, the benchmark image, and the prompts | the step loop, the record format and the container functions of T1 |
| T4 | S12 and the report of S13; the measures of section 3.7; the analysis of section 3.8, *The pilot and the full run* | `benchmark report` | the record format of T1 |
| T5 | S5, S6 and S14; section 3.1, *The claims under test*; section 3.4, *The seed and the roadmap*; the first bullet of section 3.9, *Publication* | the roadmap repository at its frozen commit, and `docs/benchmark/protocol.md` | the format of a roadmap folder of T1, and the prompts of T3 |
| T6 | S13 and S15; the pilot of section 3.8 | the pilot's report, and the decision brief on the full run | every part of T1 to T5 |

## Tasks

```yaml
name: benchmark-against-bare-claude-code
tasks:
  - id: T1
    title: Run the bare arm over a toy roadmap in a container, and grade each task with hidden tests
    start_after: []
    forecast: 350
    where: [benchmark/__init__.py, benchmark/__main__.py, benchmark/run.py, benchmark/container.py, benchmark/grader.py, benchmark/roadmap.py, benchmark/toy_roadmap/, benchmark/README.md, tests/test_benchmark_run.py, docs/architecture.md, pyproject.toml]
  - id: T2
    title: File a bug report for each failing task, and add the step cap, the resume and the audit
    start_after: [T1]
    forecast: 220
    where: [benchmark/feedback.py, benchmark/audit.py, benchmark/run.py, tests/test_benchmark_feedback.py, tests/test_benchmark_audit.py]
  - id: T3
    title: Add the arms bare-review, skills and yesmerge, and the scripted human that answers each stop
    start_after: [T1]
    forecast: 340
    where: [benchmark/arms.py, benchmark/human.py, benchmark/image/Dockerfile, benchmark/run.py, scripts/scenario_driver.py, tests/test_benchmark_arms.py]
  - id: T4
    title: Add benchmark report, which computes the measures and the paired analysis from the records
    start_after: [T1]
    forecast: 280
    where: [benchmark/report.py, benchmark/__main__.py, tests/test_benchmark_report.py]
  - id: T5
    title: Pick the seed, write the roadmap with its hidden tests, and freeze the protocol
    start_after: [T1, T3]
    forecast: 0
    where: [docs/benchmark/protocol.md, benchmark/README.md]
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
   repository and commit, and the ordered tasks. A task holds its title, its body, its hidden test
   files and the symptom line of each test. The function that loads a folder refuses a task without
   a hidden test.
3. Add the toy roadmap `benchmark/toy_roadmap/`: the Python sample of `yesmerge sample create` as
   the seed, and two tasks with one hidden test each, which call the sample's CLI. The toy roadmap
   is public, and serves only the driver's own tests and a first try of a reader.
4. Add `benchmark/container.py` with five functions:
   - one starts the container of a trajectory;
   - one runs a command in the container as the new user;
   - one writes the tokens through the input of `docker exec`;
   - one copies a folder out;
   - one removes the container.

   Move a call out of `scripts/linux_scenario.py` only where both callers need the same function.
5. Add `benchmark/grader.py` with the function of a checkpoint. The function runs the hidden tests
   of every released task against the deployed app, runs a failing test a second time, and returns
   the result of each test.
6. Add `benchmark/run.py` with the step loop for the arm `bare`:
   - Create the trajectory's private repository from the seed, and add the file of project facts and
     `RISKS.md`.
   - For each task, start the headless session with the prompt of *Examples* of the head, and wait
     for its end.
   - Run the first checkpoint, copy the transcripts out, and append the record to `records.jsonl`.
   - Read the tokens of the step with the reader of `src/yesmerge/origins/transcripts.py`.
7. Add `benchmark/__main__.py` with the command `run` and its flags `--arm`, `--block` and
   `--roadmap`.
8. Write `tests/test_benchmark_run.py` with the fake Docker program of
   `tests/test_linux_scenario.py`:
   - one system test that runs `benchmark run --arm bare` over the toy roadmap, and checks the calls
     and the two records;
   - one parametrized test of the refusals of the roadmap loader;
   - one test of the second run of a failing hidden test.
9. Add `benchmark/README.md` with the two commands of the head, and add the folder to
   *The building blocks* of `docs/architecture.md`.
10. Run `uv run pytest tests/test_benchmark_run.py tests/test_architecture.py`. Then run
    `uv run python -m benchmark run --arm bare --block 0 --roadmap benchmark/toy_roadmap` once
    against real Docker, and write what the two records hold into the stage-D record.
