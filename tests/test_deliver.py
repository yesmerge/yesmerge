"""`yesmerge deliver`, from the command line to the rows it writes and the commits it moves, in the
primary checkout of a clone of a bare `origin`. A fake stands in for GitHub, and its merge merges the
PR's branch into the bare `origin` for real, so the deploy command `git pull --ff-only` finds the
merge commit. The migrate and verify commands and the two checks are shell scripts beside the
checkout that write marker files.

The registered repository `acme/widget` holds PR #7 on `feature` at tier auto, which changes a text
file, and PR #8 on `schema` at tier human, which carries a migration and holds the human's yes. Each
has the records of its head, taken while `main` stood where it stands."""

import json
import os
import shutil
import sqlite3
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple, NoReturn

import pytest
from conftest import (
    COMMENT_URL,
    MERGE_ERROR,
    WORKTREE_CALL_TIMED_OUT,
    FakeClaude,
    FakeGithub,
    MergeAnswer,
    RegisteredCheckout,
    exited_pid,
    git,
    held_test_slot,
    new_repository,
    slot_lock_file,
    timed_out_worktree_call,
)
from sample_rows import VALID_ROWS, insert

from yesmerge.cli import deliver as deliver_command
from yesmerge.cli import main, test_slots
from yesmerge.cli.backlog import PlanFiling
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE
from yesmerge.models import YesMergeError
from yesmerge.models.evidence import CheckName, EvidenceCheck
from yesmerge.models.github import ADDED_STATUS, NO_SUB_ISSUES, Comment, IssueCloseReason, SubIssueCount
from yesmerge.models.tier_changes import Tier
from yesmerge.models.work import Claim, Intake, NewWorkItem
from yesmerge.origins import command as origin_command
from yesmerge.origins import git as origin_git
from yesmerge.origins import github, processes
from yesmerge.project import Step, commands
from yesmerge.store.deliveries import write_migration_files
from yesmerge.store.evidence import put_evidence_check
from yesmerge.store.migrate import schema_version
from yesmerge.store.rows import utc_text
from yesmerge.store.work import add_work_item, claim, set_pr_number

NOW = datetime(2026, 9, 26, 9, 0, tzinfo=UTC)
MIGRATION = "db/migrations/0002_widget.py"
GREEN = {"probes": [{"name": "site", "passed": True, "detail": "the homepage answers 200"}]}
RED = {
    "probes": [
        {"name": "site", "passed": True, "detail": "200"},
        {"name": "services", "passed": False, "detail": "web did not restart"},
    ]
}
INTAKE_LINE = {
    "auto": 'Tier: auto — criterion 1: "a task of an approved design and plan"',
    "human": 'Tier: human — list: "schema migrations, backfills and other one-off writes to production data"',
}
SCRIPTS = {
    "precommit.sh": 'echo "precommit SKIP=$SKIP $(ls | tr "\\n" " ")" >> "$ROOT/checks.log"\n',
    "tests.sh": 'echo "tests SKIP=$SKIP $(ls | tr "\\n" " ")" >> "$ROOT/checks.log"\n'
    'if [ -f "$ROOT/fail-tests" ]; then echo "2 failed, 40 passed" >&2; exit 1; fi\n',
    "migrate.sh": 'echo "applied $(ls db/migrations | tr "\\n" " ")" >> "$ROOT/migrate.log"\n',
    "deploy.sh": 'git pull --ff-only --quiet\necho "$YESMERGE_MERGE_SHA" > "$ROOT/deploy-env.txt"\n',
    "verify.sh": 'echo "$YESMERGE_MERGE_SHA $YESMERGE_PREVIOUS_SHA $YESMERGE_DEPLOYED_AT" > "$ROOT/verify-env.txt"\n'
    'cat "$ROOT/probes.json"\n',
}


#: The variable that names the site's folder to the scripts. Each test copies the template site into a
#: folder of its own, so the committed `yesmerge.toml` names the folder by this variable.
SITE_VARIABLE = "DELIVER_SITE"
SCRIPT_COMMAND_PREFIX = f"ROOT=${SITE_VARIABLE} sh ${SITE_VARIABLE}"
TESTS_COMMAND = f"{SCRIPT_COMMAND_PREFIX}/tests.sh"
YESMERGE_TOML = f"""
[project]
default_branch = "main"
plans_dir = "docs/plans"

[setup]
steps = [{{ name = "ready", run = "touch ready-marker", timeout = "1m" }}]

[checks]
precommit = "{SCRIPT_COMMAND_PREFIX}/precommit.sh"
tests = "{TESTS_COMMAND}"
coverage = "true"

[deliver]
deploy = {{ run = "{SCRIPT_COMMAND_PREFIX}/deploy.sh", timeout = "1m" }}
migrate = {{ run = "{SCRIPT_COMMAND_PREFIX}/migrate.sh", timeout = "1m" }}
migrations = "db/migrations/*.py"
verify = {{ run = "{SCRIPT_COMMAND_PREFIX}/verify.sh", timeout = "1m" }}

[deliver.merge_result]
setup = ["ready"]
environment = {{ SKIP = "lychee" }}
timeout = "1m"
"""


#: An escape line that names the merged PR #5, which `with_escape_line` adds.
CAUSED_LINE = "Escape. Introduced by PR #5. Should have been caught by stage d. Review missed. Cause failure-path."


@dataclass(frozen=True)
class Site:
    """The folder beside the checkout that the scripts write into, the primary checkout, the clone
    that authors the branches, and the fake GitHub."""

    root: Path
    checkout: Path
    author: Path
    hub: FakeGithub

    def open_pull_request(self, number: int, branch: str, tier: Tier) -> None:
        """PR `number` on the pushed `branch`, whose body opens with the intake line of `tier`."""
        self.hub.add(number, branch, "OPEN")
        self.hub.heads[number] = git(self.author, "rev-parse", f"origin/{branch}")
        self.hub.bodies[number] = f"{INTAKE_LINE[tier]}\n\nWhat the PR builds."
        changed = git(self.author, "diff", "--name-only", f"origin/main...origin/{branch}")
        self.hub.changed_files[number] = changed.splitlines()

    def probes(self, probes: dict[str, Any] | str) -> None:
        text = probes if isinstance(probes, str) else json.dumps(probes)
        (self.root / "probes.json").write_text(text)

    def origin_main(self) -> str:
        return git(self.author, "ls-remote", "origin", "refs/heads/main").split()[0]


@pytest.fixture(scope="session")
def template_site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The scripts, the upstream, the bare `origin`, the author clone with the pushed branches
    `feature` and `schema`, and the primary checkout `widget`, built once per session. Returns the
    folder that holds them."""
    root = tmp_path_factory.mktemp("deliver-site").resolve()
    for name, text in SCRIPTS.items():
        (root / name).write_text(text)
    upstream = new_repository(root / "upstream", None)
    (upstream / "yesmerge.toml").write_text(YESMERGE_TOML)
    (upstream / "db" / "migrations").mkdir(parents=True)
    (upstream / "db" / "migrations" / "0001_start.py").write_text("")
    git(upstream, "add", ".")
    git(upstream, "commit", "--quiet", "--message", "the widget")
    git(root, "clone", "--quiet", "--bare", str(upstream), str(root / "origin.git"))
    git(root, "clone", "--quiet", str(root / "origin.git"), str(root / "author"))
    author = root / "author"
    for branch, path in (("feature", "app/widget.txt"), ("schema", MIGRATION)):
        git(author, "checkout", "--quiet", "-b", branch, "origin/main")
        (author / path).parent.mkdir(parents=True, exist_ok=True)
        (author / path).write_text(f"{branch}\n")
        git(author, "add", ".")
        git(author, "commit", "--quiet", "--message", branch)
        git(author, "push", "--quiet", "origin", branch)
    git(root, "clone", "--quiet", str(root / "origin.git"), str(root / "widget"))
    return root


@pytest.fixture
def site(tmp_path: Path, template_site: Path, monkeypatch: pytest.MonkeyPatch, fake_github: FakeGithub) -> Site:  # noqa: PLR0913
    """A copy of the template site for this test, with each clone's `origin` at the copy's bare
    `origin`, and the fake GitHub over the copy."""
    root = tmp_path.resolve() / "site"
    shutil.copytree(template_site, root, symlinks=True)
    author, checkout = root / "author", root / "widget"
    for clone in (author, checkout):
        git(clone, "remote", "set-url", "origin", str(root / "origin.git"))
    monkeypatch.setenv(SITE_VARIABLE, str(root))
    fake_github.origin_clone = author
    fake_github.mergeable = "MERGEABLE"
    monkeypatch.chdir(checkout)
    result = Site(root, checkout, author, fake_github)
    result.open_pull_request(7, "feature", "auto")
    result.open_pull_request(8, "schema", "human")
    result.probes(GREEN)
    return result


@pytest.fixture
def repository_folder(site: Site) -> Path:
    return site.checkout


@pytest.fixture
def database(registered_checkout: RegisteredCheckout, site: Site) -> sqlite3.Connection:
    """The work items of PR #7 and PR #8 with the records of their heads, and the human's yes of
    PR #8 at its head."""
    connection = registered_checkout.connection
    items: tuple[tuple[int, str, Tier], ...] = ((7, "feature", "auto"), (8, "schema", "human"))
    for pr, branch, tier in items:
        new = NewWorkItem(project_id=1, branch=branch, intake=Intake(tier=tier, criterion="c"), at=NOW)
        item = add_work_item(connection, new)
        assert item is not None
        set_pr_number(connection, item, pr)
        record_evidence(connection, item.id, site.hub.heads[pr])
    said_at = utc_text(NOW)
    approval = {
        "decision": "yes",
        "said_at": said_at,
        "words": "yes",
        "said_in_session": "s",
        "recorded_at": said_at,
    }
    insert(connection, "approvals", approval | {"work_item_id": 2, "head_sha": site.hub.heads[8]})
    return connection


def record_evidence(connection: sqlite3.Connection, work_item_id: int, head: str) -> None:
    checks: tuple[CheckName, ...] = ("precommit", "tests", "stage_d")
    for check in checks:
        put_evidence_check(
            connection,
            EvidenceCheck(
                check=check,
                passed=True,
                detail="ok",
                test_command=None if check != "tests" else TESTS_COMMAND,
                changed_line_coverage=100.0 if check == "tests" else None,
                exercised="the widget page" if check == "stage_d" else None,
                work_item_id=work_item_id,
                head_sha=head,
                at=NOW,
            ),
        )


def delivery_rows(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute("SELECT * FROM deliveries ORDER BY id")]
    finally:
        connection.row_factory = None


def let_the_owner_go(connection: sqlite3.Connection) -> None:
    """The process that owns every open delivery exits, as a real `yesmerge deliver` does."""
    connection.execute("UPDATE deliveries SET owner_pid = ? WHERE closed_at IS NULL", (exited_pid(),))


def escape_rows(connection: sqlite3.Connection) -> list[tuple[object, ...]]:
    return connection.execute(
        "SELECT work_item_id, introduced_pr, stage, cause, cause_note FROM escapes ORDER BY work_item_id"
    ).fetchall()


def with_escape_line(hub: FakeGithub, pr: int, line: str) -> None:
    """Put `line` after the intake line of the PR's body in place of an earlier escape line, and add the
    merged PR #5 that a line may name."""
    intake, *rest = [text for text in hub.bodies[pr].split("\n") if not text.startswith("Escape.")]
    hub.bodies[pr] = "\n".join((intake, line, *rest))
    hub.add(5, "fix", "MERGED")


def deliver(capsys: pytest.CaptureFixture[str], pr: int) -> tuple[int, str, str]:
    capsys.readouterr()
    code = main(["deliver", str(pr)])
    printed = capsys.readouterr()
    return code, printed.out, printed.err


def said(out: str) -> list[str]:
    """The lines that `yesmerge deliver` printed with its clock, without the clock."""
    return [line.split("  ", 1)[1] for line in out.splitlines() if line[:2].isdigit()]


def test_a_green_delivery_merges_deploys_and_passes_its_probes(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    before = site.origin_main()
    code, out, err = deliver(capsys, 7)
    assert (code, err) == (0, "")
    merge_sha = site.origin_main()
    assert git(site.checkout, "rev-parse", "HEAD") == merge_sha
    (row,) = delivery_rows(database)
    assert (row["stage"], row["merge_sha"], row["migration_files"], row["closed_at"]) == (4, merge_sha, "[]", None)
    assert json.loads(row["verification"])["probes"] == GREEN["probes"]
    merge_sha_seen, previous, deployed_at = (site.root / "verify-env.txt").read_text().split()
    assert (merge_sha_seen, previous) == (merge_sha, before)
    assert (site.root / "deploy-env.txt").read_text().strip() == merge_sha
    assert deployed_at == datetime.fromisoformat(row["deployed_at"]).replace(microsecond=0).isoformat()
    assert not (site.root / "checks.log").exists()
    steps = said(out)
    assert steps == [
        f"opened delivery 1 of #7 at {site.hub.heads[7][:8]}",
        f"step 0: the gate passed at {site.hub.heads[7][:8]}, tier auto",
        f"{site.hub.heads[7][:8]} contains main {before[:8]}, so the merge result is the head's "
        "tree, which the evidence run tested",
        "read the approval again right before the merge: tier auto needs no yes",
        f"step 1: merged #7 as {merge_sha[:8]}",
        "step 2: deployed",
        "step 3: no migration",
        "step 4: every probe passed",
    ]
    assert out.endswith(
        "  PASS  site  the homepage answers 200\n#7 is delivered and its probes passed; observe the change, then run "
        '`yesmerge complete 7 --observed "<what you saw>"`\n'
    )
    code, _, err = deliver(capsys, 7)
    assert code == 1
    assert "the delivery of #7 runs in process" in err
    let_the_owner_go(database)
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert "resumed delivery 1 of #7 at step 4" in out


def test_a_red_probe_keeps_the_row_blocking_until_a_rerun_passes(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    site.probes(RED)
    code, out, _ = deliver(capsys, 7)
    assert code == 1
    assert "step 3: 1 of 2 probes red" in out
    assert "  FAIL  services  web did not restart\n" in out
    assert "finish it with `yesmerge deliver 7`" in out
    assert '`yesmerge resolve 7 --reason "<why>"`' in out
    (row,) = delivery_rows(database)
    assert (row["stage"], json.loads(row["verification"])["probes"]) == (3, RED["probes"])
    let_the_owner_go(database)
    code, _, err = deliver(capsys, 8)
    assert code == 1
    assert "the delivery of #7 blocks at step 3" in err
    site.probes(GREEN)
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert "resumed delivery 1 of #7 at step 3" in out
    (again,) = delivery_rows(database)
    assert (again["stage"], again["deployed_at"]) == (4, row["deployed_at"])


class ReplacedError(Exception):
    """The stand-in for the exec of the installed release, which never returns."""


def test_a_deploy_that_migrates_the_database_hands_the_later_steps_to_the_installed_release(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deploy installs a release whose migration drops a column that this process's
    `Delivery` model still reads, as migration 21 did."""
    version = schema_version(database)

    def deploy_and_migrate(  # noqa: PLR0913 -- the signature of `run_step`
        step: Step,
        folder: Path,
        environment: Mapping[str, str] | None = None,
        pr: int | None = None,
        low_priority: bool = False,
    ) -> str:
        printed = commands.run_step(step, folder, environment=environment, pr=pr, low_priority=low_priority)
        if step.name == "deploy":
            database.execute("ALTER TABLE deliveries DROP COLUMN note")
            database.execute(f"PRAGMA user_version = {version + 1}")
        return printed

    execs: list[tuple[str, list[str]]] = []

    def replaced(path: str, arguments: list[str]) -> NoReturn:
        execs.append((path, arguments))
        raise ReplacedError

    monkeypatch.setattr(deliver_command, "run_step", deploy_and_migrate)
    monkeypatch.setattr(origin_command, "replace_this_process", replaced)
    capsys.readouterr()
    with pytest.raises(ReplacedError):
        main(["deliver", "7"])
    assert said(capsys.readouterr().out)[-1] == (
        f"step 2: deployed; the database moved from version {version} to {version + 1}, so the installed release "
        "runs the rest"
    )
    assert database.execute("SELECT stage, owner_pid, owner_started_at FROM deliveries").fetchall() == [(2, None, None)]
    assert execs == [(sys.executable, sys.orig_argv)]
    # The test's own code stands in for the installed release, whose models fit the migrated table.
    database.execute("ALTER TABLE deliveries ADD COLUMN note TEXT")
    database.execute(f"PRAGMA user_version = {version}")
    monkeypatch.setattr(deliver_command, "run_step", commands.run_step)
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert said(out)[0] == "resumed delivery 1 of #7 at step 2"
    assert said(out)[-1] == "step 4: every probe passed"


@pytest.mark.parametrize(
    ("printed", "error"),
    [
        ('{"outcomes": []}', "the verify command could not run: 1 validation error"),
        ("exit 2", "the verify command could not run: step verify"),
    ],
    ids=["another-shape", "another-exit"],
)
def test_a_verify_command_that_cannot_run_records_no_verification(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], printed: str, error: str
) -> None:
    if printed == "exit 2":
        (site.root / "verify.sh").write_text("exit 2\n")
    else:
        site.probes(printed)
    code, _, err = deliver(capsys, 7)
    assert code == 1
    assert err.startswith(f"yesmerge: {error}")
    (row,) = delivery_rows(database)
    assert (row["stage"], row["verification"]) == (3, None)


#: What the second read of the approval refuses, by the change made after the gate passed.
REFUSAL_AFTER_THE_GATE = {
    "hold": "the approval, read again right before the merge, refused #7: held since 2026-09-26",
    "demotion": "the approval, read again right before the merge, refused #7: no yes recorded for #7",
}


@pytest.mark.parametrize("change", REFUSAL_AFTER_THE_GATE)
def test_a_hold_or_a_demotion_after_the_gate_stops_the_merge(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    refusal = REFUSAL_AFTER_THE_GATE[change]

    def after_the_gate(*arguments: Any) -> Any:
        said_at = utc_text(NOW)
        if change == "hold":
            hold = {"decision": "hold", "said_at": said_at, "words": "", "said_in_session": "", "recorded_at": said_at}
            insert(database, "approvals", hold | {"work_item_id": 1})
        else:
            demotion = {
                "work_item_id": 1,
                "tier": "human",
                "cause": "list-item",
                "reason": "a migration",
                "at": said_at,
            }
            insert(database, "tier_changes", demotion)
        return write_migration_files(*arguments)

    monkeypatch.setattr("yesmerge.cli.deliver.write_migration_files", after_the_gate)
    before = site.origin_main()
    code, out, err = deliver(capsys, 7)
    assert code == 1
    assert "step 0: the gate passed" in out
    assert err.startswith(f"yesmerge: {refusal}")
    assert err.endswith("; the delivery closed at step 0\n")
    assert (site.hub.merged, site.origin_main()) == ([], before)
    (row,) = delivery_rows(database)
    assert (row["stage"], row["closed_at"] is not None, row["note"].startswith(refusal)) == (0, True, True)


def move_main_past_the_heads(site: Site) -> str:
    """Push a later commit to `main` of `origin`, so that no PR head contains `main` and the
    merge-result rerun runs. Returns the new commit of `main`."""
    git(site.author, "checkout", "--quiet", "--detach", "origin/main")
    (site.author / "later.txt").write_text("a later change\n")
    git(site.author, "add", ".")
    git(site.author, "commit", "--quiet", "--message", "later")
    git(site.author, "push", "--quiet", "origin", "HEAD:main")
    return site.origin_main()


def test_the_merge_result_rerun_runs_both_checks_on_the_merge_in_a_scratch_worktree(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    moved = move_main_past_the_heads(site)
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert f"the merge result of {site.hub.heads[7][:8]} and main {moved[:8]} passed" in out
    precommit, tests = (site.root / "checks.log").read_text().splitlines()
    for line, check in ((precommit, "precommit"), (tests, "tests")):
        assert line.startswith(f"{check} SKIP=lychee ")
        assert {"app", "later.txt", "ready-marker", "yesmerge.toml"} <= set(line.split()[2:])
    assert not (site.checkout / "ready-marker").exists()
    assert git(site.checkout, "worktree", "list").count("\n") == 0


def test_the_merge_result_rerun_runs_its_two_checks_at_low_os_priority(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name
    site: Site, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`run_step` holds the test of the priority itself. The setup step of the rerun is no check."""
    priorities: dict[str, bool] = {}

    def run_and_note(  # noqa: PLR0913 -- the signature of `run_step`
        step: Step,
        folder: Path,
        environment: Mapping[str, str] | None = None,
        pr: int | None = None,
        low_priority: bool = False,
        inherited_descriptors: Sequence[int] = (),
    ) -> str:
        priorities[step.name] = low_priority
        return commands.run_step(
            step,
            folder,
            environment=environment,
            pr=pr,
            low_priority=low_priority,
            inherited_descriptors=inherited_descriptors,
        )

    monkeypatch.setattr(deliver_command, "run_step", run_and_note)
    move_main_past_the_heads(site)
    code, _, _ = deliver(capsys, 7)
    assert code == 0
    assert {name: priorities[name] for name in ("ready", "precommit", "tests")} == {
        "ready": False,
        "precommit": True,
        "tests": True,
    }


def test_the_merge_result_rerun_waits_for_the_test_slot_that_an_evidence_run_holds(  # noqa: PLR0913 -- four fixtures, which pytest passes one by one
    site: Site, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """On 2026-12-16 a delivery's rerun and an evidence run ran their full suites at once, and the
    machine reached a load average of 139. The `tests` step alone inherits the slot's lock, so the
    slot stays held when `yesmerge deliver` is killed while the step runs."""
    move_main_past_the_heads(site)
    inherited: dict[str, bool] = {}

    def run_and_look(  # noqa: PLR0913 -- the signature of `run_step`, as `deliver` calls it
        step: Step,
        folder: Path,
        *,
        environment: Mapping[str, str] | None = None,
        pr: int | None = None,
        low_priority: bool = False,
        inherited_descriptors: Sequence[int] = (),
    ) -> str:
        inodes = [os.fstat(descriptor).st_ino for descriptor in inherited_descriptors]
        inherited[step.name] = bool(inodes) and inodes == [slot_lock_file().stat().st_ino]
        return commands.run_step(
            step,
            folder,
            environment=environment,
            pr=pr,
            low_priority=low_priority,
            inherited_descriptors=inherited_descriptors,
        )

    monkeypatch.setattr(deliver_command, "run_step", run_and_look)
    waits: list[float] = []
    with held_test_slot() as release:

        def evidence_run_ends(seconds: float) -> None:
            waits.append(seconds)
            release()

        monkeypatch.setattr(test_slots, "sleep", evidence_run_ends)
        code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert waits == [test_slots.SLOT_WAIT_SECONDS]
    assert "waits for a test slot, number 2 in the queue" in out
    assert {name: held for name, held in inherited.items() if name in {"precommit", "tests"}} == {
        "precommit": False,
        "tests": True,
    }
    assert site.hub.merged == [7]


def test_the_merge_result_of_a_documentation_only_pr_runs_no_checks(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    move_main_past_the_heads(site)
    site.hub.changed_files[7] = ["docs/guide.md"]
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert "#7 is documentation-only, 1 .md files under docs/, so the merge result runs no checks" in said(out)
    assert not (site.root / "checks.log").exists()
    assert site.hub.merged == [7]


def test_the_merge_result_of_a_pr_that_changes_only_a_tested_document_runs_both_checks(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    config = site.checkout / "yesmerge.toml"
    config.write_text(config.read_text().replace("[deliver]", 'tested_documents = ["docs/guide.md"]\n\n[deliver]'))
    move_main_past_the_heads(site)
    site.hub.changed_files[7] = ["docs/guide.md"]
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert "so the merge result runs no checks" not in said(out)
    assert [line.split()[0] for line in (site.root / "checks.log").read_text().splitlines()] == ["precommit", "tests"]
    assert site.hub.merged == [7]


@pytest.mark.parametrize("subcommand", ["prune", "remove"])
def test_a_failed_cleanup_of_the_scratch_worktree_records_warns_and_the_delivery_merges(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    subcommand: str,
) -> None:
    """A `git worktree remove` past its timeout closed a delivery whose checks passed."""
    move_main_past_the_heads(site)
    monkeypatch.setattr(origin_git, "run", timed_out_worktree_call(subcommand))
    code, out, err = deliver(capsys, 7)
    assert code == 0
    assert f"the next prune retries it: worktree {subcommand} {WORKTREE_CALL_TIMED_OUT}" in err
    assert "passed precommit and tests" in out
    assert site.hub.merged == [7]


def test_a_failed_merge_result_closes_the_row_and_names_the_check(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    record_evidence(database, 1, site.hub.heads[7])
    move_main_past_the_heads(site)
    (site.root / "fail-tests").touch()
    code, _, err = deliver(capsys, 7)
    assert code == 1
    assert err.startswith("yesmerge: the merge-result rerun refused #7: step tests (")
    assert "2 failed, 40 passed; the delivery closed at step 0" in err
    assert site.hub.merged == []
    (row,) = delivery_rows(database)
    assert (row["stage"], row["closed_at"] is not None) == (0, True)


def test_a_migration_applies_under_the_authorisation_and_a_stray_file_refuses_it(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    stray = site.checkout / "db" / "migrations" / "0003_stray.py"
    stray.write_text("")
    code, out, err = deliver(capsys, 8)
    assert code == 1
    assert "step 2: deployed" in out
    assert err.startswith(
        "yesmerge: the delivery of #8 does not authorise the production apply: migration files are changed or "
        "untracked in the primary checkout: db/migrations/0003_stray.py; it stays at step 2. Apply `ROOT="
    )
    assert "only on the human's approval. The guard warns on the command, so confirm the warning" in err
    assert not (site.root / "migrate.log").exists()
    stray.unlink()
    let_the_owner_go(database)
    code, out, _ = deliver(capsys, 8)
    assert code == 0
    assert f"step 3: applied {MIGRATION}" in out
    assert (site.root / "migrate.log").read_text() == "applied 0001_start.py 0002_widget.py \n"
    (row,) = delivery_rows(database)
    assert (row["stage"], json.loads(row["migration_files"])) == (4, [MIGRATION])


def test_a_hold_after_the_merge_stops_the_apply_of_a_resumed_delivery(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """The delivery stays at step 2 on a stray file. The human then holds the PR, and the resumed
    delivery reads the gate's check `approval` again before the apply."""
    stray = site.checkout / "db" / "migrations" / "0003_stray.py"
    stray.write_text("")
    assert deliver(capsys, 8)[0] == 1
    stray.unlink()
    let_the_owner_go(database)
    said_at = utc_text(NOW + timedelta(hours=1))
    hold = {"decision": "hold", "said_at": said_at, "words": "", "said_in_session": "", "recorded_at": said_at}
    insert(database, "approvals", hold | {"work_item_id": 2})
    code, _, err = deliver(capsys, 8)
    assert code == 1
    assert err.startswith(
        "yesmerge: the delivery of #8 does not authorise the production apply: the gate's check approval of #8 "
        "fails: held since "
    )
    assert not (site.root / "migrate.log").exists()


def test_a_tier_auto_pr_applies_its_migration_without_a_yes(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    database.execute("DELETE FROM approvals")
    promotion = {
        "work_item_id": 2,
        "tier": "auto",
        "cause": "misread-list",
        "reason": "one column",
        "at": utc_text(NOW),
    }
    insert(database, "tier_changes", promotion)
    measured = {"work_item_id": 2, "base_sha": site.origin_main(), "head_sha": site.hub.heads[8]}
    insert(database, "complexity_checkpoints", VALID_ROWS["complexity_checkpoints"] | measured | {"kind": "feature"})
    code, out, err = deliver(capsys, 8)
    assert (code, err) == (0, "")
    assert "tier auto needs no yes" in out
    assert f"step 3: applied {MIGRATION}" in out
    assert (site.root / "migrate.log").read_text() == "applied 0001_start.py 0002_widget.py \n"


def test_a_pr_merged_outside_the_gate_applies_its_migration(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    site.hub.merge("acme/widget", 8, site.hub.heads[8], 0)
    code, out, err = deliver(capsys, 8)
    assert (code, err) == (0, "")
    assert "#8 merged at" in out
    assert f"step 3: applied {MIGRATION}" in out
    assert (site.root / "migrate.log").read_text() == "applied 0001_start.py 0002_widget.py \n"
    (row,) = delivery_rows(database)
    assert (row["stage"], json.loads(row["migration_files"])) == (4, [MIGRATION])


def test_a_gate_refusal_prints_the_table_and_closes_the_row(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    database.execute("DELETE FROM approvals")
    code, out, err = deliver(capsys, 8)
    assert code == 1
    assert "approval              FAIL  no yes recorded for #8" in out
    assert out.splitlines()[-1].endswith("FAIL — not mergeable")
    note = (
        "the gate refused #8: approval: no yes recorded for #8; once the human says yes, record the words with "
        "`yesmerge approve 8 --quote '<their message>'`"
    )
    assert err == f"yesmerge: {note}; the delivery closed at step 0\n"
    (row,) = delivery_rows(database)
    assert (row["stage"], row["note"]) == (0, note)


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [("refused", (1, 0, True)), ("unreachable", (1, 0, False)), ("lost", (0, 4, False))],
    ids=["refused-and-not-merged", "github-unreachable", "merged-despite-the-error"],
)
def test_a_failed_merge_call_closes_the_row_only_when_github_says_nothing_merged(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    answer: MergeAnswer,
    outcome: tuple[int, int, bool],
) -> None:
    site.hub.merge_answer = answer
    code, _, err = deliver(capsys, 7)
    (row,) = delivery_rows(database)
    assert (code, row["stage"], row["closed_at"] is not None) == outcome
    if answer == "refused":
        assert row["note"] == f"GitHub refused the merge of #7: {MERGE_ERROR}"
    if answer == "unreachable":
        assert f"the merge call failed ({MERGE_ERROR}), and GitHub could not say whether #7 merged" in err


def test_a_merged_pr_resumes_without_the_gate_and_a_stranded_delivery_closes(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    head = site.hub.heads[8]
    stranded = {
        "work_item_id": 2,
        "evaluated_head": head,
        "stage": 0,
        "owner_pid": exited_pid(),
        "owner_started_at": utc_text(NOW),
    }
    insert(database, "deliveries", stranded)
    site.hub.merge("acme/widget", 7, site.hub.heads[7], 0)
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert "closed delivery 1 of #8: closed at the opening of a delivery of #7" in out
    assert "#7 merged at" in out
    assert "step 0: the gate passed" not in out
    rows = delivery_rows(database)
    assert [(row["id"], row["stage"], row["closed_at"] is not None) for row in rows] == [(1, 0, True), (2, 4, False)]


@pytest.mark.parametrize(
    ("line", "recorded"),
    [
        (
            CAUSED_LINE,
            (
                (5, "D", "failure-path"),
                "recorded the escape: introduced by #5, stage D, cause failure-path, review missed",
            ),
        ),
        ("Escape. None.", ((None, None, None), "recorded the escape: no merged PR caused the defect")),
    ],
    ids=["caused", "none"],
)
def test_the_merge_writes_the_row_of_the_escape_line_once(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    line: str,
    recorded: tuple[tuple[object, ...], str],
) -> None:
    columns, printed = recorded
    with_escape_line(site.hub, 7, line)
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    assert escape_rows(database) == [(1, *columns, None)]
    steps = said(out)
    assert steps[steps.index(f"step 1: merged #7 as {site.origin_main()[:8]}") + 1] == printed
    let_the_owner_go(database)
    code, out, _ = deliver(capsys, 7)
    assert (code, "resumed delivery 1 of #7 at step 4" in out) == (0, True)
    assert len(escape_rows(database)) == 1


def test_a_merge_without_an_escape_line_writes_no_row(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = deliver(capsys, 7)
    assert (code, escape_rows(database)) == (0, [])
    assert "recorded" not in out


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ("Escape. Introduced by PR 5. Cause no-test.", "`Escape. Introduced by PR 5. Cause no-test.` reads as neither"),
        (
            "Escape. Introduced by PR 7. Should have been caught by stage D. Review missed. Cause no-test.",
            "the line names the PR itself, and a PR cannot have caused the defect that the PR repairs",
        ),
    ],
    ids=["does-not-parse", "names-itself"],
)
def test_a_pr_merged_outside_the_gate_with_a_bad_line_prints_the_problem_and_writes_no_row(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], line: str, problem: str
) -> None:
    with_escape_line(site.hub, 7, line)
    site.hub.merge("acme/widget", 7, site.hub.heads[7], 0)
    code, out, _ = deliver(capsys, 7)
    assert code == 0
    steps = said(out)
    assert steps[1:3] == [
        f"#7 merged at {site.hub.heads[7][:8]} already, so no gate runs",
        f"step 1: merged #7 as {site.origin_main()[:8]}",
    ]
    assert steps[3].startswith(f"recorded no escape of #7: {problem}")
    assert escape_rows(database) == []
    assert delivery_rows(database)[0]["stage"] == 4


def test_a_delivery_that_restarts_after_the_merge_writes_the_row_from_the_body_github_returns_then(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    head = site.hub.heads[7]
    stage_0 = {"work_item_id": 1, "evaluated_head": head, "stage": 0, "owner_pid": exited_pid()}
    insert(database, "deliveries", stage_0 | {"owner_started_at": utc_text(NOW)})
    with_escape_line(site.hub, 7, "Escape. None.")
    site.hub.merge("acme/widget", 7, head, 0)
    with_escape_line(site.hub, 7, CAUSED_LINE.replace("failure-path", "weak-test"))
    code, out, _ = deliver(capsys, 7)
    assert (code, "resumed delivery 1 of #7 at step 0" in out) == (0, True)
    assert escape_rows(database) == [(1, 5, "D", "weak-test", None)]


def add_backlog_pr(site: Site, database: sqlite3.Connection, plan: str | None = None) -> None:
    """PR #9 on `backlog/31` at tier auto, which changes a text file, with the records of its head.
    With `plan`, the PR also adds the plan document `PLAN_PATH` with that text."""
    git(site.author, "checkout", "--quiet", "-b", "backlog/31", "origin/main")
    (site.author / "app").mkdir(exist_ok=True)
    (site.author / "app" / "backlog.txt").write_text("issue 31\n")
    if plan is not None:
        (site.author / PLAN_PATH).parent.mkdir(parents=True, exist_ok=True)
        (site.author / PLAN_PATH).write_text(plan)
        site.hub.file_statuses[PLAN_PATH] = ADDED_STATUS
    git(site.author, "add", ".")
    git(site.author, "commit", "--quiet", "--message", "issue 31")
    git(site.author, "push", "--quiet", "origin", "backlog/31")
    site.open_pull_request(9, "backlog/31", "auto")
    (project_id,) = database.execute("SELECT id FROM projects").fetchone()
    new = NewWorkItem(project_id=project_id, branch="backlog/31", intake=Intake(tier="auto", criterion="c"), at=NOW)
    item = add_work_item(database, new)
    assert item is not None
    set_pr_number(database, item, 9)
    record_evidence(database, item.id, site.hub.heads[9])


def file_issue_31(hub: FakeGithub, closed: IssueCloseReason | None, sub_issues: SubIssueCount) -> None:
    """Backlog issue 31, closed as `closed` or open when `closed` is None, with the sub-issues from 32 on
    that `sub_issues` counts, the first ones closed."""
    hub.issues[31] = ("issue 31", "")
    hub.labels[31] = ["backlog"]
    if closed is not None:
        hub.closed[31] = closed
    for index in range(sub_issues.total):
        add_sub_issue_of_31(hub, 32 + index, closed=index < sub_issues.closed)


def add_sub_issue_of_31(hub: FakeGithub, number: int, *, closed: bool) -> None:
    hub.issues[number] = (f"task {number}", "")
    hub.labels[number] = ["backlog"]
    hub.parents[number] = 31
    if closed:
        hub.closed[number] = "completed"


CLOSE_COMMENT = "Closed: #9 merged, and its deploy and probes passed."
#: A section "After the merge" with one command, and the comment that names the command on issue 31.
ONE_COMMAND = "\n\n## After the merge\n\nSet the repository:\n\n```bash\nset-it widget\n```\n"
COMMANDS_COMMENT = (
    "Merged in #9. Stays open until these commands run and the change is checked in production:\n\n"
    "```\nset-it widget\n```"
)
OPENED_AGAIN = "opened acme/widget#31 again, which the merge of #9 closed"


class BacklogDelivery(NamedTuple):
    """One delivery and what it does to issue 31. A close reason of None means the issue is open."""

    #: What the body of the PR gains, such as a line that closes issue 31 at the merge.
    body: str
    before: IssueCloseReason | None
    after: IssueCloseReason | None
    #: The lines that name issue 31 in the run that merges and fails at the deploy, and in the rerun.
    said: tuple[list[str], list[str]]
    comments: list[tuple[int, str]]
    sub_issues: SubIssueCount = NO_SUB_ISSUES
    pr: int = 9


CLOSED_AT_STEP_4 = ["closed acme/widget#31: #9 merged"]
BACKLOG_DELIVERIES = {
    "named-without-a-closing-word": BacklogDelivery(
        "\n\nIssue: #31", None, "completed", ([], CLOSED_AT_STEP_4), [(31, CLOSE_COMMENT)]
    ),
    "closed-by-the-merge": BacklogDelivery(
        "\n\nCloses #31", None, "completed", ([OPENED_AGAIN], CLOSED_AT_STEP_4), [(31, CLOSE_COMMENT)]
    ),
    "closed-by-the-merge-with-a-command": BacklogDelivery(
        f"\n\nCloses #31{ONE_COMMAND}", None, None, ([OPENED_AGAIN], []), [(31, COMMANDS_COMMENT)]
    ),
    "closed-by-hand-with-a-command": BacklogDelivery(ONE_COMMAND, "completed", "completed", ([], []), []),
    "closed-by-hand": BacklogDelivery("", "completed", "completed", ([], ["acme/widget#31 is closed already"]), []),
    "not-a-backlog-branch": BacklogDelivery(ONE_COMMAND, None, None, ([], []), [], pr=7),
    "with-an-open-sub-issue": BacklogDelivery(
        "",
        None,
        None,
        ([], ["left acme/widget#31 open: it has 1 open sub-issue of 2"]),
        [],
        SubIssueCount(total=2, closed=1),
    ),
    "whose-sub-issues-closed": BacklogDelivery(
        "", None, "completed", ([], CLOSED_AT_STEP_4), [(31, CLOSE_COMMENT)], SubIssueCount(total=2, closed=2)
    ),
}


@pytest.mark.parametrize("case", BACKLOG_DELIVERIES)
def test_the_issue_of_a_backlog_branch_stays_open_until_the_probes_pass_or_its_commands_ran(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    """PR #9 on `backlog/31` or PR #7 on `feature` merges. The deploy fails once, so the rerun resumes
    after the merge and passes the probes. A second rerun posts no second comment."""
    expected = BACKLOG_DELIVERIES[case]
    add_backlog_pr(site, database)
    file_issue_31(site.hub, expected.before, expected.sub_issues)
    site.hub.bodies[expected.pr] += expected.body
    (site.root / "deploy.sh").write_text("exit 1\n")
    code, out, _ = deliver(capsys, expected.pr)
    assert (code, issue_31_lines(out)) == (1, expected.said[0])
    assert site.hub.closed.get(31) == expected.before
    list_the_posted_comments(site.hub)
    (site.root / "deploy.sh").write_text(SCRIPTS["deploy.sh"])
    let_the_owner_go(database)
    code, out, err = deliver(capsys, expected.pr)
    assert (code, err, issue_31_lines(out)) == (0, "", expected.said[1])
    assert (site.hub.comments, site.hub.closed.get(31)) == (expected.comments, expected.after)
    let_the_owner_go(database)
    assert deliver(capsys, expected.pr)[0] == 0
    assert (site.hub.comments, site.hub.closed.get(31)) == (expected.comments, expected.after)


def issue_31_lines(out: str) -> list[str]:
    return [line for line in said(out) if "acme/widget#31" in line]


def leave_the_issues_open(pr: int) -> None:
    """In place of GitHub's close at the merge, for a test that closes issue 31 later."""


def close_issue_31_by_the_merge(hub: FakeGithub) -> None:
    hub.closed[31] = "completed"
    hub.closers[31] = 9


def test_the_run_that_merges_waits_for_the_close_of_the_issue_by_github(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub closes issue 31 during the second wait after the merge. The deploy fails, and issue 31 is
    open again before the deploy."""
    add_backlog_pr(site, database)
    file_issue_31(site.hub, None, NO_SUB_ISSUES)
    site.hub.bodies[9] += "\n\nCloses #31"
    monkeypatch.setattr(site.hub, "close_the_referenced_issues", leave_the_issues_open)
    waits: list[float] = []
    clock = [0.0]

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        clock[0] += seconds
        if len(waits) == 2:
            close_issue_31_by_the_merge(site.hub)

    # Only the module's own `time`, because the wait for a child process calls `time.sleep` too.
    monkeypatch.setattr(deliver_command, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    (site.root / "deploy.sh").write_text("exit 1\n")
    code, out, _ = deliver(capsys, 9)
    assert (code, issue_31_lines(out), waits) == (1, [OPENED_AGAIN], [1.0, 1.0])
    assert site.hub.closed == {}


def test_a_close_by_github_after_the_wait_is_opened_again_before_the_verify_command(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub closes issue 31 only while the deploy runs, after the wait ended. A probe is red, so the
    delivery stops at step 3 with issue 31 open."""
    add_backlog_pr(site, database)
    file_issue_31(site.hub, None, NO_SUB_ISSUES)
    site.hub.bodies[9] += "\n\nCloses #31"
    monkeypatch.setattr(site.hub, "close_the_referenced_issues", leave_the_issues_open)
    monkeypatch.setattr(deliver_command, "MERGE_CLOSE_WAIT_SECONDS", 0.0)

    def run_step(step: Step, *arguments: Any, **options: Any) -> str:
        if step.name == "deploy":
            close_issue_31_by_the_merge(site.hub)
        return commands.run_step(step, *arguments, **options)

    monkeypatch.setattr(deliver_command, "run_step", run_step)
    site.probes(RED)
    code, out, _ = deliver(capsys, 9)
    assert (code, issue_31_lines(out)) == (1, [OPENED_AGAIN])
    assert (site.hub.closed, delivery_rows(database)[0]["stage"]) == ({}, 3)


class KilledError(Exception):
    """The `yesmerge deliver` process dies."""


def test_a_delivery_killed_after_the_merge_opens_the_issue_again_on_the_rerun(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process dies after the merge closed issue 31, while it opens the issue again, so the row stays
    at step 0."""
    add_backlog_pr(site, database)
    file_issue_31(site.hub, None, NO_SUB_ISSUES)
    site.hub.bodies[9] += "\n\nCloses #31"

    def killed(repo: str, number: int, timeout: float) -> None:
        raise KilledError

    monkeypatch.setattr(github, "reopen_issue", killed)
    with pytest.raises(KilledError):
        main(["deliver", "9"])
    assert (site.hub.merged, delivery_rows(database)[0]["stage"]) == ([9], 0)
    monkeypatch.setattr(github, "reopen_issue", site.hub.reopen_issue)
    let_the_owner_go(database)
    code, out, _ = deliver(capsys, 9)
    assert (code, "resumed delivery 1 of #9 at step 0" in out) == (0, True)
    assert issue_31_lines(out) == [OPENED_AGAIN, *CLOSED_AT_STEP_4]


@pytest.mark.parametrize(
    ("body", "failing", "notes"),
    [
        (
            "",
            "close_issue",
            ["could not close acme/widget#31 after the delivery of #9: `gh close_issue` exited 1: HTTP 502; run "
            "`gh issue close 31 --repo acme/widget --reason completed`"],
        ),
        (
            "\n\nCloses #31",
            "reopen_issue",
            ["could not keep acme/widget#31 open after the merge of #9: `gh reopen_issue` exited 1: HTTP 502; run "
            "`gh issue reopen 31 --repo acme/widget`"] * 2,
        ),
        (
            ONE_COMMAND,
            "add_comment",
            ['could not name the commands of "After the merge" of #9 on acme/widget#31: `gh add_comment` exited 1: '
            'HTTP 502; run `gh issue comment 31 --repo acme/widget --body "Merged in #9. Stays open until its commands '
            'run."`'] * 2,
        ),
        (
            "\n\nCloses #31",
            "named_item_state",
            ["could not read acme/widget#31 after the merge of #9: `gh named_item_state` exited 1: HTTP 502; run "
            "`gh issue view 31 --repo acme/widget`"],
        ),
    ],
    ids=["close", "reopen", "comment", "wait"],
)  # fmt: skip
def test_a_failed_call_about_the_backlog_issue_prints_a_note_and_the_delivery_goes_on(  # noqa: PLR0913 -- pytest gives each fixture and each value of a case by its parameter name
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    body: str,
    failing: str,
    notes: list[str],
) -> None:
    add_backlog_pr(site, database)
    file_issue_31(site.hub, None, NO_SUB_ISSUES)
    site.hub.bodies[9] += body
    site.hub.failing.add(failing)
    code, _, err = deliver(capsys, 9)
    assert (code, err.splitlines()) == (0, notes)
    assert delivery_rows(database)[0]["stage"] == 4


def test_the_merge_files_the_plans_first_and_a_failed_filing_stops_at_step_0(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The filing of PR #9 fails once after the merge, so the row stays at step 0 and issue 31 stays
    open. The rerun files the plan, and issue 31 stays open with its new sub-issues."""
    add_backlog_pr(site, database)
    file_issue_31(site.hub, None, NO_SUB_ISSUES)
    filings: list[PlanFiling] = []

    def fails(filing: PlanFiling) -> list[str]:
        filings.append(filing)
        raise YesMergeError("`gh api` exited 1: HTTP 502")

    def files(filing: PlanFiling) -> list[str]:
        filings.append(filing)
        for number in (32, 33):
            add_sub_issue_of_31(site.hub, number, closed=False)
        return ["filed the plan widget under #31: T1 #32, T2 #33"]

    monkeypatch.setattr(deliver_command, "file_the_plans", fails)
    code, _, err = deliver(capsys, 9)
    assert (code, err.splitlines()[-1]) == (1, "run `yesmerge deliver 9` again to file the rest")
    assert (site.hub.merged, delivery_rows(database)[0]["stage"], site.hub.closed) == ([9], 0, {})
    monkeypatch.setattr(deliver_command, "file_the_plans", files)
    let_the_owner_go(database)
    code, out, _ = deliver(capsys, 9)
    steps = said(out)
    assert "filed the plan widget under #31: T1 #32, T2 #33" in steps
    assert (code, issue_31_lines(out)) == (0, ["left acme/widget#31 open: it has 2 open sub-issues of 2"])
    assert site.hub.closed == {}
    expected = PlanFiling(
        repo="acme/widget",
        timeout=filings[0].timeout,
        checkout=site.checkout,
        plans_dir=Path("docs/plans"),
        specs_dir=Path("docs/specs"),
        pr=9,
        head=site.hub.heads[9],
        branch="backlog/31",
        files=tuple(site.hub.files("acme/widget", 9, 0)),
    )
    assert filings == [expected, expected]


#: The plan document that `add_backlog_pr` adds, and its short manifest of one task.
PLAN_PATH = "docs/plans/2026-12-18-widget-plan.md"
ONE_TASK_PLAN = """# Plan — widget

## Tasks

```yaml
name: widget
tasks:
  - id: T1
    title: Build the widget
    start_after: []
```
"""


def test_the_merge_reopens_the_backlog_issue_that_it_closed_and_files_the_plan_under_it(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """The line `Closes #31` of the body of PR #9 closes issue 31 at the merge, as #3092 closed #3089
    on 2026-12-18. The filing opens issue 31 again, files the task under it, and the close step
    leaves issue 31 open."""
    add_backlog_pr(site, database, ONE_TASK_PLAN)
    file_issue_31(site.hub, None, NO_SUB_ISSUES)
    site.hub.bodies[9] += "\n\nCloses #31"
    code, out, err = deliver(capsys, 9)
    assert (code, err) == (0, "")
    assert "filed the plan widget under #31: T1 #32" in said(out)
    assert issue_31_lines(out) == ["left acme/widget#31 open: it has 1 open sub-issue of 1"]
    assert (site.hub.closed, site.hub.parents[32]) == ({}, 31)
    assert site.hub.comments == [
        (
            31,
            "Reopened: the merge of #9 closed this issue, which takes the tasks of its plan, and closes at its last sub-issue.",
        )
    ]


@pytest.mark.usefixtures("database")
def test_deliver_refuses_outside_the_primary_checkout(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    git(site.checkout, "worktree", "add", "--quiet", str(site.root / "linked"))
    monkeypatch.chdir(site.root / "linked")
    code, _, err = deliver(capsys, 7)
    assert (code, err) == (1, f"yesmerge: yesmerge deliver runs only in the primary checkout {site.checkout}\n")


#: The refusal of a delivery whose branch the runner's worker holds in a turn.
IN_A_TURN = "feature is held by session worker-7, which is in a turn on the branch; leave the delivery to that session"
#: The refusal of a delivery whose branch a runner's claim holds while its worker starts.
STARTING = "feature is held by a runner claim that no session has taken yet, whose worker starts"


@pytest.mark.parametrize(
    "case",
    [
        ("in a turn", IN_A_TURN),
        ("starting", STARTING),
        ("late", IN_A_TURN),
        ("at rest", None),
        ("rests during the wait", None),
        ("this session", None),
        ("gone", None),
    ],
    ids=[
        "a-worker-in-a-turn",
        "a-worker-that-starts",
        "a-late-worker-in-a-turn",
        "a-worker-at-rest",
        "a-worker-that-rests-during-the-wait",
        "the-caller-s-own",
        "a-gone-session",
    ],
)
def test_deliver_leaves_the_pr_to_another_session_in_a_turn_on_its_branch(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_claude: FakeClaude,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, str | None],
) -> None:
    """The runner holds the lease of `feature`, the branch of #7. Its worker is in a turn, starts,
    appeared in the session list only after its launch stopped waiting for it, rests, ends its turn
    during the wait of the command, runs `yesmerge deliver` itself, or is gone from the session list.
    A worker in a turn that does not rest passes the wait, which the test cuts to one read."""
    holder, refusal = case
    starting = holder == "starting"
    session = None if holder in ("starting", "late") else "worker-7"
    at = datetime.now(UTC) if starting else NOW
    claim(database, Claim(project_id=1, branch="feature", session_id=session, acquired_by="runner", at=at))
    worktree = Path("/nonexistent/feature-worktree")
    if holder == "late":
        (checkout,) = database.execute("SELECT primary_checkout FROM projects").fetchone()
        worktree = Path(checkout).parent / "feature-worktree"
        git(Path(checkout), "worktree", "add", "--quiet", "-b", "feature", str(worktree), "origin/feature")
    if holder in ("in a turn", "late", "at rest", "rests during the wait", "this session"):
        fake_claude.list_session("worker-7", "background", os.getpid(), "work0007", ("feature", worktree.resolve()))
    if holder == "at rest":
        fake_claude.end_the_turn("worker-7")
    waits: list[float] = []

    def rest_during_the_wait(seconds: float) -> None:
        waits.append(seconds)
        fake_claude.end_the_turn("worker-7")

    if holder == "rests during the wait":
        # Replace only the `time` of the deliver module, so that a sleep elsewhere in the process, such
        # as the poll of `subprocess.Popen.wait`, stays real and is no wait of the command.
        clock = SimpleNamespace(monotonic=time.monotonic, sleep=rest_during_the_wait)
        monkeypatch.setattr(deliver_command, "time", clock)
    else:
        monkeypatch.setattr(deliver_command, "HOLDER_REST_WAIT_SECONDS", 0.0)
    monkeypatch.setenv(CALLER_SESSION_VARIABLE, "worker-7" if holder == "this session" else "approving-session")
    code, _, err = deliver(capsys, 7)
    assert len(waits) == (1 if holder == "rests during the wait" else 0)
    if refusal is None:
        assert (code, err) == (0, "")
        return
    assert code == 1
    assert refusal in err
    assert delivery_rows(database) == []


@pytest.mark.usefixtures("database")
def test_deliver_refuses_a_pr_without_a_work_item(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    site.hub.add(99, "gone", "OPEN")
    code, _, err = deliver(capsys, 99)
    assert code == 1
    assert "no work item carries PR #99" in err


def list_the_posted_comments(hub: FakeGithub) -> None:
    """Put each comment that a command posted into its conversation, as GitHub lists the comment on the
    next read."""
    for index, (number, body) in enumerate(hub.comments):
        posted = Comment(id=index, url=COMMENT_URL, body=body, author="msoikis", author_role="OWNER", created_at=NOW)
        hub.conversation.setdefault(number, []).append(posted)


@pytest.mark.parametrize(
    ("merged_ago", "comments"),
    [(timedelta(hours=1), 1), (timedelta(minutes=1), 0)],
    ids=["stuck", "not-stuck"],
)
def test_a_refusal_by_a_stuck_delivery_posts_one_comment_on_its_pr(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], merged_ago: timedelta, comments: int
) -> None:
    """The delivery of #8 blocks, merged `merged_ago` before now, and its owner has exited."""
    started = processes.start_time(os.getpid(), 5.0)
    assert started is not None
    row = {
        "work_item_id": 2,
        "evaluated_head": site.hub.heads[8],
        "stage": 3,
        "merge_sha": "f" * 40,
        "merged_at": utc_text(datetime.now(UTC) - merged_ago),
        "verification": json.dumps({"measured_at": None, "probes": RED["probes"]}),
        "owner_pid": exited_pid(),
        "owner_started_at": utc_text(started),
        "migration_files": "[]",
    }
    insert(database, "deliveries", row)
    code, _, _ = deliver(capsys, 7)
    assert code == 1
    list_the_posted_comments(site.hub)
    code, _, _ = deliver(capsys, 7)
    assert code == 1
    assert len(site.hub.comments) == comments
    if comments:
        ((number, body),) = site.hub.comments
        assert number == 8
        assert body.startswith(
            "<!-- yesmerge-stuck-delivery: 1 -->\n**The delivery of this PR blocks the next merge.** It merged at "
        )
        assert "longer than the 3m its commands take. The delivery of #7 waits for it" in body
        assert "Its state: its probes came back red: services: web did not restart. To end the block, finish it" in body


def test_a_refusal_by_the_pr_s_own_stuck_delivery_posts_no_comment(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """The stuck delivery of #7 blocks while its owner, this test's own process, lives."""
    started = processes.start_time(os.getpid(), 5.0)
    assert started is not None
    row = {
        "work_item_id": 1,
        "evaluated_head": site.hub.heads[7],
        "stage": 3,
        "merge_sha": "f" * 40,
        "merged_at": utc_text(datetime.now(UTC) - timedelta(hours=1)),
        "verification": json.dumps({"measured_at": None, "probes": RED["probes"]}),
        "owner_pid": os.getpid(),
        "owner_started_at": utc_text(started),
        "migration_files": "[]",
    }
    insert(database, "deliveries", row)
    code, _, err = deliver(capsys, 7)
    assert (code, site.hub.comments) == (1, [])
    assert "the delivery of #7 runs in process" in err
