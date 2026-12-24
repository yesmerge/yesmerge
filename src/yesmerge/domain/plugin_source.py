"""The source of the marketplace `yesmerge` that serves the plugin of one version of the program: the
release tag of the version in the home repository. A tag never moves, so neither auto-update nor
**Update marketplace** of `/plugin` fetches a plugin of another release."""

import re

from yesmerge.models import YesMergeError

#: A version of a release, such as `0.1220.1`, which the tag `v0.1220.1` names.
RELEASE_VERSION = re.compile(r"\d+\.\d+\.\d+")


def release_key(version: str) -> tuple[int, ...]:
    """The numbers of the release `version`, such as `(0, 1220, 1)`, by which releases sort. A version
    that is no release, such as `0.1244.1.dev3+g1a2b3c4`, raises `YesMergeError`."""
    if not RELEASE_VERSION.fullmatch(version):
        raise YesMergeError(f"{version!r} is no release version X.Y.Z")
    return tuple(int(number) for number in version.split("."))


def pinned_source(home_repository: str, version: str) -> str:
    """`<home_repository>#v<version>` for a release `version`. Any other version, such as
    `0.1244.1.dev3+g1a2b3c4` of a program built from a checkout, has no tag, so its source is the home
    repository at its default branch."""
    return f"{home_repository}#v{version}" if RELEASE_VERSION.fullmatch(version) else home_repository
