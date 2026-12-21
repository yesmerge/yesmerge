"""Reading a config file: a TOML file into a model, such as the machine config and a project's
`yesmerge.toml`, and a dotenv file of `KEY=value` lines, such as the file that `[attention]` names
for the Slack webhook and the files that `[usage] worker_environment_file` and `[runner] environment_file` name for the workers."""

import codecs
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from yesmerge.models import YesMergeError, refused_file

#: The type of Pydantic's refusal of a key that a `ConfigTable` does not define.
_UNKNOWN_KEY = "extra_forbidden"
#: The quotes that may hold the value of a dotenv line.
QUOTES = ('"', "'")
#: The start of an inline comment in an unquoted dotenv value: a `#` after a space or a tab.
INLINE_COMMENT = re.compile(r"\s#")
#: The byte order marks that start a UTF-16 file, such as a file that `>` of Windows PowerShell 5.1 wrote.
_UTF16_MARKS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def load_toml_model[Model: BaseModel](path: Path, model: type[Model]) -> Model:
    """The model of the TOML file at `path`. A file that is not TOML raises `YesMergeError` naming
    the file. A value the model refuses raises `YesMergeError` naming the file and the dotted key
    of each refused value, such as `setup.steps.0.timeout`."""
    return _validated(path, model, _parsed(path))


def load_toml_model_without_unknown_keys[Model: BaseModel](path: Path, model: type[Model]) -> tuple[Model, list[str]]:
    """The model of the TOML file at `path` without the keys that the model does not define, and the
    dotted key of each such key, such as `tiers.auto_daily_cap`. A file that `load_toml_model`
    refuses for any other value raises the same `YesMergeError`."""
    values = _parsed(path)
    try:
        return model.model_validate(values), []
    except ValidationError as error:
        problems = error.errors()
        if any(problem["type"] != _UNKNOWN_KEY for problem in problems):
            raise refused_file(path, error) from error
    for problem in problems:
        *parents, key = problem["loc"]
        table: Any = values
        for parent in parents:
            table = table[parent]
        del table[key]
    unknown_keys = [".".join(map(str, problem["loc"])) for problem in problems]
    return _validated(path, model, values), unknown_keys


def _parsed(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise YesMergeError(f"{path} is not valid TOML: {error}") from error


def _validated[Model: BaseModel](path: Path, model: type[Model], values: dict[str, Any]) -> Model:
    try:
        return model.model_validate(values)
    except ValidationError as error:
        raise refused_file(path, error) from error


def dotenv_values(path: Path) -> dict[str, str]:
    """The values that the file sets. A line may start with `export ` and quote its value. A line
    that starts with `#` sets nothing. The names stand in the order of their last lines. A missing
    file raises `OSError`, and a file that `dotenv_text` cannot decode raises `YesMergeError`."""
    return dotenv_text_values(dotenv_text(path))


def dotenv_text_values(text: str) -> dict[str, str]:
    """The values that `text`, the text of a dotenv file, sets, as `dotenv_values` reads them."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        name = dotenv_name(line)
        if name is not None:
            values.pop(name, None)
            values[name] = dotenv_value(line.strip().partition("=")[2])
    return values


def dotenv_name(line: str) -> str | None:
    """The name that the dotenv line `line` sets, or None for a line that sets nothing, such as a
    comment."""
    name, equals, _ = line.strip().removeprefix("export ").partition("=")
    return name.strip() if equals and not name.startswith("#") else None


def dotenv_text_or_empty(path: Path) -> str:
    """The text of the dotenv file, as `dotenv_text` reads it, or an empty text when the file does
    not exist."""
    return dotenv_text(path) if path.exists() else ""


def dotenv_text_with(text: str, values: Mapping[str, str | None]) -> str:
    """`text`, the text of a dotenv file, without each line that sets a name of `values`, and with one
    line `<name>=<value>` at the end for each name whose value is not None. A None value so removes
    the name. Every other line stays."""
    kept = [line for line in text.splitlines() if dotenv_name(line) not in values]
    added = [f"{name}={value}" for name, value in values.items() if value is not None]
    return "".join(f"{line}\n" for line in [*kept, *added])


def dotenv_text(path: Path) -> str:
    """The text of the dotenv file without its byte order mark. The file is UTF-16 when it starts with
    a mark of `_UTF16_MARKS`, and else UTF-8. A file that does not decode raises `YesMergeError` that
    names the file and the repair, and quotes no byte of the file, because the file holds secrets. A
    NUL character shows a wrong decoding too, such as of a UTF-8 file to which `>>` of Windows
    PowerShell 5.1 added a line in UTF-16."""
    content = path.read_bytes()
    encoding = "utf-16" if content.startswith(_UTF16_MARKS) else "utf-8-sig"
    refusal = f"{path} is neither UTF-8 nor UTF-16 with a byte order mark; write the file again as UTF-8"
    try:
        text = content.decode(encoding)
    except UnicodeDecodeError as error:
        raise YesMergeError(refusal) from error
    if "\0" in text:
        raise YesMergeError(refusal)
    return text


def first_dotenv_value(env_file: Path, variables: Sequence[str]) -> str | None:
    """The value of the first of `variables` that the dotenv file sets. None when the file is
    missing or sets none of them."""
    if not env_file.is_file():
        return None
    values = dotenv_values(env_file)
    return next((values[name] for name in variables if values.get(name)), None)


def dotenv_value(text_after_equals: str) -> str:
    """The value of the text after `=`. The text ends before its first `#` that follows a space or
    a tab, unless one matching pair of quotes holds the whole text. A value inside one matching
    pair of quotes loses the pair and keeps every other character."""
    value = text_after_equals.strip()
    if not _is_quoted_dotenv_value(value):
        value = INLINE_COMMENT.split(text_after_equals, maxsplit=1)[0].strip()
    return value[1:-1] if _is_quoted_dotenv_value(value) else value


def _is_quoted_dotenv_value(value: str) -> bool:
    """Whether one matching pair of quotes holds the whole dotenv value."""
    return value[:1] in QUOTES and value[1:].endswith(value[0])
