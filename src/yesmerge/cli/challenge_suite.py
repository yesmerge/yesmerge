"""`yesmerge challenge suite`: the behavior regression suite. Each case of the suite file names an
instruction document, a task and rules. The command runs the pairs of `yesmerge challenge rule
--base` on each case, in the order of the file, and prints one line per case at the end. A case whose
document is the same at the base commit starts no session."""

from pathlib import Path

from yesmerge.cli.challenge_rule import RuleOutcome, RuleRequest, rule_outcome
from yesmerge.config import load_machine_config
from yesmerge.config.files import load_toml_model
from yesmerge.domain.rule_test import base_line, is_regression
from yesmerge.models import FrozenModel
from yesmerge.origins import git

#: The suite file, relative to the top folder of the checkout.
SUITE_FILE = Path("tests/rule_suite.toml")


class SuiteCase(FrozenModel):
    """One case of the suite: its name, and the document and the task, relative to the top folder,
    and the rules of one test."""

    name: str
    document: Path
    task: Path
    rules: list[str]


class Suite(FrozenModel):
    """The suite file: its cases, in the order in which they run."""

    cases: list[SuiteCase]


def read_suite(top: Path) -> Suite:
    """The suite file of the checkout whose top folder is `top`."""
    return load_toml_model(top / SUITE_FILE, Suite)


def challenge_suite(base: str) -> int:
    """Run each case of the suite against `base`, and print the result line of each case. Stop at the
    first case that exits 1, when the pacing rule refused a batch or a session or the judge failed
    twice. Exit 1 after that stop, and when a case followed the rules worse than at `base` in more
    pairs than better."""
    timeout = load_machine_config().call_timeout_seconds
    top = git.top_folder(Path.cwd(), timeout)
    base = git.commit_of(top, base, timeout)
    results: list[tuple[SuiteCase, RuleOutcome]] = []
    for number, case in enumerate(read_suite(top).cases, start=1):
        print(f"## case {number}: {case.name}")
        outcome = rule_outcome(
            RuleRequest(
                document=top / case.document,
                rules=tuple(case.rules),
                task=top / case.task,
                pairs=None,
                plain=False,
                base=base,
            )
        )
        if outcome.exit_status != 0:
            print(f"the suite stops at case {number}")
            return outcome.exit_status
        results.append((case, outcome))
    print("## the suite")
    for case, outcome in results:
        print(
            f"- {case.name}: {'the document is the same' if outcome.same_document else base_line(outcome.effects, base)}"
        )
    regressions = [case.name for case, outcome in results if is_regression(outcome.effects)]
    print(f"cases that follow the rules worse than at {base}: {', '.join(regressions) or 'none'}")
    return 1 if regressions else 0
