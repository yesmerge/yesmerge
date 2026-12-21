from pathlib import Path

import pytest

from yesmerge.cli.setup_steps import MachineFacts, SetupStep, jobs_left_out, machine_steps, step_lines

#: Two steps of a scope, for the cases of `step_lines`.
SIGN_IN = SetupStep("the sign-in of gh to GitHub", "the human", "run `gh auth login`", done=False)
INSTALL = SetupStep("the standards", "the tool", "run `yesmerge standards install`", done=False)


@pytest.mark.parametrize(
    ("steps", "next_line"),
    [
        ([SIGN_IN, INSTALL], "next step: 1, the human: run `gh auth login`"),
        ([SIGN_IN._replace(done=True), INSTALL], "next step: 2, the tool: run `yesmerge standards install`"),
        ([SIGN_IN, INSTALL._replace(done=True)], "next step: 1, the human: run `gh auth login`"),
        (
            [SIGN_IN._replace(done=True), INSTALL._replace(done=True)],
            "next step: none; every setup step of the machine is done",
        ),
    ],
    ids=["both missing", "first done", "only the first missing", "both done"],
)
def test_the_next_step_is_the_first_step_that_is_not_done(steps: list[SetupStep], next_line: str) -> None:
    lines = step_lines("the machine", steps)
    assert lines[0] == "setup steps of the machine, in order:"
    assert lines[1].startswith(f"1. {'done' if steps[0].done else 'missing'}: the sign-in of gh to GitHub; the human: ")
    assert lines[-1] == next_line


@pytest.mark.parametrize(
    ("missing_programs", "action"),
    [
        (["gh", "uv"], "install gh and uv as the section Install of docs/manual.md says"),
        ([], "install git, gh, claude and uv as the section Install of docs/manual.md says"),
    ],
    ids=["two missing", "none missing"],
)
def test_the_program_step_names_the_missing_programs(missing_programs: list[str], action: str) -> None:
    facts = MachineFacts(
        machine_config_loaded=True,
        missing_programs=missing_programs,
        gh_new_enough=False,
        gh_signed_in=False,
        worker_environment_file=Path("/home/me/worker.env"),
        claude_token_found=False,
        standards_installed=False,
        project_checkout=None,
        clones_only=False,
        jobs_installed=False,
    )
    program_step = machine_steps(facts)[1]
    assert program_step.action == action
    assert program_step.done == (not missing_programs)


@pytest.mark.parametrize(
    ("installed", "clone", "left_out"),
    [(False, True, True), (True, True, False), (False, False, False), (True, False, False)],
    ids=["second machine", "clone with the jobs", "first machine", "first machine with the jobs"],
)
def test_only_a_clone_without_the_jobs_leaves_out_the_jobs_step(installed: bool, clone: bool, left_out: bool) -> None:
    assert jobs_left_out(installed, clone=clone) == left_out
