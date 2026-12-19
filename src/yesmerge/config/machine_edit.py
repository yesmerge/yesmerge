"""One change of one key in the text of the machine config, which keeps the comments and every other
line of the file, and the keys whose change needs the human's yes. `yesmerge config set` writes the
changed text."""

import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import cast

import tomlkit
from pydantic import ValidationError
from tomlkit.exceptions import ParseError
from tomlkit.items import Item

from yesmerge.config import MachineConfig
from yesmerge.models import YesMergeError, refused_file


def key_parts(key: str) -> tuple[str, ...]:
    """The parts of a dotted TOML key, such as `usage` and `weeks_kept` of `usage.weeks_kept`. A part
    with a character that TOML refuses in a bare key stands in quotes, such as
    `health.issue_repos."acme/widget"`."""
    refusal = YesMergeError(
        f'{key} is no dotted TOML key; put a part such as acme/widget in quotes: health.issue_repos."acme/widget"'
    )
    try:
        value: object = tomllib.loads(f"{key} = 0")
    except tomllib.TOMLDecodeError:
        raise refusal from None
    parts: list[str] = []
    while isinstance(value, dict):
        table = cast(dict[str, object], value)
        if len(table) != 1:
            raise refusal
        [(part, value)] = table.items()
        parts.append(part)
    return tuple(parts)


def toml_value(text: str) -> Item:
    """The TOML value that `text` spells, such as a number or an array, or else `text` as a string, so
    that the caller writes `advisory` without the quotes of TOML."""
    try:
        return tomlkit.value(text)
    except ParseError:
        return tomlkit.string(text)


def text_with_value(text: str, parts: Sequence[str], value: Item) -> str:
    """The TOML `text` with `value` at the key of `parts`, and with each table of the key that the text
    lacks."""
    document = tomlkit.parse(text)
    table = cast(dict[str, object], document)
    for index, part in enumerate(parts[:-1], start=1):
        if part not in table:
            table[part] = tomlkit.table()
        child = table[part]
        if not isinstance(child, dict):
            raise YesMergeError(
                f"{'.'.join(parts[:index])} holds a value and no table, so it has no key {parts[index]}"
            )
        table = cast(dict[str, object], child)
    table[parts[-1]] = value
    return tomlkit.dumps(document)


def value_text(text: str, parts: Sequence[str]) -> str:
    """The value at the key of `parts` as the TOML `text` spells it, or `not set`."""
    value: object = tomlkit.parse(text)
    for part in parts:
        if not isinstance(value, dict) or part not in value:
            return "not set"
        value = cast(dict[str, object], value)[part]
    return cast(Item, value).as_string().strip()


def machine_config_of(path: Path, text: str) -> MachineConfig:
    """The machine config that the TOML `text` gives as the content of `path`. A refused value raises
    `YesMergeError` with the file and the dotted key of the value."""
    try:
        return MachineConfig.model_validate(tomllib.loads(text))
    except ValidationError as error:
        raise refused_file(path, error) from error


def changed_guarded_keys(before: MachineConfig, after: MachineConfig) -> list[str]:
    """Each key that decides whose word counts as the human's, what waits for the human's yes or how
    strict the guard is, and whose value differs between the two configs. The comparison of the values
    finds also a change through the table of the key, such as `usage = {…}`."""
    values = {
        "guard_mode": (before.guard_mode, after.guard_mode),
        "human_github_login": (before.human_github_login, after.human_github_login),
        "human_github_login_since": (before.human_github_login_since, after.human_github_login_since),
        "tiers.human": (before.tiers.human, after.tiers.human),
        # The guard refuses a write of the file that this key names.
        "usage.worker_environment_file": (before.usage.worker_environment_file, after.usage.worker_environment_file),
    }
    return [key for key, (old, new) in values.items() if old != new]
