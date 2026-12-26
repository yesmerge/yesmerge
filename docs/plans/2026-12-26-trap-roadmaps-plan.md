# Trap roadmaps that every arm of the benchmark runs: plan

## Design spec

`docs/specs/2026-12-26-trap-roadmaps-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | section 3.1, *A trap roadmap*, without the seed branch; section 3.3, *The answer key*; section 3.4, *The results folder and the limits*; S4, the step cap | the table `[trap]` and the key `answer` of `roadmap.toml`; the answer key of the scripted human; `~/benchmark-traps/` and its limits | `benchmark/roadmap.py`, `benchmark/human.py`, `benchmark/run.py` |
| T2 | section 3.5, *The trajectory record of a trap*; section 3.7, *The report of the traps* | the complexity of the measured files and the fired features of the `trajectory` record; `benchmark report --traps` | T1's `[trap]` and results folder |
| T3 | section 3.6, *The count at once* | `yesmerge direction repeated-problems`; the driver's call after each step of a trap with `count_repeated = true` | T1's `[trap]` |
| T4 | section 3.1, the seed branches; section 3.2, *The six traps*; section 3.8, *The checks of a trap*; S10, the section of the protocol | the six trap roadmaps in `traps/` of the roadmap repository, with their hash in the protocol | T1's format, T3's count |
| T5 | section 3.9, *The pilot* | the report of block 1 and the decision brief on blocks 2 and 3 | T2's report, T3's count, T4's traps |

## Tasks

```yaml
name: trap-roadmaps
tasks:
  - id: T1
    title: Load a trap roadmap, and answer its questions with the trap's answer key
    start_after: []
    forecast: 120
    where: [benchmark/roadmap.py, benchmark/human.py, benchmark/run.py, benchmark/step.py, benchmark/README.md, tests/test_benchmark_run.py, tests/test_benchmark_arms.py]
  - id: T2
    title: Record the complexity and the fired features of a trap, and report the traps per arm
    start_after: [T1]
    forecast: 150
    where: [benchmark/records.py, benchmark/trajectory.py, benchmark/report.py, benchmark/measures.py, benchmark/__main__.py, benchmark/README.md, tests/test_benchmark_report.py]
  - id: T3
    title: Count repeated repairs at once, and run the count after each step of a trap that asks for it
    start_after: [T1]
    forecast: 60
    where: [src/yesmerge/cli/direction.py, benchmark/run.py, benchmark/yesmerge_step.py, tests/test_direction.py, tests/test_benchmark_yesmerge_step.py]
  - id: T4
    title: Build the six trap roadmaps, check each against its reference tree and trap tree, and freeze them in the protocol
    start_after: [T1, T3]
    where: [docs/benchmark/protocol.md]
  - id: T5
    title: Run the pilot of the trap roadmaps, and stop with its report
    start_after: [T2, T3, T4]
```

## Task 1

1. Read sections 3.1, 3.3 and 3.4 of the design spec, and sections 3.3, 3.6 and 3.8 of
   `docs/specs/2026-12-25-benchmark-against-bare-claude-code-design.md`.
2. Add the model of the table `[trap]` to `benchmark/roadmap.py`, with `name`, `trap_tests`,
   `measured_files`, `step_hours` and `count_repeated`, and the optional `answer` of `Task`.
   Extend the module docstring.
3. Make the loader raise `RoadmapError` for each fault of the bullet **Failure path** of section
   3.1, *A trap roadmap*.
4. In `benchmark/human.py`, give the answer key to each question of a task with `answer`, as
   section 3.3, *The answer key*, says. Keep the answers to a `STOP:` line and to an approval item.
5. In `benchmark/run.py`, write a trajectory of a trap roadmap to
   `~/benchmark-traps/<the trap>/<the arm>-<the block>`. Add the limits of section 3.4, *The results
   folder and the limits*, as named constants beside `PILOT_LIMIT_DOLLARS`, and sum them over
   `~/benchmark-traps/` alone.
6. Take the step cap of a trap roadmap from `step_hours`, with 4 hours when the key is missing.
7. Write a toy trap roadmap in the tests, from `benchmark/toy_roadmap/`, with one `answer` and one
   trap test.
8. Write unit tests for the loader's faults, for each kind of answer, for the results folder and
   for both limits. Write one system test that runs `benchmark run` over the toy trap roadmap with
   the fakes of `tests/test_benchmark_run.py`.
9. Describe the trap roadmap in `benchmark/README.md`.
10. At stage D, run `uv run python -m benchmark run --arm bare --block 0 --roadmap <the toy trap
    roadmap>` once. Post on the PR the answer that the scripted human typed, and the path of the
    trajectory's folder.
