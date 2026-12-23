import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from conftest import FakeGithub, RegisteredCheckout, git
from packaging.specifiers import SpecifierSet

from yesmerge.cli import main
from yesmerge.cli.sample import (
    GO_SAMPLE_ISSUES,
    GO_SAMPLE_LOGO,
    SAMPLE_BUILDING_BLOCKS,
    SAMPLE_COMMIT_MESSAGE,
    SAMPLE_ISSUES,
)
from yesmerge.domain.backlog import item_body
from yesmerge.models import YesMergeError
from yesmerge.origins import git as git_origin
from yesmerge.project import strict_project_config
from yesmerge.project.templates import SAMPLE_FOLDERS, TEMPLATE_TARGETS

#: The files of the sample project in the package, by their paths in the sample.
SAMPLE_FILES = {
    ".gitignore",
    "README.md",
    "pyproject.toml",
    "yesmerge.toml",
    "src/tasklist/__init__.py",
    "src/tasklist/cli.py",
    "src/tasklist/store.py",
    "tests/test_tasklist.py",
}
#: The files of the Go sample project in the package, by their paths in the sample.
GO_SAMPLE_FILES = {
    ".gitattributes",
    ".gitignore",
    "README.md",
    "go.mod",
    "main.go",
    "store.go",
    "store_test.go",
    "yesmerge.toml",
}
#: The manual, whose Go recipe gives the same `[checks]` commands as the Go sample.
MANUAL = Path(__file__).parents[1] / "docs" / "manual.md"
#: The gocover-cobertura that the Linux test day of #2893 built under go1.27.5. The golang.org/x/tools v0.8.0
#: of v1.3.0 fails there with "invalid array length -delta * delta" (#3053).
GOCOVER_COBERTURA_PROVEN_UNDER_GO_1_27 = (1, 6, 0)

#: The complexipy of the Python sample. PyPI holds no wheel of it for Python 3.15 on macOS and on Linux for arm64.
COMPLEXIPY_WITHOUT_WHEELS_FOR_3_15 = "complexipy==7.0.1"


@pytest.fixture
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """The git identity of the sample's first commit, which a stranger's git configuration gives."""
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "A stranger")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "stranger@example.com")


@pytest.mark.usefixtures("git_identity")
def test_create_writes_the_sample_as_a_new_repository_whose_tests_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "tasklist"
    assert main(["sample", "create", str(folder)]) == 0
    resolved = folder.resolve()
    assert capsys.readouterr().out.splitlines() == [
        f"wrote the sample project into {resolved}, with one commit on main",
        "next, put it on GitHub as a private repository, register it, and file its backlog issues:",
        f"  cd {shlex.quote(str(resolved))}",
        "  gh repo create tasklist --private --source . --push",
        "  yesmerge project add .",
        "  yesmerge sample issues",
    ]
    assert git(folder, "log", "--format=%s", "main") == SAMPLE_COMMIT_MESSAGE
    assert git(folder, "status", "--porcelain") == ""
    assert set(git(folder, "ls-files").splitlines()) == SAMPLE_FILES | {
        target.as_posix() for target in TEMPLATE_TARGETS.values()
    }
    strict_project_config(folder)
    building_blocks = (folder / "AGENTS.md").read_text(encoding="utf-8").splitlines()[-1]
    assert building_blocks == f"The list of this project's building blocks is {SAMPLE_BUILDING_BLOCKS}."
    tests = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=folder,
        capture_output=True,
        text=True,
        check=False,
    )
    assert tests.returncode == 0, tests.stdout


def test_the_sample_takes_no_python_for_which_its_pinned_complexipy_lacks_wheels() -> None:
    # On a machine without a C compiler, `uv sync` under Python 3.15 failed at the build of complexipy (#102).
    project = tomllib.loads((SAMPLE_FOLDERS["python"] / "pyproject.toml").read_text(encoding="utf-8"))
    assert COMPLEXIPY_WITHOUT_WHEELS_FOR_3_15 in project["dependency-groups"]["dev"]
    pythons = SpecifierSet(project["project"]["requires-python"])
    assert [python for python in ("3.12", "3.13", "3.14.11", "3.15.0") if python in pythons] == [
        "3.12",
        "3.13",
        "3.14.11",
    ]


@pytest.mark.usefixtures("git_identity")
def test_create_writes_the_go_sample_whose_go_tests_pass(tmp_path: Path) -> None:
    folder = tmp_path / "tasklist"
    assert main(["sample", "create", str(folder), "--language", "go"]) == 0
    assert set(git(folder, "ls-files").splitlines()) == GO_SAMPLE_FILES | {
        target.as_posix() for target in TEMPLATE_TARGETS.values()
    }
    strict_project_config(folder)
    if shutil.which("go") is None:
        pytest.skip("Go is not on the PATH")
    tests = subprocess.run(["go", "test", "./..."], cwd=folder, capture_output=True, text=True, check=False)
    assert tests.returncode == 0, tests.stdout + tests.stderr


@pytest.mark.usefixtures("git_identity")
def test_a_checkout_of_the_go_sample_with_autocrlf_keeps_lf_in_the_go_files(tmp_path: Path) -> None:
    # Git for Windows sets core.autocrlf true by default, and gofmt lists every Go file with CRLF line ends.
    assert main(["sample", "create", str(tmp_path / "tasklist"), "--language", "go"]) == 0
    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", "--quiet", "-c", "core.autocrlf=true", str(tmp_path / "tasklist"), str(checkout))
    go_files = sorted(checkout.glob("*.go"))
    assert [path.name for path in go_files if b"\r" in path.read_bytes()] == []
    assert b"\r\n" in (checkout / "README.md").read_bytes()
    if shutil.which("gofmt") is None:
        pytest.skip("gofmt is not on the PATH")
    gofmt = subprocess.run(["gofmt", "-l", "."], cwd=checkout, capture_output=True, text=True, check=True)
    assert gofmt.stdout == ""


def go_sample_checks() -> dict[str, str]:
    """The `[checks]` table of the Go sample's `yesmerge.toml`."""
    return tomllib.loads((SAMPLE_FOLDERS["go"] / "yesmerge.toml").read_text(encoding="utf-8"))["checks"]


def test_the_go_sample_pins_a_gocover_cobertura_that_builds_under_go_1_27() -> None:
    pins = re.findall(r"gocover-cobertura@v(\d+)\.(\d+)\.(\d+)", go_sample_checks()["tests"])
    assert len(pins) == 1
    assert tuple(int(part) for part in pins[0]) >= GOCOVER_COBERTURA_PROVEN_UNDER_GO_1_27


def test_the_tests_command_of_the_go_sample_writes_the_report_that_its_coverage_command_reads() -> None:
    # The coverage probe of the setup reruns only the tests command, so a report that the coverage command builds is stale.
    checks = go_sample_checks()
    assert checks["tests"].endswith("> coverage.xml")
    assert checks["coverage"] == "uvx diff-cover coverage.xml --compare-branch=origin/main"


def test_the_go_recipe_of_the_manual_gives_the_checks_of_the_go_sample() -> None:
    blocks = re.findall(r"```toml\n(.*?)```", MANUAL.read_text(encoding="utf-8"), re.DOTALL)
    [go_recipe] = [block for block in blocks if "go test" in block]
    assert tomllib.loads(go_recipe)["checks"] == go_sample_checks()


@pytest.mark.usefixtures("git_identity")
def test_create_quotes_a_folder_with_a_space_in_the_printed_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "my tasks"
    assert main(["sample", "create", str(folder)]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[2:4] == [f"  cd '{folder.resolve()}'", "  gh repo create 'my tasks' --private --source . --push"]


def test_create_refuses_a_folder_that_exists(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = tmp_path / "tasklist"
    folder.mkdir()
    assert main(["sample", "create", str(folder)]) == 1
    assert capsys.readouterr().err == f"yesmerge: {folder.resolve()} exists; name a new folder for the sample project\n"
    assert list(folder.iterdir()) == []


@pytest.mark.usefixtures("git_identity")
def test_create_removes_the_folder_when_a_step_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse_the_commit(folder: Path, message: str, timeout: float) -> None:
        raise YesMergeError("Author identity unknown")

    monkeypatch.setattr(git_origin, "commit_every_file", refuse_the_commit)
    folder = tmp_path / "tasklist"
    assert main(["sample", "create", str(folder)]) == 1
    assert capsys.readouterr().err == "yesmerge: Author identity unknown\n"
    assert not folder.exists()


def test_issues_files_each_issue_that_is_not_open_once(
    registered_checkout: RegisteredCheckout, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.copy(SAMPLE_FOLDERS["python"] / "yesmerge.toml", registered_checkout.folder)
    assert main(["sample", "issues"]) == 0
    fake_github.labels[1] = []  # an open issue without the label backlog still counts
    assert main(["sample", "issues"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        *(f"filed acme/widget#{number}: {item.title}" for number, item in enumerate(SAMPLE_ISSUES, start=1)),
        *(f"kept, it is open: {item.title}" for item in SAMPLE_ISSUES),
    ]
    assert fake_github.issues == {
        number: (item.title, item_body(item)) for number, item in enumerate(SAMPLE_ISSUES, start=1)
    }
    assert fake_github.labels == {1: [], 2: ["backlog"]}


@pytest.mark.parametrize("fix_is_open", [False, True], ids=["fix-filed-now", "fix-already-open"])
@pytest.mark.usefixtures("registered_checkout")
def test_issues_files_the_four_go_issues_in_order_with_the_after_line_of_g3(
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    fix_is_open: bool,  # noqa: FBT001
) -> None:
    shutil.copy(SAMPLE_FOLDERS["go"] / "yesmerge.toml", Path.cwd())
    fix, _, count, logo = GO_SAMPLE_ISSUES
    if fix_is_open:
        fake_github.issues[1] = (fix.title, item_body(fix))
        fake_github.labels[1] = ["backlog"]
    assert main(["sample", "issues"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"kept, it is open: {item.title}"
        if fix_is_open and number == 1
        else f"filed acme/widget#{number}: {item.title}"
        for number, item in enumerate(GO_SAMPLE_ISSUES, start=1)
    ]
    assert fake_github.issues == {
        1: (fix.title, item_body(fix)),
        2: (GO_SAMPLE_ISSUES[1].title, item_body(GO_SAMPLE_ISSUES[1])),
        3: (count.title, item_body(count.model_copy(update={"after": (1,)}))),
        4: (logo.title, item_body(logo)),
    }
    assert "\n**After:** #1\n" in fake_github.issues[3][1]
    assert fake_github.issues[4][1].count(f"```text\n{GO_SAMPLE_LOGO}\n```") == 1


@pytest.mark.parametrize(
    "config",
    [
        None,
        "[project]\n",
        "# yesmerge.toml of the sample project: the contract between YesMerge and this project. Adapted.\n",
    ],
    ids=["no-config", "another-config", "longer-first-line"],
)
@pytest.mark.usefixtures("registered_checkout")
def test_issues_refuses_a_project_that_is_not_the_sample(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], config: str | None
) -> None:
    if config is not None:
        (Path.cwd() / "yesmerge.toml").write_text(config)
    assert main(["sample", "issues"]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: acme/widget is not a sample project of YesMerge: the first line of its yesmerge.toml is none of "
        "['# yesmerge.toml of the Go sample project: the contract between YesMerge and this project.', "
        "'# yesmerge.toml of the sample project: the contract between YesMerge and this project.']\n"
    )
    assert fake_github.issues == {}
