"""The source of the marketplace `yesmerge` that serves the plugin of one version of the program: the
release tag of the version in the home repository. A tag never moves, so neither auto-update nor
**Update marketplace** of `/plugin` fetches a plugin of another release."""

import re

#: A version of a release, such as `0.1220.1`, which the tag `v0.1220.1` names.
RELEASE_VERSION = re.compile(r"\d+\.\d+\.\d+")


def pinned_source(home_repository: str, version: str) -> str:
    """`<home_repository>#v<version>` for a release `version`. Any other version, such as
    `0.1244.1.dev3+g1a2b3c4` of a program built from a checkout, has no tag, so its source is the home
    repository at its default branch."""
    return f"{home_repository}#v{version}" if RELEASE_VERSION.fullmatch(version) else home_repository
