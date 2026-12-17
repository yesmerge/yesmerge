"""The row of `launch_notes`: why the runner did not start a branch."""

from typing import Literal

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel

LaunchNoteKind = Literal["throttled", "failed", "capped"]


class LaunchNote(FrozenModel):
    """A launch the runner refused, or one that failed, for a branch that may have no work item yet."""

    project_id: int
    branch: str
    kind: LaunchNoteKind
    reason: str
    since: AwareDatetime
