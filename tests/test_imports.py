import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from yesmerge.domain.code_change import code_tree

PACKAGE = Path(__file__).parent.parent / "src" / "yesmerge"
#: The web libraries, which only the dashboard server loads, so no other command and no hook pays for them.
WEB_LIBRARIES = ("fastapi", "uvicorn", "jinja2", "markdown", "starlette")

#: The one place each module may be imported from, as paths under the package. The sample project of
#: `yesmerge sample create` is a project of its own, with its own SQLite file.
ALLOWED_IMPORTERS: dict[str, tuple[str, ...]] = {
    "sqlite3": ("store", "project/templates/sample"),
    "subprocess": ("origins", "project/commands.py"),
    "urllib": ("origins",),
    **dict.fromkeys(WEB_LIBRARIES, ("dashboard",)),
}


#: The YesMerge packages that each package may import, by the first part of the module path under `yesmerge`.
#: The module `names` imports only the standard library, so the store and the config may build a name
#: through it.
ALLOWED_PACKAGES: dict[str, tuple[str, ...]] = {
    "store": ("models", "names", "store"),
    "models": ("models",),
    "config": ("config", "models", "names", "platform"),
}

#: The YesMerge packages that each package must not import.
FORBIDDEN_PACKAGES: dict[str, tuple[str, ...]] = {
    "origins": ("domain", "project", "cli"),
    "hooks": ("cli", "addons"),
}

#: The prefix of the top module name of each add-on, such as `yesmerge_insights`.
ADDON_MODULE_PREFIX = "yesmerge_"

#: Every import of a command module from outside `cli`, as the importing file and the imported module.
CLI_EDGES: set[tuple[str, str]] = {
    # Only for the type of `PassContext.gate_run`, under `TYPE_CHECKING`.
    ("addons.py", "cli.gate"),
    ("dashboard/board.py", "cli.backlog_line"),
    ("dashboard/board.py", "cli.board_facts"),
    ("dashboard/board.py", "cli.gate"),
    ("dashboard/limits.py", "cli.backlog_line"),
    ("dashboard/limits.py", "cli.board_facts"),
    ("dashboard/limits.py", "cli.machine_reading"),
    ("dashboard/limits.py", "cli.usage"),
    ("dashboard/reviews.py", "cli.health_process"),
    ("dashboard/server.py", "cli.addons"),
    ("dashboard/server.py", "cli.approvals"),
    ("dashboard/server.py", "cli.backlog"),
    ("dashboard/server.py", "cli.board_facts"),
    ("dashboard/server.py", "cli.dashboard"),
    ("dashboard/server.py", "cli.runner"),
    ("dashboard/server.py", "cli.session_open"),
    ("dashboard/step_session.py", "cli.comments"),
    ("dashboard/step_session.py", "cli.worker_start"),
    ("entry.py", "cli"),
}


def imported_modules(tree: ast.Module) -> list[str]:
    """The absolute module paths that `tree` imports. A name that a `from yesmerge import` statement imports
    counts as the module `yesmerge.<name>`, whether the name is a package, such as `workers`, or a name of
    `yesmerge/__init__.py`, such as `tool_version`. A relative import counts as no module, and
    `test_no_module_uses_a_relative_import` keeps the package free of relative imports."""
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "yesmerge":
            modules += [f"yesmerge.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
    return modules


def importers(root: Path, module: str) -> list[str]:
    """Every file under `root` that imports `module`, as a path relative to `root`."""
    return [
        path.relative_to(root).as_posix()
        for path in sorted(root.rglob("*.py"))
        if any(name.split(".")[0] == module for name in imported_modules(ast.parse(path.read_text(encoding="utf-8"))))
    ]


def yesmerge_edges(root: Path) -> set[tuple[str, str]]:
    """Every import of a YesMerge module under `root`, as the importing file relative to `root` and the
    imported module path without the leading `yesmerge.`."""
    return {
        (path.relative_to(root).as_posix(), name.removeprefix("yesmerge."))
        for path in root.rglob("*.py")
        for name in imported_modules(ast.parse(path.read_text(encoding="utf-8")))
        if name.startswith("yesmerge.")
    }


def package_of(relative: str) -> str:
    """The first part of a path or a module path under the package, such as `store` for `store/rows.py`."""
    return relative.replace("/", ".").split(".")[0]


def is_allowed(relative: str, allowed: tuple[str, ...]) -> bool:
    return any(relative == prefix or relative.startswith(f"{prefix}/") for prefix in allowed)


@pytest.mark.parametrize("module", sorted(ALLOWED_IMPORTERS))
def test_only_the_allowed_packages_import(module: str) -> None:
    offenders = [path for path in importers(PACKAGE, module) if not is_allowed(path, ALLOWED_IMPORTERS[module])]
    assert offenders == []


def test_the_check_finds_a_forbidden_import(tmp_path: Path) -> None:
    (tmp_path / "domain").mkdir()
    (tmp_path / "domain" / "rules.py").write_text("from subprocess import run\n", encoding="utf-8")
    (tmp_path / "origins").mkdir()
    (tmp_path / "origins" / "git.py").write_text("import subprocess\n", encoding="utf-8")
    found = importers(tmp_path, "subprocess")
    assert found == ["domain/rules.py", "origins/git.py"]
    assert [path for path in found if not is_allowed(path, ALLOWED_IMPORTERS["subprocess"])] == ["domain/rules.py"]


def test_each_package_imports_only_its_allowed_packages() -> None:
    offenders = sorted(
        (importer, module)
        for importer, module in yesmerge_edges(PACKAGE)
        if package_of(importer) in ALLOWED_PACKAGES and package_of(module) not in ALLOWED_PACKAGES[package_of(importer)]
    )
    assert offenders == []


def test_no_package_imports_a_forbidden_package() -> None:
    offenders = sorted(
        (importer, module)
        for importer, module in yesmerge_edges(PACKAGE)
        if package_of(module) in FORBIDDEN_PACKAGES.get(package_of(importer), ())
    )
    assert offenders == []


def addon_importers(root: Path, own_package: str = "") -> list[str]:
    """Every file under `root` that imports an add-on other than `own_package`, as a path relative to
    `root`. The tests of an add-on name the add-on's package, such as `yesmerge_insights`."""
    return [
        path.relative_to(root).as_posix()
        for path in sorted(root.rglob("*.py"))
        if any(
            top.startswith(ADDON_MODULE_PREFIX) and top != own_package
            for top in (name.split(".")[0] for name in imported_modules(ast.parse(path.read_text(encoding="utf-8"))))
        )
    ]


def test_no_module_of_the_core_imports_an_addon() -> None:
    assert addon_importers(PACKAGE) == []


def test_the_check_finds_an_import_of_an_addon(tmp_path: Path) -> None:
    (tmp_path / "dashboard").mkdir()
    (tmp_path / "dashboard" / "server.py").write_text(
        "from yesmerge_insights.views import history_view\n", encoding="utf-8"
    )
    (tmp_path / "cli").mkdir()
    (tmp_path / "cli" / "health.py").write_text(
        "import yesmerge.cli.weekly_issue\nimport yesmerge_weekly_report\n", encoding="utf-8"
    )
    (tmp_path / "entry.py").write_text("import yesmerge\n", encoding="utf-8")
    assert addon_importers(tmp_path) == ["cli/health.py", "dashboard/server.py"]
    assert addon_importers(tmp_path, "yesmerge_insights") == ["cli/health.py"]


#: The names of the strip code of the add-on `insights`, which no script of the core may call.
ADDON_SCRIPT_NAMES = ("drawUsageStrips", "drawRowStrips", "drawDetailStrip", "agentStrips")
#: The scripts of the core's pages.
CORE_SCRIPTS = PACKAGE / "dashboard" / "static"


def addon_script_callers(folder: Path) -> list[str]:
    """The files under `folder` that name a name of `ADDON_SCRIPT_NAMES`, relative to `folder`."""
    return [
        path.relative_to(folder).as_posix()
        for path in sorted(folder.rglob("*"))
        if path.is_file() and any(name in path.read_text(encoding="utf-8") for name in ADDON_SCRIPT_NAMES)
    ]


def test_no_script_of_the_core_names_the_strip_code_of_an_addon() -> None:
    assert addon_script_callers(CORE_SCRIPTS) == []


def test_the_check_finds_a_core_script_that_names_the_strip_code(tmp_path: Path) -> None:
    (tmp_path / "board.js").write_text("window.drawRowStrips();\n", encoding="utf-8")
    (tmp_path / "usage.js").write_text("const chart = 1;\n", encoding="utf-8")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "draw.js").write_text("agentStrips.withoutClickHints();\n", encoding="utf-8")
    assert addon_script_callers(tmp_path) == ["board.js", "lib/draw.js"]


def test_only_the_listed_files_import_a_command_module() -> None:
    edges = {
        (importer, module)
        for importer, module in yesmerge_edges(PACKAGE)
        if package_of(module) == "cli" and package_of(importer) != "cli"
    }
    assert edges == CLI_EDGES


def test_no_module_uses_a_relative_import() -> None:
    """`yesmerge_edges` reads only absolute imports, so a relative import would hide an edge from the tables."""
    relative_importers = [
        path.relative_to(PACKAGE).as_posix()
        for path in sorted(PACKAGE.rglob("*.py"))
        if any(
            isinstance(node, ast.ImportFrom) and node.level > 0
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    ]
    assert relative_importers == []


def test_the_edge_reader_reads_each_yesmerge_import(tmp_path: Path) -> None:
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "rows.py").write_text(
        "import yesmerge.config.paths\nfrom yesmerge.models import Row\nfrom yesmerge import cli\n", encoding="utf-8"
    )
    (tmp_path / "entry.py").write_text("import json\n", encoding="utf-8")
    assert yesmerge_edges(tmp_path) == {
        ("store/rows.py", "config.paths"),
        ("store/rows.py", "models"),
        ("store/rows.py", "cli"),
    }
    assert package_of("store/rows.py") == "store"
    assert package_of("config.paths") == "config"


def test_only_the_serve_command_and_the_inbox_json_import_the_dashboard() -> None:
    """The test searches the code of each file without its comments and docstrings. So a change that
    `same_code` accepts, and over which `yesmerge evidence run` carries passed tests, cannot fail the
    test. The code still holds each string, such as the name in
    `importlib.import_module("yesmerge.dashboard")`."""
    dashboard_importers = [
        path.relative_to(PACKAGE).as_posix()
        for path in sorted(PACKAGE.rglob("*.py"))
        if "yesmerge.dashboard" in code_tree(path.read_text(encoding="utf-8"))
        and not path.is_relative_to(PACKAGE / "dashboard")
    ]
    assert dashboard_importers == ["cli/dashboard.py", "cli/inbox.py"]


HOOK_MODULES = [f"yesmerge.hooks.{path.stem}" for path in sorted((PACKAGE / "hooks").glob("*.py"))]


def loaded_in_fresh_interpreter(modules: list[str], name_filter: str) -> str:
    """The sorted names of `sys.modules` that pass `name_filter`, a Python expression over `name`,
    after a fresh interpreter imports `modules`."""
    code = f"import sys, {', '.join(modules)}; print(sorted(name for name in sys.modules if {name_filter}))"
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout


def test_the_commands_and_the_hooks_load_no_web_library() -> None:
    """A fresh interpreter imports the entry point of every command and every hook module."""
    loaded = loaded_in_fresh_interpreter(["yesmerge.cli", *HOOK_MODULES], f"name.split('.')[0] in {WEB_LIBRARIES!r}")
    assert loaded == "[]\n"


def test_the_hooks_load_no_command_module() -> None:
    """A fresh interpreter imports every hook module, so that a change in a command module cannot break
    a hook."""
    assert loaded_in_fresh_interpreter(HOOK_MODULES, "name.startswith('yesmerge.cli')") == "[]\n"


#: The modules that exist only on POSIX, which no module of the package may import at its top level.
POSIX_ONLY_MODULES = ("fcntl",)
#: The names of `signal` and `os` that exist only on POSIX, which no module may read at its import.
POSIX_ONLY_NAMES = {"signal": ("SIGKILL", "SIGHUP"), "os": ("killpg", "getpgid", "setsid")}
#: The code with which a fresh interpreter imports the modules of its standard input and prints the
#: name of each module that the interpreter then holds outside the package. A name under which
#: `sys.modules` holds a module of another name, such as `__mp_main__`, is no module to import, and
#: neither is a module without a spec, such as the shared module that Cython code creates.
_OUTSIDE_MODULES = """
import importlib, json, sys

for name in json.load(sys.stdin):
    importlib.import_module(name)
print(json.dumps(sorted(
    name for name, module in sys.modules.items() if name.split(".")[0] != "yesmerge" and module.__name__ == name and module.__spec__ is not None
)))
"""
#: The code with which a fresh interpreter imports the package modules of its standard input as on
#: Windows. It first imports each outside module that the package loads on this machine, because the
#: standard library reads `sys.platform` at its own import, such as `subprocess`, which would then look
#: for `_winapi`. The `ssl` module reads the certificate store of Windows when `sys.platform` names
#: Windows, so the code gives it an empty store. It prints each module of the package that fails, with
#: its error.
_IMPORT_AS_ON_WINDOWS = """
import importlib, importlib.abc, json, os, signal, ssl, sys

outside_modules, package_modules, blocked, removed = json.load(sys.stdin)
for name in outside_modules:
    importlib.import_module(name)
ssl.enum_certificates = ssl.enum_crls = lambda store_name: []


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name in blocked:
            raise ImportError(f"{name} exists only on POSIX")


for name in blocked:
    sys.modules.pop(name, None)
sys.meta_path.insert(0, Blocker())
sys.platform = "win32"
for module_name, names in removed.items():
    module = {"os": os, "signal": signal}[module_name]
    for name in names:
        if hasattr(module, name):
            delattr(module, name)
for name in package_modules:
    try:
        importlib.import_module(name)
    except Exception as error:
        print(f"{name}: {type(error).__name__}: {error}")
"""


def package_modules() -> list[str]:
    """The module path of each Python file of the package, such as `yesmerge.store.connection`. A file
    under a folder without `__init__.py`, such as the sample project's, belongs to no module path."""
    return [
        ".".join(("yesmerge", *path.relative_to(PACKAGE).with_suffix("").parts)).removesuffix(".__init__")
        for path in sorted(PACKAGE.rglob("*.py"))
        if all((folder / "__init__.py").exists() for folder in path.parents if folder.is_relative_to(PACKAGE))
    ]


def run_in_fresh_interpreter(code: str, arguments: object) -> str:
    """The output of a fresh interpreter that runs `code` with `arguments` as JSON on its standard input.
    A failed run raises with its error output."""
    run = subprocess.run([sys.executable, "-c", code], input=json.dumps(arguments), capture_output=True, text=True)
    assert (run.returncode, run.stderr) == (0, "")
    return run.stdout


def test_every_module_imports_as_on_windows() -> None:
    """A fresh interpreter blocks each POSIX-only module, names its platform `win32`, and lacks each
    POSIX-only name, before it imports every module of the package. The run of the suite on Windows
    imports the same modules on Windows itself."""
    modules = package_modules()
    outside = [
        name
        for name in json.loads(run_in_fresh_interpreter(_OUTSIDE_MODULES, modules))
        if name not in POSIX_ONLY_MODULES
    ]
    assert (
        run_in_fresh_interpreter(_IMPORT_AS_ON_WINDOWS, [outside, modules, POSIX_ONLY_MODULES, POSIX_ONLY_NAMES]) == ""
    )
