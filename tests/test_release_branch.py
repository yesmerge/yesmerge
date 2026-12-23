"""The job `release-branch` of `.github/workflows/release.yml`, run against a local remote repository."""

import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import git
from platform_marks import only_on_posix

REPOSITORY = Path(__file__).parents[1]
BRANCH = "release"
#: The tags of the history: three releases in a line on `main`, and one release whose commit
#: descends from v0.1.0 but not from v0.1.2.
LINE_OF_RELEASES = ("v0.1.0", "v0.1.1", "v0.1.2")
DIVERGED_RELEASE = "v0.1.3"


class ReleaseBranchJob:
    """A remote repository with the releases, and a checkout that runs the job's step against it."""

    def __init__(self, folder: Path) -> None:
        self.remote = folder / "remote.git"
        self.checkout = folder / "checkout"
        git(folder, "init", "--quiet", "--bare", str(self.remote))
        git(folder, "init", "--quiet", str(self.checkout))
        git(self.checkout, "remote", "add", "origin", str(self.remote))
        for tag in LINE_OF_RELEASES:
            self._tag_a_new_commit(tag)
        git(self.checkout, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        git(self.checkout, "checkout", "--quiet", "--detach", LINE_OF_RELEASES[0])
        self._tag_a_new_commit(DIVERGED_RELEASE)
        git(self.checkout, "push", "--quiet", "origin", "--tags")
        workflow = yaml.safe_load((REPOSITORY / ".github/workflows/release.yml").read_text(encoding="utf-8"))
        self.step = folder / "step.sh"
        self.step.write_text(workflow["jobs"]["release-branch"]["steps"][-1]["run"], encoding="utf-8")

    def commit_of(self, tag: str) -> str:
        return git(self.checkout, "rev-parse", f"{tag}^{{commit}}")

    def command(self, tag: str) -> str:
        """The shell command that runs the step for `tag`."""
        variables = {"BRANCH": BRANCH, "GITHUB_REF_NAME": tag}
        assignments = " ".join(f"{name}={shlex.quote(value)}" for name, value in variables.items())
        return f"cd {shlex.quote(str(self.checkout))} && {assignments} bash -e {shlex.quote(str(self.step))}"

    def run(self, tag: str, before_the_first_push: str = "") -> subprocess.CompletedProcess[str]:
        """Run the step for `tag`, and run a command between the step's first fetch and its first push."""
        if before_the_first_push:
            hook = self.checkout / ".git" / "hooks" / "pre-push"
            lines = [
                "#!/bin/bash",
                "set -e",
                'rm "$0"',
                "unset $(git rev-parse --local-env-vars)",
                before_the_first_push,
            ]
            hook.write_text("\n".join(lines) + "\n", encoding="utf-8")
            hook.chmod(0o755)
        command = ["bash", "-c", self.command(tag)]
        return subprocess.run(command, capture_output=True, text=True, check=False, timeout=60)

    def put_branch_at(self, tag: str) -> None:
        git(self.checkout, "push", "--quiet", "origin", f"{self.commit_of(tag)}:refs/heads/{BRANCH}")

    def push_of(self, tag: str) -> str:
        """The shell command with which another run pushes the commit of `tag` to the branch."""
        return f"git push --quiet origin {self.commit_of(tag)}:refs/heads/{BRANCH}"

    def tip(self) -> str:
        return git(self.remote, "rev-parse", "--verify", "--quiet", f"refs/heads/{BRANCH}")

    def _tag_a_new_commit(self, tag: str) -> None:
        git(self.checkout, "commit", "--quiet", "--allow-empty", "--message", f"The commit of {tag}")
        git(self.checkout, "tag", "--annotate", tag, "--message", tag)


@pytest.fixture
def job(tmp_path: Path) -> ReleaseBranchJob:
    return ReleaseBranchJob(tmp_path)


@only_on_posix
@pytest.mark.parametrize(
    ("branch_at", "tag"),
    [(None, "v0.1.1"), ("v0.1.0", "v0.1.2"), ("v0.1.2", "v0.1.2")],
    ids=["no branch yet", "the branch behind the tag", "the branch at the tag"],
)
def test_the_job_moves_the_branch_to_the_commit_of_the_tag(
    job: ReleaseBranchJob, branch_at: str | None, tag: str
) -> None:
    if branch_at:
        job.put_branch_at(branch_at)
    ran = job.run(tag)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert job.tip() == job.commit_of(tag)
    assert "::notice::" not in ran.stdout


@only_on_posix
def test_an_older_release_leaves_the_branch_with_one_notice(job: ReleaseBranchJob) -> None:
    job.put_branch_at("v0.1.2")
    ran = job.run("v0.1.0")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert job.tip() == job.commit_of("v0.1.2")
    assert ran.stdout.count("::notice::") == 1


@only_on_posix
def test_a_diverged_release_fails_the_job_and_names_both_commits(job: ReleaseBranchJob) -> None:
    job.put_branch_at("v0.1.2")
    ran = job.run(DIVERGED_RELEASE)
    assert ran.returncode == 1
    assert job.tip() == job.commit_of("v0.1.2")
    assert job.commit_of("v0.1.2") in ran.stdout
    assert job.commit_of(DIVERGED_RELEASE) in ran.stdout


@only_on_posix
@pytest.mark.parametrize(
    ("other_release", "tag"),
    [("v0.1.2", "v0.1.1"), ("v0.1.1", "v0.1.2")],
    ids=["the other release is newer", "the other release is older"],
)
def test_a_push_of_another_run_between_fetch_and_push_leaves_the_newer_release(
    job: ReleaseBranchJob, other_release: str, tag: str
) -> None:
    job.put_branch_at("v0.1.0")
    ran = job.run(tag, before_the_first_push=job.push_of(other_release))
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "rejected]" in ran.stderr
    assert job.tip() == job.commit_of("v0.1.2")


@only_on_posix
def test_a_refused_push_of_an_unmoved_branch_fails_the_job(job: ReleaseBranchJob) -> None:
    job.put_branch_at("v0.1.0")
    refusal = job.remote / "hooks" / "pre-receive"
    refusal.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refusal.chmod(0o755)
    ran = job.run("v0.1.1")
    assert ran.returncode == 1
    assert ran.stderr.count("[remote rejected]") == 1
    assert job.tip() == job.commit_of("v0.1.0")
