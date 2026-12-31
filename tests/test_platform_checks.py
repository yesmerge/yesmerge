"""The code asks for its platform only in the files of `PLATFORM_CHECKS`, and only one module imports each
module of a platform, as `ONE_IMPORTER` names it."""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).parent.parent / "src" / "yesmerge"
#: Each file that may ask for its platform, with what depends on the platform there.
PLATFORM_CHECKS = {
    "platform.py": "the name of the platform, its programs and its folders",
    "output.py": "the error of a closed pipe",
    "config/__init__.py": "the command of VS Code",
    "store/connection.py": "the file lock",
    "origins/child_processes.py": "the choice of the module that starts and ends child processes",
    "origins/processes.py": "the choice of the module that reads the processes and the memory",
    "origins/psutil_processes.py": "the holders of a file, and the readings that Windows lacks",
    "origins/desktop.py": "the banner, the file manager and the program that opens an address",
    "origins/agent_clis.py": "the exit status of a killed CLI, and the quarantine of macOS",
    "origins/claude_setup_token.py": "the terminal of `claude setup-token`",
    "origins/uv_tool.py": "the folder and the command of the installed tool",
    "origins/file_holders.py": "the assertion that the module runs on Windows",
    "origins/job_objects.py": "the assertion that the module runs on Windows",
    "origins/task_scheduler.py": "the assertion that the module runs on Windows",
    "domain/failed_launch.py": "the status of a kill under memory pressure",
    "domain/guard/__init__.py": "the PowerShell tool",
    "domain/guard/entry.py": "the form of the guard's entry",
    "domain/guard/paths.py": "the paths of Git Bash and the suffix `.exe`",
    "domain/guard/state.py": "the folder and the command of the installed tool",
    "hooks/guard.py": "the files of a running tool, which Windows cannot delete",
    "hooks/upgrade_steps.py": "the answer of an upgrade, which Windows installs at the next sign-in",
    "cli/doctor.py": "the line of the platform, and what WSL2 and Windows need",
    "cli/inbox.py": "the open of a session in the Claude app",
    "cli/parser.py": "the choice between the upgrade at the next sign-in of Windows and the install at once",
    "cli/service.py": "the choice of the scheduler, and the task that keeps WSL2 running",
    "cli/standards.py": "the link of a skill, and the old Claude Code parts",
    "cli/test_slots.py": "the removal of a ticket that another process holds open",
    "cli/worker_start.py": "the case of a variable's name",
}
#: The modules that only the one module behind their name may import, by the name of the module.
ONE_IMPORTER = {
    "posix_children": "origins/child_processes.py",
    "windows_children": "origins/child_processes.py",
    "windows_programs": "origins/windows_children.py",
    "job_objects": "origins/windows_children.py",
    "macos_processes": "origins/processes.py",
    "psutil_processes": "origins/processes.py",
    "file_holders": "origins/psutil_processes.py",
}
#: The attributes of the standard library that name the platform, by module.
PLATFORM_ATTRIBUTES = {("sys", "platform"), ("os", "name"), ("platform", "system")}


def _asks_for_the_platform(node: ast.AST) -> bool:
    """Whether the node calls `current_platform`, or reads an attribute of `PLATFORM_ATTRIBUTES`."""
    if isinstance(node, ast.Call):
        return "current_platform" in (getattr(node.func, "id", None), getattr(node.func, "attr", None))
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and (node.value.id, node.attr) in PLATFORM_ATTRIBUTES
    )


def _imported_names(node: ast.AST) -> set[str]:
    """The last part of each module path and each name that an import statement holds."""
    if isinstance(node, ast.ImportFrom):
        return {(node.module or "").rpartition(".")[2], *(alias.name for alias in node.names)}
    if isinstance(node, ast.Import):
        return {alias.name.rpartition(".")[2] for alias in node.names}
    return set()


def _syntax_trees() -> dict[str, ast.Module]:
    return {
        path.relative_to(PACKAGE).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(PACKAGE.rglob("*.py"))
    }


@pytest.mark.parametrize(
    ("code", "asks"),
    [
        ("current_platform() == 'windows'", True),
        ("platform.current_platform()", True),
        ("sys.platform", True),
        ("os.name", True),
        ("platform.system()", True),
        ("row.platform", False),
        ("path.name", False),
    ],
)
def test_the_reader_finds_each_way_to_ask_for_the_platform(code: str, asks: bool) -> None:
    assert any(map(_asks_for_the_platform, ast.walk(ast.parse(code)))) == asks


def test_only_the_listed_files_ask_for_the_platform() -> None:
    found = {file for file, tree in _syntax_trees().items() if any(map(_asks_for_the_platform, ast.walk(tree)))}
    assert found - set(PLATFORM_CHECKS) == set(), (
        "these files ask for the platform: move the check behind a function of `yesmerge.platform` or of an "
        "origin module. A file whose own job depends on the platform goes into `PLATFORM_CHECKS`, with that job"
    )
    assert set(PLATFORM_CHECKS) - found == set(), (
        "these files ask for the platform no more: remove them from PLATFORM_CHECKS"
    )


@pytest.mark.parametrize("module", ONE_IMPORTER)
def test_only_one_module_imports_the_module_of_a_platform(module: str) -> None:
    """The one importer keeps the steps of a start in their order. For example, a child of Windows starts
    suspended, and a caller that forgets to resume the child waits for a program that never runs."""
    importers = {
        file
        for file, tree in _syntax_trees().items()
        if any(module in _imported_names(node) for node in ast.walk(tree))
    }
    assert importers == {ONE_IMPORTER[module]}
