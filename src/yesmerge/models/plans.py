"""A plan document's short manifest, as the plan reader reads it."""

from pydantic import ConfigDict, NonNegativeInt, PositiveInt

from yesmerge.models import FrozenModel


class ShortTask(FrozenModel):
    """One task of a short manifest, which the filing of `yesmerge deliver` files as a sub-issue. A
    field the model does not name is refused."""

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    start_after: tuple[str, ...] = ()
    #: The task's build in net source lines, tests excluded. None when the plan gives none.
    forecast: NonNegativeInt | None = None
    #: The files that the task changes, which the Where line of its sub-issue names. Empty when the
    #: plan names none.
    where: tuple[str, ...] = ()


class ShortPlan(FrozenModel):
    """A short manifest: a plan whose tasks carry no branch. A field the model does not name is refused."""

    model_config = ConfigDict(extra="forbid")

    #: The document's path as the reader was given it.
    path: str
    name: str
    #: The open issue that takes the plan's sub-issues. None names the default parent of the filing.
    parent: PositiveInt | None = None
    #: The tasks in the order that `start_after` allows, as the plan reader orders them.
    tasks: tuple[ShortTask, ...]
