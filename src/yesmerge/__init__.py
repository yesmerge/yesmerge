"""yesmerge, the development-cycle tool. The package reads its metadata only when asked, because the
guard hook imports the package on every tool call."""


def tool_version() -> str:
    """The version of the installed tool, from its metadata."""
    from importlib.metadata import version  # noqa: PLC0415 -- the guard imports the package on every tool call

    from yesmerge.names import TOOL_NAME  # noqa: PLC0415 -- the same reason

    return version(TOOL_NAME)
