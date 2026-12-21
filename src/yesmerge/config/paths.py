"""The paths outside YesMerge's own folders that the tool and its guard both name. Each path has its one
definition here, so that the guard's state paths and the tool's own paths cannot drift apart."""

from pathlib import Path

#: The one folder from which launchd loads a user's jobs at login.
LAUNCH_AGENTS = Path.home() / "Library" / "LaunchAgents"
#: The folder from which systemd loads a user's own units.
SYSTEMD_USER_UNITS = Path.home() / ".config" / "systemd" / "user"
#: The folder in which systemd keeps the stamp of each user timer with `Persistent=true`.
SYSTEMD_USER_TIMER_STAMPS = Path.home() / ".local" / "share" / "systemd" / "timers"
#: The Claude Code user settings file, below a home folder.
USER_SETTINGS_BELOW_HOME = Path(".claude") / "settings.json"
#: The Claude Code user settings file of this user.
USER_SETTINGS = Path.home() / USER_SETTINGS_BELOW_HOME
#: The global config file of Claude Code of this user, which records the trust of each folder.
CLAUDE_GLOBAL_CONFIG = Path.home() / ".claude.json"
#: The folder of the Claude Code transcripts, one subfolder per folder that a session worked in.
TRANSCRIPTS = Path.home() / ".claude" / "projects"
#: The name of the folder, below the folder of the machine config, that holds the key and the token of each
#: GitHub App that this machine registered.
GITHUB_APPS_FOLDER_NAME = "github-apps"
