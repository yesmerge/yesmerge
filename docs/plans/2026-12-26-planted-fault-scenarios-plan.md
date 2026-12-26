# Scenarios of planted faults for the features outside the benchmark: plan

## Design spec

`docs/specs/2026-12-26-planted-fault-scenarios-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | sections 3.1, *A run*, and 3.2, *The scenario file*, with the fact kinds `file`, `sub-issues` and `pull requests` without `only_under`; the scenario `split` of section 3.4 | `scripts/fault_scenario.py` with its reader, its plants, its filing, its poll and its report; `--faults` of `scripts/linux_scenario.py` | the Python sample, the steps of scenario A, `scripts/scenario_driver.py`, `scripts/setup_scenario.py` |
| T2 | the typed yes of section 3.3, the fact kind `challenge`, the scenarios `forecast` and `complexity` | the yes on a PR that waits for one; the fact kind `challenge` | T1's driver |
| T3 | `only_under` of the fact kind `pull requests`, the scenario `stage-b` | the scenario `stage-b` | T1's driver, T2's yes |
| T4 | the answers of section 3.3, the fact kinds `ask`, `command` and `either`, the scenario `contradiction` | the answers to asks of `yesmerge inbox --json`; the three fact kinds | T1's driver, T2's fact kind `challenge` |
| T5 | the seed PRs and `after_merge` of section 3.1, the scenario `repeated-problems` | the seed PRs | T1's driver, T2's fact kind `challenge`, T4's answers and fact kind `ask` |

## Tasks

```yaml
name: planted-fault-scenarios
tasks:
  - id: T1
    title: Run planted-fault scenarios in the Linux container, starting with the split of a goal
    start_after: []
    forecast: 330
    where: [scripts/fault_scenario.py, scripts/linux_scenario.py, tests/fault_scenarios/split.toml, tests/test_fault_scenario.py, tests/test_linux_scenario.py, docs/architecture.md]
  - id: T2
    title: Plant a forecast overrun and a task over the complexity budget
    start_after: [T1]
    forecast: 70
    where: [scripts/fault_scenario.py, tests/fault_scenarios/forecast.toml, tests/fault_scenarios/complexity.toml, tests/test_fault_scenario.py]
  - id: T3
    title: Plant an issue that needs a design spec
    start_after: [T2]
    forecast: 50
    where: [scripts/fault_scenario.py, tests/fault_scenarios/stage-b.toml, tests/test_fault_scenario.py]
  - id: T4
    title: Plant two issues that demand opposite orders of one list
    start_after: [T2]
    forecast: 100
    where: [scripts/fault_scenario.py, tests/fault_scenarios/contradiction.toml, tests/test_fault_scenario.py]
  - id: T5
    title: Plant a file with three narrow repairs of one bad format
    start_after: [T4]
    forecast: 70
    where: [scripts/fault_scenario.py, tests/fault_scenarios/repeated-problems.toml, tests/test_fault_scenario.py]
```

## Task 1

1. Read sections 3.1, 3.2 and 3.4 of the design spec, the module docstrings of
   `scripts/scenario_driver.py` and `scripts/setup_scenario.py`, and `scenario_steps` of
   `scripts/linux_scenario.py`.
2. Write `scripts/fault_scenario.py` with a module docstring that gives its command, the form of a
   scenario file and each fact kind of this task. Import the session code and `read_json` from
   `scripts/scenario_driver.py`, and the fact kind `file` from `scripts/setup_scenario.py`, as
   `scripts/setup_scenario.py` imports the session code.
3. Build the reader of a scenario file. Refuse two scenarios that write one path, and an edit whose
   old text the file lacks, with one `fail` line before any write.
4. Build the plants: write the files, apply the edits, commit them as one commit, and push the
   default branch.
5. Build the filing with `yesmerge backlog file --json`, with `{issue:<id>}` in the texts and
   `after` as `--after`.
6. Build the poll of section 3.1 step 5 without the yes and the answers: check the facts, then drop
   each open issue that the driver did not file.
7. Build the fact kinds `sub-issues` and `pull requests` with `state` and `absent`. Read the
   sub-issues with `gh api repos/<owner>/<repo>/issues/<n>/sub_issues`.
8. Build the report of S5, and `--limit` with 360 minutes by default.
9. Write `tests/fault_scenarios/split.toml`: one issue that asks for `tasklist rename <id> <title>`
   and for `tasklist list --tag <tag>`, with the facts of section 3.4.
10. Add `--faults [<scenario> ...]` to `scripts/linux_scenario.py`: the steps of scenario A up to
    `jobs` with `--language python`, the sample name `tasklist-faults-linux-<date>-<letters>`, the
    prefix in `REPOSITORY_PREFIXES`, and the driver step of section 3.1. Refuse `--faults` together
    with `--since`.
11. Write unit tests in `tests/test_fault_scenario.py` for the reader, the refusals, the fact kinds
    and the report, with fake `gh` and `yesmerge` programs. Add a test of the steps of `--faults`
    to `tests/test_linux_scenario.py`.
12. Add `scripts/fault_scenario.py` and `tests/fault_scenarios/` to `docs/architecture.md`, beside
    `scripts/setup_scenario.py`.
13. At stage D, run `uv run python scripts/linux_scenario.py --faults split` once, and post its
    lines on the PR.
