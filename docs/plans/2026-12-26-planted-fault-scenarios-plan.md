# Scenarios of planted faults for the features outside the benchmark: plan

## Design spec

`docs/specs/2026-12-26-planted-fault-scenarios-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | section 3.1, *A run*, and section 3.2, *The scenario file*, with the fact kinds `sub-issues` and `pull requests` without `only_under`; the scenario `split` of section 3.4, *The six scenarios*; section 3.5, *The time limit* | `scripts/fault_scenario.py` with its reader, its samples, its filing, its poll and its report; `--faults` of `scripts/linux_scenario.py` | the Python sample, the steps of scenario A, `scripts/scenario_driver.py`, `scripts/setup_scenario.py` |
| T2 | section 3.3, *The scripted human*, with `_answer_of` moved from `benchmark/human.py` into `scripts/scenario_driver.py`; the fact kind `challenge`; the scenarios `forecast` and `complexity` | the answers to the asks; the fact kind `challenge` | T1's driver |
| T3 | `only_under` of the fact kind `pull requests`; the scenario `stage-b` | the scenario `stage-b` | T1's driver, T2's answers |
| T4 | the fact kinds `ask` and `either`; the scenario `contradiction` | the fact kinds `ask` and `either` | T1's driver, T2's answers and fact kind `challenge` |
| T5 | the seed PRs of section 3.1, *A run*; the scenario `repeated-problems` | the seed PRs | T1's driver, T2's answers and fact kind `challenge` |

## Tasks

```yaml
name: planted-fault-scenarios
tasks:
  - id: T1
    title: Run planted-fault scenarios in the Linux container, starting with the split of a goal
    start_after: []
    forecast: 330
    where: [scripts/fault_scenario.py, scripts/scenario_driver.py, scripts/linux_scenario.py, tests/fault_scenarios/split.toml, tests/test_fault_scenario.py, tests/test_linux_scenario.py, docs/architecture.md]
  - id: T2
    title: Plant a forecast overrun and a task over a complexity budget of 0
    start_after: [T1]
    forecast: 70
    where: [scripts/fault_scenario.py, scripts/scenario_driver.py, benchmark/human.py, tests/fault_scenarios/forecast.toml, tests/fault_scenarios/complexity.toml, tests/test_fault_scenario.py, tests/test_scenario_driver.py, tests/test_benchmark_arms.py]
  - id: T3
    title: Plant an issue that needs a design spec
    start_after: [T2]
    forecast: 30
    where: [scripts/fault_scenario.py, tests/fault_scenarios/stage-b.toml, tests/test_fault_scenario.py]
  - id: T4
    title: Plant two issues that demand opposite orders of one list
    start_after: [T2]
    forecast: 40
    where: [scripts/fault_scenario.py, tests/fault_scenarios/contradiction.toml, tests/test_fault_scenario.py]
  - id: T5
    title: Plant a file with three narrow repairs of one bad format
    start_after: [T2]
    forecast: 50
    where: [scripts/fault_scenario.py, tests/fault_scenarios/repeated-problems.toml, tests/test_fault_scenario.py]
```

## Task 1

1. Read sections 3.1 to 3.5 of the design spec, the module docstrings of
   `scripts/scenario_driver.py` and `scripts/setup_scenario.py`, and `scenario_steps` of
   `scripts/linux_scenario.py`.
2. Write `scripts/fault_scenario.py` with a module docstring that gives its command, the form of a
   scenario file and each fact kind of this task.
3. Import `Session`, `read_json`, `trust_the_checkout` and `turn_on_the_switches` from
   `scripts/scenario_driver.py`. Import `change_clone` and `task_titles` from
   `scripts/setup_scenario.py`.
4. Build the reader of a scenario file. Refuse an edit whose old text the sample lacks, with one
   `fail` line before any write.
5. Build steps 2, 4 and 5 of section 3.1, *A run*: one sample, repository and project per
   scenario, with a commit only when the scenario has edits.
6. Build the poll of section 3.1, *A run*, step 6, without the answers. Check each scenario's
   facts, and turn its backlog switch off once each of its issues has a work item. Check each fact
   with `absent` once, at the next successful read after the other facts pass.
7. Build the fact kinds `sub-issues` and `pull requests` with `state` and `absent`.
8. Build the report of S5, which counts each work item on a branch outside the scenarios' issues as
   one failed fact. Give the driver `--limit`, with 780 minutes by default.
9. Write `tests/fault_scenarios/split.toml` with the issue and the facts of section 3.4, *The six
    scenarios*.
10. Add `--faults [<scenario> ...]` to `scripts/linux_scenario.py`, as section 3.1, *A run*, says.
    Delete each repository `<sample>-<scenario>` in the closing steps.
11. Write unit tests in `tests/test_fault_scenario.py` for the reader, the refusal, the fact kinds
    and the report, with fake `gh` and `yesmerge` programs. Add a test of the steps of `--faults`
    to `tests/test_linux_scenario.py`.
12. Add `scripts/fault_scenario.py` and `tests/fault_scenarios/` to `docs/architecture.md`, beside
    `scripts/setup_scenario.py`.
13. At stage D, run `uv run python scripts/linux_scenario.py --faults split` once, and post its
    lines on the PR. Print the free memory of the container before the first launch. Then set the
    default of `--limit` to ⌈7 / workers⌉ waves of 188 minutes, as section 3.5, *The time limit*,
    says, and change the 13 hours of the head when the default changes.
