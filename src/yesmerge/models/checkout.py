"""The primary checkout as the authorisation of a production migration apply reads it.
A model of its own, so the git origin that reads it loads no delivery model."""

from yesmerge.models import FrozenModel


class CheckoutState(FrozenModel):
    """The primary checkout as the authorisation of a migration apply reads it."""

    #: None on a detached head.
    branch: str | None
    head: str
    #: The commit of `origin/<default branch>` as the checkout last fetched it.
    origin_head: str
    #: The files that the migration glob matches and that differ from `HEAD` or are untracked.
    changed_migrations: tuple[str, ...]
    #: The files of the delivery's `migration_files` that the checkout does not hold.
    missing_migrations: tuple[str, ...]
