"""The export of the private merges to a local checkout of the public repository, in `scripts/export.py`."""

import json
import os
import re
import runpy
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import export
import pytest
from conftest import git
from programs import write_program

#: The private names of the tests' names file.
PRIVATE_NAME = "Hushproject"
PRIVATE_FILES = {
    "pyproject.toml": (
        '[project]\nname = "widget"\nversion = "0.1.0"\nrequires-python = ">=3.14"\n\n'
        '[tool.uv.workspace]\nmembers = ["addons/*"]\n\n[tool.uv]\nexclude-newer = "7 days"\n'
    ),
    "addons/extra/pyproject.toml": (
        '[project]\nname = "widget-extra"\nversion = "0.1.0"\nrequires-python = ">=3.14"\n'
        'dependencies = ["widget"]\n\n[tool.uv.sources]\nwidget = { workspace = true }\n'
    ),
    "plugin/.claude-plugin/plugin.json": json.dumps({"name": "widget", "description": "The widget."}, indent=2) + "\n",
    "src/app.py": "print('the widget')\n",
    "docs/history/2026-12-01-session.md": f"The session of {PRIVATE_NAME}.\n",
    "docs/launch-kit/numbers.md": "The numbers.\n",
    "docs/specs/2026-12-01-public-design.md": "A design.\n",
    "docs/specs/2026-12-02-private-design.md": f"A design for {PRIVATE_NAME.upper()}.\n",
    "docs/plans/2026-12-03-hushproject-plan.md": "A plan whose name says it all.\n",
    "docs/how-it-works.md": "How the widget works.\n",
}
#: A stand-in for `claude` that passes only a plugin manifest with a version, as `--strict` does.
FAKE_CLAUDE = (
    "import sys\n"
    "if '\"version\"' not in open('plugin/.claude-plugin/plugin.json', encoding='utf-8').read():\n"
    "    print('no version')\n"
    "    sys.exit(1)\n"
)
TAG = "v0.3.0"
#: The `core.autocrlf` of each repository of a test, as git has it on macOS. Git for Windows sets it to
#: true, and then reads a file of `\r\n` lines as changed after the export's mixed reset.
AUTOCRLF = "false"
#: The stand-in for the home folder in a case, because each test process has a home folder of its own.
HOME = "<the home folder>"


@pytest.fixture(scope="module")
def private_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A private repository whose one commit holds `PRIVATE_FILES` and its `uv.lock`, tagged `TAG`."""
    folder = tmp_path_factory.mktemp("template") / "private"
    git(folder.parent, "init", "--quiet", "--initial-branch=main", str(folder))
    git(folder, "config", "core.autocrlf", AUTOCRLF)
    for path, text in PRIVATE_FILES.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text, encoding="utf-8")
    # The Python of the test run, because uv finds no managed Python in the test home, such as on a test
    # machine of GitHub.
    subprocess.run(("uv", "lock", "--quiet", "--offline", "--python", sys.executable), cwd=folder, check=True)
    git(folder, "add", ".")
    git(folder, "commit", "--quiet", "--message", "Start the widget")
    git(folder, "tag", TAG)
    return folder


@pytest.fixture
def private(private_template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the private repository, made the current folder."""
    folder = tmp_path / "private"
    shutil.copytree(private_template, folder)
    monkeypatch.chdir(folder)
    return folder


@pytest.fixture
def public(tmp_path: Path) -> Path:
    """An empty public checkout."""
    git(tmp_path, "init", "--quiet", "--initial-branch=main", "public")
    git(tmp_path / "public", "config", "core.autocrlf", AUTOCRLF)
    return tmp_path / "public"


@pytest.fixture
def names(tmp_path: Path) -> Path:
    path = tmp_path / "private-names.txt"
    path.write_text(f"# The names of the private projects.\n\n{PRIVATE_NAME.lower()}\n", encoding="utf-8")
    return path


@dataclass(frozen=True)
class Checkouts:
    """The private repository, the public checkout and the names file of one test."""

    private: Path
    public: Path
    names: Path


@pytest.fixture
def checkouts(private: Path, public: Path, names: Path) -> Checkouts:
    return Checkouts(private, public, names)


@pytest.fixture(autouse=True)
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "bin"
    program = write_program(folder, "claude", FAKE_CLAUDE)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return program


def run_export(checkouts: Checkouts) -> None:
    assert export.main([str(checkouts.public), "--through", "main", "--names", str(checkouts.names)]) == 0


def merge_pr(private: Path, files: dict[str, str], title: str) -> None:
    """Merge a branch that writes `files` into `main`, as GitHub merges a PR titled `title`."""
    git(private, "switch", "--quiet", "--create", "feature")
    for path, text in files.items():
        (private / path).parent.mkdir(parents=True, exist_ok=True)
        (private / path).write_text(text, encoding="utf-8")
    git(private, "add", ".")
    git(private, "commit", "--quiet", "--message", "Work on the feature")
    git(private, "switch", "--quiet", "main")
    git(private, "merge", "--quiet", "--no-ff", "feature", "-m", "Merge pull request #5 from acme/feature", "-m", title)
    git(private, "branch", "--quiet", "--delete", "feature")


def public_log(public: Path) -> list[str]:
    return git(public, "log", "--format=%an <%ae> %ce|%s|%(trailers:key=Exported-From,valueonly)").split("\n\n")


def test_the_first_export_is_one_commit_without_the_private_files(
    checkouts: Checkouts, capsys: pytest.CaptureFixture[str]
) -> None:
    run_export(checkouts)

    head = git(checkouts.private, "rev-parse", "HEAD")
    assert public_log(checkouts.public) == [
        f"YesMerge <hello@yesmerge.dev> hello@yesmerge.dev|{export.FIRST_COMMIT_MESSAGE}|{head}"
    ]
    assert git(checkouts.public, "ls-files").split() == [
        "docs/how-it-works.md",
        "docs/specs/2026-12-01-public-design.md",
        "plugin/.claude-plugin/plugin.json",
        "pyproject.toml",
        "src/app.py",
        "uv.lock",
    ]
    assert "without 2 private documents" in capsys.readouterr().out


def test_the_export_reports_each_public_line_that_links_to_a_left_out_document(
    checkouts: Checkouts, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        "docs/architecture.md": (
            "See [the design](specs/2026-12-02-private-design.md).\nSee `docs/specs/2026-12-01-public-design.md`.\n"
        ),
        "docs/specs/2026-12-05-later-design.md": "It builds on `docs/specs/2026-12-02-private-design.md`.\n",
    }
    merge_pr(checkouts.private, files, "Link the designs")

    run_export(checkouts)

    short_id = git(checkouts.private, "rev-parse", "HEAD")[: export.SHORT_ID_LENGTH]
    document = "docs/specs/2026-12-02-private-design.md"
    assert capsys.readouterr().err.splitlines() == [
        f"{short_id}: warning: docs/architecture.md:1 links to the left-out document {document}",
        f"{short_id}: warning: docs/specs/2026-12-05-later-design.md:1 links to the left-out document {document}",
    ]
    assert "docs/architecture.md" in git(checkouts.public, "ls-files").split()


def test_the_export_writes_the_tag_version_into_the_plugin_and_locks_without_the_add_ons(checkouts: Checkouts) -> None:
    run_export(checkouts)

    manifest = json.loads((checkouts.public / export.PLUGIN_MANIFEST).read_text(encoding="utf-8"))
    assert manifest == {"name": "widget", "description": "The widget.", "version": "0.3.0"}
    lock = (checkouts.public / export.LOCK_FILE).read_text(encoding="utf-8")
    assert "widget-extra" not in lock
    private_time = export.EXCLUDE_NEWER_LINE.search((checkouts.private / export.LOCK_FILE).read_text(encoding="utf-8"))
    assert private_time is not None
    assert private_time.group(0) in lock


@pytest.mark.parametrize(
    "line",
    [
        # The form of uv before 0.13.
        'exclude-newer = "2026-12-09T18:17:27.486775Z"',
        # The form of uv 0.13.17 for a relative window.
        'exclude-newer = "0001-01-01T00:00:00Z" # This has no effect and is included for backwards compatibility'
        " when using relative exclude-newer values.",
    ],
)
def test_the_exclude_newer_line_is_found_whole_in_each_form_of_uv(line: str) -> None:
    lock = f'version = 1\n\n[options]\n{line}\nexclude-newer-span = "P7D"\n'

    found = export.EXCLUDE_NEWER_LINE.search(lock)

    assert found is not None
    assert found.group(0) == line


def test_each_later_commit_of_main_becomes_one_public_commit_with_its_title(
    checkouts: Checkouts, capsys: pytest.CaptureFixture[str]
) -> None:
    private = checkouts.private
    run_export(checkouts)
    merge_pr(private, {"src/app.py": "print('the new widget')\n"}, "Print the new widget")
    merge_pr(private, {"docs/history/2026-12-04-session.md": "A record.\n"}, "Record a session")
    (private / "README.md").write_text("The widget.\n", encoding="utf-8")
    git(private, "add", ".")
    git(private, "commit", "--quiet", "--message", "Add a README")
    capsys.readouterr()

    run_export(checkouts)

    newest = git(private, "rev-list", "--first-parent", "--max-count=3", "main").split()
    assert [line.split("|")[1:] for line in public_log(checkouts.public)[:2]] == [
        ["Add a README", newest[0]],
        ["Print the new widget", newest[2]],
    ]
    output = capsys.readouterr().out
    assert f"{newest[1][: export.SHORT_ID_LENGTH]}: no public change" in output
    assert "read 3 private commits" in output
    assert (checkouts.public / "src/app.py").read_text(encoding="utf-8") == "print('the new widget')\n"

    run_export(checkouts)
    assert "read 0 private commits" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("path", "text", "title", "report"),
    [
        ("src/names.py", f"# Built for {PRIVATE_NAME}.\n", "Name the project", "src/names.py:1 holds name 3 of"),
        ("src/home.py", f"HOME = '{HOME}/dev'\n", "Name the home", "src/home.py:1 holds the home folder"),
        (f"src/{PRIVATE_NAME}.py", "", "Add a module", "the path src/<private>.py holds name 3 of"),
        ("src/app.py", "print(1)\n", f"Fix {PRIVATE_NAME}", "the commit message holds name 3 of"),
    ],
)
def test_the_leak_check_stops_the_export_without_naming_the_private_text(  # noqa: PLR0913 -- one case object would hide the fields of each case from the test's id
    checkouts: Checkouts, path: str, text: str, title: str, report: str
) -> None:
    run_export(checkouts)
    # The leak check finds the home folder in its form with forward slashes.
    merge_pr(checkouts.private, {path: text.replace(HOME, Path.home().as_posix())}, title)
    before = git(checkouts.public, "rev-parse", "HEAD")

    with pytest.raises(SystemExit, match=re.escape(report)) as stop:
        run_export(checkouts)

    assert PRIVATE_NAME.casefold() not in str(stop.value).casefold()
    assert git(checkouts.public, "rev-parse", "HEAD") == before
    assert git(checkouts.public, "status", "--porcelain") == ""


def test_the_leak_check_reads_the_target_of_a_symbolic_link_and_leaves_out_a_private_link_document(
    checkouts: Checkouts,
) -> None:
    private = checkouts.private
    (private / "src" / "link").symlink_to(f"../{PRIVATE_NAME}/app.py")
    (private / "docs" / "specs" / "link.md").symlink_to(f"../{PRIVATE_NAME}.md")
    git(private, "add", ".")
    git(private, "commit", "--quiet", "--message", "Link the app")

    with pytest.raises(SystemExit, match=re.escape("src/link:1 holds name 3 of the names file")) as stop:
        run_export(checkouts)

    assert "docs/specs/link.md" not in str(stop.value)


def test_a_squash_exports_the_repair_of_a_leak_as_one_commit(checkouts: Checkouts) -> None:
    private = checkouts.private
    run_export(checkouts)
    merge_pr(private, {"src/names.py": f"# Built for {PRIVATE_NAME}.\n"}, "Name the project")
    with pytest.raises(SystemExit, match="export with --squash --through <the merge of the repair>"):
        run_export(checkouts)
    merge_pr(private, {"src/names.py": "# Built for a project.\n"}, "Remove the name")
    repair = git(private, "rev-parse", "HEAD")
    merge_pr(private, {"src/later.py": "print('later')\n"}, "Add a later module")
    with pytest.raises(SystemExit, match="src/names.py:1 holds"):
        run_export(checkouts)

    squash = [str(checkouts.public), "--names", str(checkouts.names), "--squash", "--through", repair]
    assert export.main(squash) == 0
    run_export(checkouts)

    later = git(private, "rev-parse", "HEAD")
    assert [line.split("|")[1:] for line in public_log(checkouts.public)[:2]] == [
        ["Add a later module", later],
        ["Remove the name", repair],
    ]
    assert (checkouts.public / "src/names.py").read_text(encoding="utf-8") == "# Built for a project.\n"


def test_a_squash_whose_repair_restores_the_public_files_still_moves_past_the_leak(checkouts: Checkouts) -> None:
    private = checkouts.private
    run_export(checkouts)
    merge_pr(private, {"src/app.py": f"# Built for {PRIVATE_NAME}.\n"}, "Name the project")
    merge_pr(private, {"src/app.py": PRIVATE_FILES["src/app.py"]}, "Remove the name")

    assert export.main([str(checkouts.public), "--names", str(checkouts.names), "--squash"]) == 0
    run_export(checkouts)

    repair = git(private, "rev-parse", "HEAD")
    assert [line.split("|")[1:] for line in public_log(checkouts.public)[:1]] == [["Remove the name", repair]]


@pytest.mark.parametrize("exported_before", [False, True])
def test_a_squash_refuses_the_tip_of_a_repair_branch_off_the_first_parent_line_of_main(
    checkouts: Checkouts, exported_before: bool
) -> None:
    private = checkouts.private
    run_export(checkouts)
    git(private, "branch", "repair")
    merge_pr(private, {"src/app.py": "print(1)\n"}, f"Fix {PRIVATE_NAME}")
    git(private, "switch", "--quiet", "repair")
    git(private, "commit", "--quiet", "--allow-empty", "--message", "Repair the title")
    git(private, "switch", "--quiet", "main")
    exported = [str(checkouts.public), "--names", str(checkouts.names), "--through", "repair"]
    if exported_before:
        assert export.main(exported) == 0
    before = git(checkouts.public, "rev-parse", "HEAD")

    with pytest.raises(SystemExit, match="--squash needs a --through on the first-parent line of main"):
        export.main([*exported, "--squash"])

    assert git(checkouts.public, "rev-parse", "HEAD") == before


def test_a_second_export_stops_while_another_export_holds_the_public_checkout(checkouts: Checkouts) -> None:
    with export.export_lock(checkouts.public), pytest.raises(SystemExit, match="another export writes to"):
        run_export(checkouts)

    run_export(checkouts)


def test_a_failed_plugin_check_stops_the_export(checkouts: Checkouts, fake_claude: Path) -> None:
    write_program(fake_claude.parent, "claude", "import sys\nprint('a warning')\nsys.exit(1)\n")

    with pytest.raises(SystemExit, match="claude plugin validate plugin --strict failed .*a warning"):
        run_export(checkouts)
    assert git(checkouts.public, "log", "--oneline", "--all") == ""


def test_the_export_takes_a_tracked_file_that_an_ignore_file_of_the_public_checkout_names(checkouts: Checkouts) -> None:
    (checkouts.public / ".git" / "info" / "exclude").write_text("*.log\n", encoding="utf-8")
    merge_pr(checkouts.private, {"tests/sample.log": "a sample\n"}, "Add a sample log")

    run_export(checkouts)

    assert "tests/sample.log" in git(checkouts.public, "ls-files").split()


@pytest.mark.parametrize("path", ["src/app.py", "src/new.py"])
def test_the_export_refuses_a_public_checkout_with_a_change_or_an_untracked_file(
    checkouts: Checkouts, path: str
) -> None:
    run_export(checkouts)
    git(checkouts.public, "config", "status.showUntrackedFiles", "no")
    (checkouts.public / path).write_text("changed\n", encoding="utf-8")

    with pytest.raises(SystemExit, match="holds uncommitted changes or untracked files"):
        run_export(checkouts)


def test_the_export_refuses_a_public_checkout_whose_commits_name_no_private_commit(checkouts: Checkouts) -> None:
    git(checkouts.public, "commit", "--quiet", "--allow-empty", "--message", "A commit of the public repository")

    with pytest.raises(SystemExit, match="names its private commit in the trailer Exported-From"):
        run_export(checkouts)


def test_the_export_refuses_an_exported_commit_that_main_does_not_reach(checkouts: Checkouts) -> None:
    run_export(checkouts)
    git(checkouts.private, "commit", "--quiet", "--amend", "--message", "Start the widget again")

    with pytest.raises(SystemExit, match="is no ancestor of main"):
        run_export(checkouts)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (None, "write the private names into"),
        ("# Only a comment.\n\n", "holds no private name"),
    ],
)
def test_the_export_needs_a_names_file_with_a_name(checkouts: Checkouts, text: str | None, message: str) -> None:
    checkouts.names.unlink()
    if text is not None:
        checkouts.names.write_text(text, encoding="utf-8")

    with pytest.raises(SystemExit, match=message):
        run_export(checkouts)


def test_the_export_needs_claude_on_path(
    checkouts: Checkouts, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_claude.unlink()
    monkeypatch.setenv("PATH", str(fake_claude.parent))

    with pytest.raises(SystemExit, match="needs the program claude on PATH"):
        run_export(checkouts)


def test_the_leak_terms_hold_the_names_and_both_forms_of_the_home_folder(names: Path) -> None:
    terms = export.leak_terms(names, Path("/Users/alex"))

    assert [term.text for term in terms] == [PRIVATE_NAME.lower(), "/Users/alex", "-Users-alex"]
    assert terms[0].label == "name 3 of the names file"


def test_the_left_out_links_name_each_line_that_names_a_left_out_document_by_its_file_name(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text(
        "See [the design](specs/2026-12-02-private-design.md).\n"
        "See `docs/specs/2026-12-01-public-design.md`.\n"
        "See https://github.com/acme/widget/blob/main/docs/plans/2026-12-03-plan.md.\n",
        encoding="utf-8",
    )
    left_out = ["docs/specs/2026-12-02-private-design.md", "docs/plans/2026-12-03-plan.md"]

    assert export.left_out_links(tmp_path, left_out) == [
        "docs/guide.md:1 links to the left-out document docs/specs/2026-12-02-private-design.md",
        "docs/guide.md:3 links to the left-out document docs/plans/2026-12-03-plan.md",
    ]


def test_the_plugin_version_replaces_an_earlier_version(tmp_path: Path) -> None:
    manifest = tmp_path / export.PLUGIN_MANIFEST
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": "0.1.0", "name": "widget"}), encoding="utf-8")

    export.set_plugin_version(tmp_path, "0.2.0")

    assert manifest.read_text(encoding="utf-8") == '{\n  "version": "0.2.0",\n  "name": "widget"\n}\n'


def test_the_script_without_a_public_checkout_prints_its_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["export.py"])

    with pytest.raises(SystemExit, match="2"):
        runpy.run_path(export.__file__, run_name="__main__")
