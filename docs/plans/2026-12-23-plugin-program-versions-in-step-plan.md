# Keep the versions of the plugin and the program in step on each user's machine: plan

## Design spec

`docs/specs/2026-12-23-plugin-program-versions-in-step-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 and S13; the first paragraph of section 3.1, *The version that the plugin needs* | `plugin/program-version`; the function that reads the version of a plugin folder; the doctor's line with both versions | nothing |
| T2 | S2 and S3; the bullets **A release** and **The check** of section 3.1 | the step of `docs/releasing.md` that writes the file; the check of the job `build` of `release.yml` | `plugin/program-version` of T1, and `docs/releasing.md` of #310 |
| T3 | S4 to S12 and S15; section 3.2, *The comparison at a session start*, section 3.3, *What the human and the agent see*, section 3.4, *`yesmerge program follow`* | the comparison of the session-start hook; the command `yesmerge program follow`; `src/yesmerge/origins/uv_tool.py`; the plugin step in `plugin_check.py` | the reader of T1 |
| T4 | S14; section 3.5, *Turning auto-update on*, and the manual's pages on updates | the entry `extraKnownMarketplaces.yesmerge` that `project add` writes; *Install a release* of the manual, rewritten | the comparison and `follow` of T3 |
| T5 | S16; section 3.7, *The test on three platforms* | the phase `follow` of `scripts/platform_check.py`, run by the job `platform-check` | the comparison and `follow` of T3 |

## Tasks

```yaml
name: plugin-program-versions-in-step
tasks:
  - id: T1
    title: Name in the plugin the version of the program that it needs, and show both versions in the doctor
    start_after: []
    forecast: 40
    where: [plugin/program-version, src/yesmerge/cli/plugin_check.py, tests/test_plugin.py, docs/manual.md]
  - id: T2
    title: Write the version into the plugin in each release, and refuse a tag whose plugin names another version
    start_after: [T1]
    forecast: 0
    where: [docs/releasing.md, .github/workflows/release.yml]
  - id: T3
    title: Bring the older of the plugin and the program up to the newer one at each session start
    start_after: [T1]
    forecast: 190
    where: [src/yesmerge/hooks/session_start.py, src/yesmerge/cli/program_follow.py, src/yesmerge/cli/parser.py, src/yesmerge/cli/plugin_check.py, src/yesmerge/origins/uv_tool.py, scripts/release.py, plugin/hooks/yesmerge-hook, tests/test_session_start_hook.py, tests/test_program_follow.py, tests/test_uv_tool.py, tests/test_release.py, docs/manual.md, docs/architecture.md]
  - id: T4
    title: Turn on auto-update of the marketplace yesmerge in project add
    start_after: [T3]
    forecast: 40
    where: [src/yesmerge/origins/claude.py, src/yesmerge/cli/plugin_check.py, tests/test_claude.py, tests/test_project.py, docs/setup.md, docs/manual.md, plugin/README.md, CHANGELOG.md]
  - id: T5
    title: Test on Linux, macOS and Windows that the program follows the plugin
    start_after: [T3]
    forecast: 60
    where: [scripts/platform_check.py, tests/test_platform_check.py, .github/workflows/tests.yml]
```

T2 also waits for #310, which writes `docs/releasing.md`. Right after `yesmerge deliver` of the spec
PR files the tasks, the delivering session runs `yesmerge backlog after <the issue of T2> --add 310`,
which keeps the wait for T1.

## Task 1

1. Add `plugin/program-version` with the version of the newest GitHub release, as
   `gh release list --exclude-drafts --limit 1` prints it, without the `v`, and one line end.
2. In `src/yesmerge/cli/plugin_check.py`, add a function that reads the version that a plugin
   folder needs from its `program-version`. It returns None for a missing file, and raises
   `YesMergeError` for a file whose one line is no version of three numbers.
3. Extend `cache_line` so that it reads the file under `install_path` of the plugin's row, and
   prints the line of *Examples* in the head of the design spec, with the version that
   `yesmerge version` prints. A row without `install_path`, or a folder without the file, keeps
   today's line.
4. Write unit tests of the reader for a missing file, a valid file and a malformed file, as one
   parametrized test, and a test of the doctor's line.
5. Add one sentence to the paragraph of the manual on the plugin cache: the doctor's line names the
   version that the plugin needs and the version of the program.
