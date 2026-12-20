"""Write the plugin of one release into the folder that Anthropic's plugin directory reads.

The release workflow `.github/workflows/release.yml` runs
`python3 scripts/directory_plugin.py <tag vX.Y.Z> <folder>` after the upload to PyPI, and pushes the
folder as the branch `plugin-directory`. The directory follows that branch, so a directory user gets
the plugin of the newest release on PyPI.

The folder gets `plugin/` with the version of the tag in its manifest, `LICENSE` and `NOTICE`. The
manifest on the default branch holds no version, because Claude Code updates a plugin with a version
only when the version changes, and a plugin without one at each new commit. The folder gets no other
file of the repository, because the directory refuses a repository whose `.gitattributes` rewrites
file contents. The script needs only the standard library, because the workflow runs it without an
install."""

import json
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

REPOSITORY = Path(__file__).parents[1]
#: The folder of the plugin, in the repository and in the written folder.
PLUGIN = "plugin"
#: The manifest of the plugin, below the folder of the plugin.
MANIFEST = Path(".claude-plugin") / "plugin.json"
#: The files of the repository that a copy of the plugin carries under its license.
LICENSE_FILES = ("LICENSE", "NOTICE")


def write_directory_plugin(version: str, folder: Path) -> None:
    """Write the plugin at `version` into `folder`, in place of the plugin of an earlier release. A folder
    with a newer release stays as it is, so that the directory keeps the newest one. That outcome is
    normal when an older release runs last, so the script prints a notice of GitHub Actions and passes."""
    manifest = folder / PLUGIN / MANIFEST
    if manifest.exists():
        held = json.loads(manifest.read_text(encoding="utf-8"))["version"]
        if _version_key(held) > _version_key(version):
            print(f"::notice::{folder} holds the plugin of {held}, which is newer than {version}; it stays")
            return
        shutil.rmtree(folder / PLUGIN)
    shutil.copytree(REPOSITORY / PLUGIN, folder / PLUGIN)
    for name in LICENSE_FILES:
        shutil.copy(REPOSITORY / name, folder / name)
    fields = json.loads(manifest.read_text(encoding="utf-8")) | {"version": version}
    manifest.write_text(json.dumps(fields, indent=2) + "\n", encoding="utf-8", newline="\n")


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def main(arguments: Sequence[str]) -> int:
    match arguments:
        case [tag, folder]:
            write_directory_plugin(tag.removeprefix("v"), Path(folder))
            return 0
        case _:
            raise SystemExit("usage: directory_plugin.py <tag vX.Y.Z> <folder>")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
