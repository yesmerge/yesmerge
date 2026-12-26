# Trap roadmaps that every arm of the benchmark runs: plan

## Design spec

`docs/specs/2026-12-26-trap-roadmaps-design.md`

## Task table

Every task waits for PR #475, as section 3.10, *The order of the work*, says.

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | section 3.1, *A trap roadmap*, without the seed branch; section 3.3, *The answer key*, with S12; section 3.4, *The results folder and the limit*; S4, the step cap | the table `[trap]`, `answer` of a task and `trap` of a hidden test; the answer key of the scripted human; `~/benchmark-traps/` and its limit; the toy trap roadmap `benchmark/toy_trap_roadmap/` | `benchmark/roadmap.py`, `benchmark/human.py`, `benchmark/run.py` |
| T2 | section 3.5, *The trajectory record of a trap*; section 3.7, *The report of the traps* | the hash and the fired features of the `trajectory` record; the columns of S8 in `benchmark report --pilot` | T1's `[trap]`, trap tests and results folder |
| T3 | section 3.6, *The count at once* | `yesmerge challenge repeated-problems`; the driver's call at the end of each `yesmerge` step of a trap roadmap; `TRAP_YESMERGE_VERSION` | T1's `[trap]` |
| T4 | section 3.1, the seed branches; section 3.2, *The six traps*; section 3.8, *The checks of a trap*; S10, the section of the protocol | the six trap roadmaps in `traps/` of the roadmap repository, with their hash in the protocol | T1's format |
| T5 | section 3.9, *The pilot* | the report of block 1, and the decision brief on blocks 2 and 3 | T2's report, T3's count and release, T4's traps |

## Tasks

```yaml
name: trap-roadmaps
tasks:
  - id: T1
    title: Load a trap roadmap, and answer its questions with the trap's answer key
    start_after: []
    forecast: 110
    where: [benchmark/roadmap.py, benchmark/human.py, benchmark/records.py, benchmark/run.py, benchmark/step.py, benchmark/toy_trap_roadmap/roadmap.toml, benchmark/README.md, tests/test_benchmark_run.py, tests/test_benchmark_arms.py]
  - id: T2
    title: Record the hash and the fired features of a trap, and report the traps per arm
    start_after: [T1]
    forecast: 110
    where: [benchmark/records.py, benchmark/run.py, benchmark/trajectory.py, benchmark/yesmerge_step.py, benchmark/report.py, benchmark/measures.py, benchmark/README.md, tests/test_benchmark_report.py, tests/test_benchmark_run.py]
  - id: T3
    title: Count repeated repairs at once, and run the count at the end of each step of a trap
    start_after: [T1]
    forecast: 80
    where: [src/yesmerge/cli/direction.py, src/yesmerge/cli/health_monitor.py, src/yesmerge/cli/__init__.py, src/yesmerge/cli/parser.py, benchmark/arms.py, benchmark/run.py, benchmark/yesmerge_step.py, tests/test_direction.py, tests/test_benchmark_yesmerge_step.py]
  - id: T4
    title: Build the six trap roadmaps, check each against its reference tree and trap trees, and freeze them in the protocol
    start_after: [T1]
    forecast: 0
    where: [docs/benchmark/protocol.md]
  - id: T5
    title: Run the pilot of the trap roadmaps, and stop with its report
    start_after: [T2, T3, T4]
    forecast: 0
```

## Task 1

1. Read sections 3.1, 3.3 and 3.4 of the design spec, and sections 3.3, 3.6 and 3.8 of
   `docs/specs/2026-12-25-benchmark-against-bare-claude-code-design.md`.
2. Add the table `[trap]` with `step_hours` to `benchmark/roadmap.py`, the optional `answer` of
   `Task` and the optional `trap` of `HiddenTest`. Take the trap's name from the folder's name.
   Extend the module docstring.
3. Make the loader raise `RoadmapError` for each fault of the bullet **Failure path** of section
   3.1, *A trap roadmap*.
4. In `benchmark/human.py`, add the answer key to each answer that S2 names, in the order of the
   bullet **The words** of section 3.3, *The answer key*. Keep the answers to a `STOP:` line and to
   every other approval item. Add to `Stop` of `benchmark/records.py` an optional field for the typed words,
   with a default that loads earlier records, and fill it as S12 says.
5. In `benchmark/run.py`, write a trajectory of a trap roadmap to
   `~/benchmark-traps/<the trap>/<the arm>-<the block>`. Add the limit of section 3.4, *The results
   folder and the limit*, as a named constant beside `PILOT_LIMIT_DOLLARS`, and sum it over the
   pilot blocks of S3 under `~/benchmark-traps/` alone.
6. Take the step cap of a trap roadmap from `step_hours`, with 4 hours when the key is missing.
7. Write the toy trap roadmap `benchmark/toy_trap_roadmap/`, from `benchmark/toy_roadmap/`, with one
   `answer` and one trap test.
8. Write unit tests for the loader's faults, for each answer of S2, for the results folder and for
   the limit. Write one system test that runs `benchmark run` over the toy trap roadmap with the
   fakes of `tests/test_benchmark_run.py`. Make a fake session end early, and check the exact words
   that the scripted human typed.
9. Describe the trap roadmap and the toy trap roadmap in `benchmark/README.md`.
10. At stage D, run `uv run python -m benchmark run --arm bare --block 0 --roadmap
    benchmark/toy_trap_roadmap` once. Post on the PR the stops of the step records, each answer
    that the scripted human typed, and the path of the trajectory's folder.
