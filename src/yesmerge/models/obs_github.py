"""The row of `obs_github`: one cached GitHub answer."""

from pydantic import AwareDatetime, JsonValue

from yesmerge.models import FrozenModel


class GithubObservation(FrozenModel):
    """What `origins.github` returned for one kind and key of one project, and when."""

    project_id: int
    #: The `name` of a `CachedKind` of `services/github_cache.py`.
    kind: str
    key: str
    payload: JsonValue
    observed_at: AwareDatetime
