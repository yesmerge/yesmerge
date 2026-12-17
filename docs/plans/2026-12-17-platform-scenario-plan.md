# The platform scenario: plan

## Design spec

`docs/specs/2026-12-14-linux-and-windows-design.md`

This plan adds four tasks to the plan `docs/plans/2026-12-14-linux-and-windows-plan.md`. Their ids,
T14 to T17, go on from the ids of that plan, so that the design spec names each task once.

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T14: Go sample and its four scenario issues | section 3.11, *The Go sample and its four scenario issues*, the Go sample and the four issues | `yesmerge sample create --language go`; `yesmerge sample issues` that files G1 to G4, with G3's After line | nothing |
| T15: driver | section 3.11, the checks; section 3.12, *The driver* | `scripts/scenario_driver.py` with its six steps, `answer` and the checks | T14 |
| T16: macOS test day in Tart | section 3.10, *The test days*, row T16, **A new user.**, **The identities.** and **The macOS case.** | the results of the macOS case on the issue; one issue per failure | T14; T15; T8, T9 and T10 of the plan `linux-and-windows`; #3001 and #3002 |
| T17: the check script's phases in CI | section 3.9, *The check script*, **The phases in CI.** | the flag `--ci` of the phase `install` of `scripts/platform_check.py`; the job `platform-check` | T8 and T9 of the plan `linux-and-windows` |

## Tasks

```yaml
name: platform-scenario
parent: 2726
tasks:
  - id: T14
    title: Add a Go sample to yesmerge sample create, and its four scenario issues to yesmerge sample issues
    start_after: []
    forecast: 80
    where: [src/yesmerge/cli/sample.py, src/yesmerge/cli/parser.py, src/yesmerge/project/templates/sample_go/, tests/test_sample.py]
  - id: T15
    title: Write the driver that plays the human through the four scenario issues and runs their checks
    start_after: [T14]
    forecast: 380
    where: [scripts/scenario_driver.py, tests/test_scenario_driver.py]
  - id: T16
    title: Run the macOS test day in a Tart virtual machine on the Mac
    start_after: [T14, T15]
    forecast: 0
  - id: T17
    title: Run the check script's phases that need no model in CI on three platforms
    start_after: []
    forecast: 20
    where: [scripts/platform_check.py, .github/workflows/tests.yml, src/yesmerge/origins/github.py]
```

## Task 14

1. Read the trial's report, `docs/history/investigations/2026-12-17-go-trial-linux.md`, and the
   files of its repository `msoikis/yesmerge-go-trial`, and start from them where they fit.
2. Add the folder `src/yesmerge/project/templates/sample_go/` with the files of section 3.11, **The
   Go sample.** Give `store.go` the data file of version 1, and give its tests a data file in a
   temporary folder through `TASKLIST_FILE`.
3. Give `yesmerge sample create` the option `--language`, with the values `python` and `go`, and
   `python` as the default. Copy the folder of the chosen language.
4. Give the Go sample's `yesmerge.toml` a first line that names the Go sample. Let
   `yesmerge sample issues` pick the issues by the first line of the checkout's `yesmerge.toml`:
   `SAMPLE_ISSUES` for the Python sample, and the four issues G1 to G4 of section 3.11 for the Go
   sample. Refuse every other first line, as today.
5. Write the bodies of G1 to G4 so that each asks for the change and the tier of its row of the
   table **The four scenario issues.** G2's body asks that `migrate` keep no copy of the old file,
   and names `go run . migrate` for "After the merge". G4's body holds the PNG image in base64.
6. File G1 to G4 in their order. File G3 with the number of G1's issue in the field `after` of
   its `BacklogItem`, so that `item_body` writes the After line in the same request.
7. Add tests: `sample create --language go` writes a folder whose `go test ./...` passes, when Go is
   on the PATH; `sample issues` files the four issues of a Go checkout in order, with G3's After
   line; a checkout with another first line is refused.
