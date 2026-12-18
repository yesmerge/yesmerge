"""The guard's verdict on one tool call, the facts a rule judges against, and the order of verdicts."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from yesmerge.models import FrozenModel
from yesmerge.models.guard import Decision, GuardMode, GuardSection

GUARD_STATE_RULE = "guard-state"
OWNER_ROLE_RULE = "owner-role"
LEASE_HELD_RULE = "lease-held"
_STRENGTH: dict[Decision, int] = {"allow": 0, "warn": 1, "refuse": 2}


class Verdict(FrozenModel):
    """The guard's answer to one call. Every verdict but a plain allow names its rule, and the
    guard logs every verdict that names one."""

    decision: Decision
    rule: str = ""
    #: The fact: what the call would do.
    reason: str = ""
    #: What goes wrong because of the fact.
    consequence: str = ""
    #: The usual route in place of the call.
    route: str = ""
    #: The rules of the other warnings on the same call, beside `rule`, on a warning that `strongest` chose.
    also_warned: tuple[str, ...] = ()

    def rank(self) -> tuple[int, bool]:
        """Refuse beats warn and warn beats allow. Among allows a named rule wins, so that the log
        records it."""
        return _STRENGTH[self.decision], bool(self.rule)

    def warned_rules(self) -> tuple[str, ...]:
        """The names of the rules that warned on the call, its own rule first."""
        return self.rule, *self.also_warned


ALLOW = Verdict(decision="allow")


def strongest(verdicts: Iterable[Verdict | None]) -> Verdict | None:
    """The strongest verdict, the first of equals, or None without one. A warning that wins carries
    the rules of the other warnings, since one confirmation covers every warning of the call."""
    present = [verdict for verdict in verdicts if verdict is not None]
    best = max(present, key=Verdict.rank, default=None)  # max keeps the first of equals
    if best is None or best.decision != "warn":
        return best
    return _naming_every_warned_rule(best, present)


def _naming_every_warned_rule(best: Verdict, verdicts: list[Verdict]) -> Verdict:
    """`best` with the rules of the other warnings, each once, in call order."""
    rules = dict.fromkeys(rule for verdict in verdicts if verdict.decision == "warn" for rule in verdict.warned_rules())
    return best.model_copy(update={"also_warned": tuple(rule for rule in rules if rule != best.rule)})


def refuses(verdict: Verdict, mode: GuardMode) -> bool:
    """Whether the guard refuses the call: a refusal refuses in both modes, and a warning in blocking
    mode only."""
    return verdict.decision == "refuse" or (verdict.decision == "warn" and mode == "blocking")


class RuleText(FrozenModel):
    """What the text of a warning or a refusal says."""

    #: What the call would do.
    fact: str
    #: What goes wrong because of the fact.
    consequence: str
    #: The usual route in place of the call.
    route: str


def refuse(rule: str, text: RuleText) -> Verdict:
    """A refusal, which no session lifts, so only the human runs the command."""
    return Verdict(decision="refuse", rule=rule, reason=text.fact, consequence=text.consequence, route=text.route)


def warn(rule: str, text: RuleText) -> Verdict:
    return Verdict(decision="warn", rule=rule, reason=text.fact, consequence=text.consequence, route=text.route)


class GitFacts(Protocol):
    """The git facts of the checkout that a call runs in. A rule asks for a fact only when it needs
    it, so the reader may run git on the first question and remember the answer."""

    def top_folder(self) -> Path: ...

    def branch(self) -> str | None:
        """None on a detached head."""
        ...

    def push_target(self) -> str | None:
        """The branch that a bare `git push` updates, or None without one."""
        ...

    def default_branch(self) -> str: ...

    def checkout_at(self, folder: Path) -> GitFacts | None:
        """The git facts of the checkout that holds `folder`, or None when `folder` lies in no
        checkout of a registered project."""
        ...


def _no_tool_repository() -> str:
    return ""


def _not_from_index() -> bool:
    return False


def _tool_files_not_held() -> bool:
    return False


def _never_private(_repository: str, _folder: Path) -> bool:
    return False


@dataclass(frozen=True)
class GuardContext:
    """What the rules judge a call against, beside the call itself."""

    rules: GuardSection
    #: The folder the command runs in. A `cd` in the command moves it for the parts after the `cd`.
    cwd: Path
    primary_checkout: Path
    git: GitFacts
    #: The environment the session inherited.
    environment: Mapping[str, str]
    #: The file that `[usage] worker_environment_file` of the machine config names. Only the rule
    #: `guard-state` asks for it.
    worker_environment_file: Path
    #: The repository the installed tool came from, such as `https://github.com/msoikis/devcycle`, or
    #: empty when its install recorded none. Only the rule `tool-install` asks for it.
    tool_repository: Callable[[], str] = _no_tool_repository
    #: Whether the installed tool came from a package index, such as PyPI. Only the rule
    #: `tool-install` asks for it.
    tool_from_index: Callable[[], bool] = _not_from_index
    #: Whether a process of YesMerge other than the guard may hold the files of the installed tool, so
    #: that uv cannot remove them, as on native Windows while a job or a review round runs. Only the
    #: rule `tool-install` asks for it.
    tool_files_held: Callable[[], bool] = _tool_files_not_held
    #: Whether a GitHub repository is private, read in a folder, where `{owner}/{repo}` names the
    #: repository of the folder's checkout. Only the rule `public-text` asks for it.
    repository_is_private: Callable[[str, Path], bool] = _never_private

    def effective(self, name: str, assignments: Mapping[str, str]) -> str | None:
        """An inline assignment wins over the inherited environment."""
        return assignments.get(name, self.environment.get(name))
