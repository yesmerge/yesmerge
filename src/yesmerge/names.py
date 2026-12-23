"""The name of the tool, from which each place builds the names of its command, its folders, its
files and its variables."""

TOOL_NAME = "yesmerge"
#: The marketplace of YesMerge's own repository, and its one plugin, as `claude plugin` names them.
MARKETPLACE = TOOL_NAME
PLUGIN_ID = f"{TOOL_NAME}@{MARKETPLACE}"
#: The branch of YesMerge's repository at the newest release, which the guide, the manual and the
#: marketplace of `yesmerge project add` follow.
RELEASE_BRANCH = "release"
