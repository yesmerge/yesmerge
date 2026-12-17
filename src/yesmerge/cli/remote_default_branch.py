"""The board's read of a checkout's default branch from its `origin` remote, kept in the process for
the board's age, as `cached` keeps the board's GitHub answers. The dashboard builds its views every
half minute, and each read asks the network. A merge decision never reads through here."""

import threading
import time
from datetime import timedelta
from pathlib import Path

from yesmerge.origins import git
from yesmerge.project import ProjectSection

_lock = threading.Lock()
#: When each checkout's default branch was asked, with the answer, by the checkout.
_answers: dict[Path, tuple[float, str]] = {}


def default_branch(section: ProjectSection, checkout: Path, timeout: float, max_age: timedelta) -> str:  # noqa: PLR0913
    """The default branch that `[project]` names, or else the one that git names for `origin`, asked
    again once the kept answer is `max_age` old. A failed read keeps nothing."""
    if section.default_branch:
        return section.default_branch
    with _lock:
        kept = _answers.get(checkout)
    if kept is not None and time.monotonic() - kept[0] < max_age.total_seconds():
        return kept[1]
    asked = time.monotonic()
    answer = git.default_branch(checkout, timeout)
    with _lock:
        _answers[checkout] = (asked, answer)
    return answer
