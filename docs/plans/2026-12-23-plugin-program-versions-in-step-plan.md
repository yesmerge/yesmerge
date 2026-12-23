# Keep the versions of the plugin and the program in step on each user's machine: plan

## Design spec

`docs/specs/2026-12-23-plugin-program-versions-in-step-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S3; section 3.1, *The version that the plugin needs* | `plugin/program-version`; the step of `docs/releasing.md` that writes the file; the check of the job `build` of `release.yml` | `docs/releasing.md` of #310 |
| T2 | S4 to S12 and S14; section 3.2, *The comparison at a session start*, section 3.3, *What the human and the agent see*, section 3.4, *`yesmerge program follow`*, and the row of the first release in section 3.6 | the comparison of the session-start hook; the command `yesmerge program follow`; `src/yesmerge/origins/uv_tool.py`; `install_marked` in `src/yesmerge/entry.py`; the plugin step in `src/yesmerge/cli/plugin_check.py` | `plugin/program-version` of T1 |
| T3 | S13; section 3.5, *Turning auto-update on*, and the manual's pages on updates | the entry `extraKnownMarketplaces.yesmerge` that `project add` writes; *Install a release* of the manual, rewritten | the comparison and `follow` of T2 |
| T4 | S15; section 3.7, *The test on three platforms* | the phase `follow` of `scripts/platform_check.py`, run by the job `platform-check` | the comparison and `follow` of T2 |

## Tasks

```yaml
name: plugin-program-versions-in-step
tasks:
  - id: T1
    title: Name in the plugin the version of the program that it needs, and write it in each release
    start_after: []
    forecast: 0
    where: [plugin/program-version, docs/releasing.md, .github/workflows/release.yml]
  - id: T2
    title: Bring the older of the plugin and the program up to the newer one at each session start
    start_after: [T1]
    forecast: 170
    where: [src/yesmerge/hooks/session_start.py, src/yesmerge/cli/program_follow.py, src/yesmerge/cli/parser.py, src/yesmerge/cli/plugin_check.py, src/yesmerge/origins/uv_tool.py, src/yesmerge/entry.py, scripts/release.py, plugin/hooks/yesmerge-hook, tests/test_session_start_hook.py, tests/test_program_follow.py, tests/test_uv_tool.py, tests/test_release.py, tests/test_plugin.py, docs/manual.md, docs/architecture.md, CHANGELOG.md]
  - id: T3
    title: Turn on auto-update of the marketplace yesmerge in project add
    start_after: [T2]
    forecast: 40
    where: [src/yesmerge/origins/claude.py, src/yesmerge/cli/plugin_check.py, tests/test_claude.py, tests/test_project.py, docs/setup.md, docs/manual.md, plugin/README.md, CHANGELOG.md]
  - id: T4
    title: Test on Linux, macOS and Windows that the program follows the plugin
    start_after: [T2]
    forecast: 70
    where: [scripts/platform_check.py, tests/test_platform_check.py, .github/workflows/tests.yml]
```

T1 also waits for #310, which writes `docs/releasing.md`. Right after `yesmerge deliver` of the spec
PR files the tasks, the delivering session runs `yesmerge backlog after <the issue of T1> --add 310`.

## Task 1

1. Add `plugin/program-version` with the version of the newest GitHub release, as
   `gh release list --exclude-drafts --limit 1` prints it, without the `v`, and one line end.
2. In step 4 of `docs/releasing.md`, tell the worker to write the version of the release PR into
   `plugin/program-version`, beside the section of `CHANGELOG.md`. Add the same sentence to the rule
   of a taken version and to the section *An urgent release*.
3. In the step "Install the wheel and check its version against the tag" of the job `build` of
   `.github/workflows/release.yml`, add `test "$(cat plugin/program-version)" = "$version"`. Write
   the file with `yesmerge claude-file write` when Claude Code refuses the write.
