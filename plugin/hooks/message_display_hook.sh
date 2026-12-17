#!/bin/sh
# The `MessageDisplay` hook of the user settings file and of a project's settings file. Both files run
# `sh "$HOME/.local/share/yesmerge/hooks/message_display_hook.sh"`, the copy that
# `yesmerge standards install` writes, so Claude Code runs one hook for the two equal entries.
# `yesmerge hook message-display` prints the time, as its module `yesmerge.hooks.message_display`
# says.
exec "$HOME/.local/bin/yesmerge" hook message-display
