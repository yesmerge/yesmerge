"""The user settings file and the global config file of Claude Code that a session of this process's
environment reads. The module imports only the standard library, because the `MessageDisplay` hook
reads the user settings file on every streamed batch of a message."""

import os
from collections.abc import Mapping
from pathlib import Path

#: The variable that moves the config folder of Claude Code, and so its user settings file, away from
#: `~/.claude`.
CLAUDE_CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"


def session_user_settings(default: Path, environment: Mapping[str, str] = os.environ) -> Path:
    """`settings.json` of the folder that `CLAUDE_CONFIG_DIR` of `environment` names, or `default`
    without the variable."""
    config_folder = environment.get(CLAUDE_CONFIG_VARIABLE)
    return Path(config_folder) / "settings.json" if config_folder else default


def session_global_config(default: Path, environment: Mapping[str, str] = os.environ) -> Path:
    """The file of the name of `default`, such as `.claude.json`, in the folder that `CLAUDE_CONFIG_DIR` of
    `environment` names, or `default` without the variable."""
    config_folder = environment.get(CLAUDE_CONFIG_VARIABLE)
    return Path(config_folder) / default.name if config_folder else default
