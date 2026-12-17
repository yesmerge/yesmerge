"""The types of a TOML config file's tables and values. `yesmerge.config.files` reads the file."""

from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, ConfigDict, StringConstraints

from yesmerge.models import FrozenModel

#: A path a config file may write with `~` for the home folder.
ExpandedPath = Annotated[Path, AfterValidator(Path.expanduser)]
#: A shell command or a name, never blank.
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ConfigTable(FrozenModel):
    """A table of a config file. A key the table does not define is refused."""

    model_config = ConfigDict(extra="forbid")
