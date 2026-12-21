"""The pre-commit check that refuses a private name or the home folder, in `scripts/leak_check.py`."""

import runpy
import sys
from pathlib import Path

import leak_check
import pytest

PRIVATE_NAME = "Hushproject"
#: The stand-ins for the home folder and for its form in the folder names of Claude Code in a case,
#: because each test process has a home folder of its own.
HOME, HOME_FOLDER_NAME = "<the home folder>", "<the home folder name>"


@pytest.fixture
def names(tmp_path: Path) -> Path:
    path = tmp_path / "private-names.txt"
    path.write_text(f"# The names of the private projects.\n\n{PRIVATE_NAME.lower()}\n", encoding="utf-8")
    return path


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The top folder of a repository, made the current folder, as pre-commit runs a hook."""
    folder = tmp_path / "repository"
    (folder / "src").mkdir(parents=True)
    monkeypatch.chdir(folder)
    return folder


def write(repository: Path, path: str, text: str) -> str:
    """Write `text` with the real home folder in place of `HOME` and `HOME_FOLDER_NAME` into `path`,
    and return the path."""
    home = Path.home().as_posix()
    text = text.replace(HOME_FOLDER_NAME, home.replace("/", "-")).replace(HOME, home)
    (repository / path).write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("path", "text", "report"),
    [
        ("src/names.py", f"# Built for {PRIVATE_NAME}.\n", "src/names.py:1 holds name 3 of the names file"),
        ("src/home.py", f"HOME = '{HOME}/dev'\n", "src/home.py:1 holds the home folder"),
        ("src/folder.md", f"See ~/.claude/projects/{HOME_FOLDER_NAME}-dev.\n", "src/folder.md:1 holds the home"),
        (f"src/{PRIVATE_NAME.upper()}.py", "", "the path src/{private}.py holds name 3 of the names file"),
    ],
)
def test_the_check_refuses_a_file_that_holds_private_text_without_naming_the_text(  # noqa: PLR0913 -- one case object would hide the fields of each case from the test's id
    repository: Path, names: Path, capsys: pytest.CaptureFixture[str], path: str, text: str, report: str
) -> None:
    clean = write(repository, "src/app.py", "print('the widget')\n")
    leaking = write(repository, path, text)

    assert leak_check.main([clean, leaking, "--names", str(names)]) == 1

    output = capsys.readouterr().out
    assert report in output
    assert "src/app.py" not in output
    assert output.splitlines()[-1] == leak_check.REFUSAL_HINT
    assert PRIVATE_NAME.casefold() not in output.casefold()
    assert Path.home().as_posix() not in output


def test_the_check_passes_clean_files_and_reads_the_target_of_a_symbolic_link(
    repository: Path, names: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean = write(repository, "src/app.py", "print('the widget')\n")
    (repository / "src" / "link").symlink_to(f"../{PRIVATE_NAME}/app.py")

    assert leak_check.main([clean, "--names", str(names)]) == 0
    assert leak_check.main([clean, "src/link", "--names", str(names)]) == 1
    assert "src/link:1 holds name 3 of the names file" in capsys.readouterr().out


def test_the_check_passes_an_allowed_text_and_refuses_the_name_outside_it(
    repository: Path, names: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    names.write_text(f"{PRIVATE_NAME}\n!public-{PRIVATE_NAME}\n", encoding="utf-8")
    allowed = write(repository, "src/login.py", f"# Signed in as PUBLIC-{PRIVATE_NAME.upper()}.\n")
    leaking = write(repository, "src/test.py", f"# Signed in as public-{PRIVATE_NAME} and {PRIVATE_NAME}-test.\n")

    assert leak_check.main([allowed, "--names", str(names)]) == 0
    assert leak_check.main([allowed, leaking, "--names", str(names)]) == 1
    assert "src/test.py:1 holds name 1 of the names file" in capsys.readouterr().out


def test_without_a_names_file_the_check_refuses_only_the_home_folder(
    repository: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    named = write(repository, "src/names.py", f"# Built for {PRIVATE_NAME}.\n")
    home = write(repository, "src/home.py", f"HOME = '{HOME}'\n")
    missing = str(tmp_path / "no-names.txt")

    assert leak_check.main([named, "--names", missing]) == 0
    assert leak_check.main([named, home, "--names", missing]) == 1
    assert "src/home.py:1 holds the home folder" in capsys.readouterr().out


def test_the_check_of_a_commit_message_reads_its_text_and_not_its_path(
    tmp_path: Path, names: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / PRIVATE_NAME
    folder.mkdir()
    message = folder / "COMMIT_EDITMSG"
    message.write_text("Fix the widget\n", encoding="utf-8")

    assert leak_check.main(["--commit-message", str(message), "--names", str(names)]) == 0

    message.write_text(f"Fix the widget\n\nThe widget of {PRIVATE_NAME}.\n", encoding="utf-8")
    assert leak_check.main(["--commit-message", str(message), "--names", str(names)]) == 1
    assert "the commit message:3 holds name 3 of the names file" in capsys.readouterr().out


def test_the_check_of_a_commit_message_reads_a_line_that_starts_with_a_hash(
    tmp_path: Path, names: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # `git commit -m` keeps such a line, and the hook cannot know whether git strips it.
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(f"Fix the widget\n\n# {PRIVATE_NAME}\n", encoding="utf-8")

    assert leak_check.main(["--commit-message", str(message), "--names", str(names)]) == 1
    assert "the commit message:3 holds name 3 of the names file" in capsys.readouterr().out


def test_the_script_exits_with_the_answer_of_the_check(
    repository: Path, names: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leaking = write(repository, "src/names.py", f"# Built for {PRIVATE_NAME}.\n")
    monkeypatch.setattr(sys, "argv", ["leak_check.py", leaking, "--names", str(names)])

    with pytest.raises(SystemExit) as stop:
        runpy.run_path(leak_check.__file__, run_name="__main__")

    assert stop.value.code == 1
