"""The private text that a public repository must not hold: the names of the names file and the home
folder.

The names file, by default `~/.config/yesmerge/private-names.txt`, holds the private names, such as
the names of private projects and the maintainer's mail address, one per line. A line that starts
with `#` is a comment. A line that starts with `!` names an allowed text, a public text that holds a
private name, such as the public login `alexdoe` that holds the private name `doe`. A name stays
whole in each allowed text that holds it, and counts everywhere else. The file stays outside the
repository, because the repository is public. Without the file, the terms hold only the home folder,
as on the machine of a contributor who has no private names. The home folder counts also in the
form of the folder names of Claude Code, such as `-Users-alex`.

The leak check of `scripts/leak_check.py` refuses such text in a commit. The GitHub origin rewrites
such text in each text that it writes to a public repository. It writes `~` in place of the home
folder, and an alias in place of each private name, such as `{private-3f9a1c2e}`. The alias is a hash
of the name under the key of the alias key file, which stands beside the names file. So a name keeps
its alias when the lines of the names file change, and a reader without the key cannot test a guessed
name. `yesmerge comments` puts the names back. The guard's rule `public-text` warns on an agent's
`gh` call that posts such text to a public repository. The health source `public-texts` scans the
texts of a public repository once a day for such text.

A secret, such as a token, gets no mask before a post: the GitHub origin and the guard's rule
`public-text` refuse a text for a public repository that holds the form of a kind of `SECRET_KINDS`,
or the value of one of this machine's own secrets. Only the daily scan, which finds a text after its
post, writes `SECRET_MASK` in place of a secret."""

import contextlib
import hashlib
import hmac
import os
import re
import secrets
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from yesmerge.config import CLAUDE_TOKEN_VARIABLE, load_machine_config
from yesmerge.config.files import dotenv_values
from yesmerge.config.github_apps import GH_TOKEN_VARIABLES
from yesmerge.models import YesMergeError
from yesmerge.models.notices import NTFY_TOPIC_VARIABLE, SLACK_CHANNEL_VARIABLES

#: The file of the private names, one per line. A line that starts with `#` is a comment.
NAMES_FILE = Path.home() / ".config" / "yesmerge" / "private-names.txt"
#: The first character of a comment line, and the empty first character of a blank line.
COMMENT_OR_BLANK = ("#", "")
#: The first character of a line of the names file that names an allowed text.
ALLOWED_PREFIX = "!"
#: The name of the file with the key of the aliases, in the folder of the names file. The first use of
#: an alias writes the file. A new key gives each name a new alias, and an old alias then stays unread.
ALIAS_KEY_FILE_NAME = "private-names.key"
ALIAS_KEY_BYTES = 32
#: The number of hex digits of an alias.
ALIAS_DIGITS = 8
#: The text that stands in place of a private name in the report of a leak, and in place of a whole
#: text that holds a term that only case folding finds.
MASK = "{private}"
#: Each alias of a private name in a public text, in the form that `_name_alias` writes. The braces stay
#: visible on a page of GitHub, which hides `<private>` as an HTML tag and can read `[private]` as a link.
NAME_ALIAS_PATTERN = re.compile(rf"{{private-[0-9a-f]{{{ALIAS_DIGITS}}}}}")
#: The text that stands in a public text in place of the home folder, so that each path below the
#: home folder still names its place.
HOME_MASK = "~"
#: The text that stands in a public text in place of the last folder of the home folder, in the form of
#: the folder names of Claude Code, such as `-Users-{user}` for `-Users-alex`.
HOME_OWNER_ALIAS = "{user}"
#: The text that the daily scan writes in place of a secret. The braces keep it visible, because a page
#: of GitHub hides a word in angle brackets as an HTML tag.
SECRET_MASK = "{secret}"


@dataclass(frozen=True)
class LeakTerm:
    """A text that the repository must not publish, how a report names it, and the text that stands in
    its place in a public text. The text counts nowhere inside one of its allowed texts."""

    label: str
    text: str
    alias: str = MASK
    allowed: tuple[str, ...] = ()


def private_names(names_file: Path) -> list[LeakTerm]:
    """The private names of `names_file`, each with the allowed texts of the file that hold it, or no
    name when the file does not exist."""
    if not names_file.is_file():
        return []
    lines = list(enumerate((line.strip() for line in names_file.read_text(encoding="utf-8").splitlines()), start=1))
    allowed = [line.removeprefix(ALLOWED_PREFIX) for _, line in lines if line.startswith(ALLOWED_PREFIX)]
    return [
        LeakTerm(
            f"name {number} of the names file",
            line,
            allowed=tuple(text for text in allowed if line.casefold() in text.casefold()),
        )
        for number, line in lines
        if line[:1] not in (*COMMENT_OR_BLANK, ALLOWED_PREFIX)
    ]


def home_terms(home: Path) -> list[LeakTerm]:
    """The home folder, and the home folder in the form of the folder names of Claude Code."""
    owner_alias = (home.parent / HOME_OWNER_ALIAS).as_posix()
    return [
        LeakTerm("the home folder", home.as_posix(), HOME_MASK),
        LeakTerm("the home folder", home.as_posix().replace("/", "-"), owner_alias.replace("/", "-")),
    ]


def machine_terms() -> list[LeakTerm]:
    """The names of `NAMES_FILE` and the home folder of this machine. A name has no alias of its own
    before `with_name_aliases`, so that a text without a name needs no key."""
    return [*private_names(NAMES_FILE), *home_terms(Path.home())]


def with_name_aliases(terms: Sequence[LeakTerm]) -> list[LeakTerm]:
    """`terms`, each private name with its own alias under the key of the alias key file. Without a
    name in `terms`, the key file is neither read nor written."""
    return [replace(term, alias=_name_alias(term.text)) if term.alias == MASK else term for term in terms]


def _name_alias(name: str) -> str:
    """The alias of `name`, the same for each case of its letters."""
    key = _alias_key(NAMES_FILE.with_name(ALIAS_KEY_FILE_NAME))
    digest = hmac.new(key, name.casefold().encode(), hashlib.sha256).hexdigest()
    return f"{{private-{digest[:ALIAS_DIGITS]}}}"


def _alias_key(key_file: Path) -> bytes:
    """The key of `key_file`, which the first call writes. The key reaches its path by a hard link of a
    complete file, which fails when another process was first, so that every process reads one key."""
    if not key_file.exists():
        with tempfile.TemporaryDirectory(dir=key_file.parent) as folder:
            draft = Path(folder) / key_file.name
            draft.touch(mode=0o600)
            draft.write_text(secrets.token_hex(ALIAS_KEY_BYTES), encoding="utf-8")
            # Another process can write the key first, and the read below then takes that key.
            with contextlib.suppress(FileExistsError):
                os.link(draft, key_file)
    text = key_file.read_text(encoding="utf-8").strip()
    if re.fullmatch(rf"[0-9a-f]{{{2 * ALIAS_KEY_BYTES}}}", text) is None:
        raise YesMergeError(
            f"{key_file} does not hold {2 * ALIAS_KEY_BYTES} hex digits, so no alias of a private name can be "
            "computed. Restore the file, or delete it to get a new key, which gives each name a new alias"
        )
    return bytes.fromhex(text)


def found_terms(text: str, terms: Sequence[LeakTerm]) -> list[LeakTerm]:
    """The terms that `text` holds, in any case, outside the allowed texts of each term."""
    folded = text.casefold()
    return [term for term in terms if term.text.casefold() in _without_allowed(folded, term)]


def _without_allowed(folded: str, term: LeakTerm) -> str:
    """`folded`, a case-folded text, with a line break in place of each allowed text of `term`. The
    longer allowed text goes first, so that a shorter one inside it leaves it whole."""
    for allowed in sorted(term.allowed, key=len, reverse=True):
        folded = folded.replace(allowed.casefold(), "\n")
    return folded


def found_labels(texts: Sequence[str], terms: Sequence[LeakTerm]) -> tuple[str, ...]:
    """The label of each term that one of `texts` holds, each once, so that a report names no term."""
    return tuple(dict.fromkeys(term.label for text in texts for term in found_terms(text, terms)))


def masked(text: str, terms: Sequence[LeakTerm]) -> str:
    """`text` with `MASK` in place of each term, so that a report can name the place of a leak."""
    return _with_aliases(text, [replace(term, alias=MASK) for term in terms])


def public_text(text: str) -> str:
    """`text` with the alias of each term of `machine_terms` in place of the term."""
    return _with_aliases(text, with_name_aliases(found_terms(text, machine_terms())))


def with_private_names(text: str) -> str:
    """`text` with each private name in place of its alias. An alias of no name of `NAMES_FILE` stays,
    such as the alias of a name that the human removed from the file."""
    if NAME_ALIAS_PATTERN.search(text) is None:
        return text
    names = {name.alias: name.text for name in with_name_aliases(private_names(NAMES_FILE))}
    return NAME_ALIAS_PATTERN.sub(lambda alias: names.get(alias.group(), alias.group()), text)


def _with_aliases(text: str, terms: Sequence[LeakTerm]) -> str:
    """`text` with the alias of each term in place of the term, in any case. One pass replaces every
    term, so that no term is replaced inside an alias, such as the name `ada` in `{private-ada01c2e}`.
    Of two terms at one place, the longer one counts. An allowed text of a term stays as it is. A term
    that `found_terms` still finds after the replacement gives `MASK` in place of the whole text. Such
    a term is one that only case folding finds, such as `STRASSE` for `Straße`, or one inside the
    allowed text of another term."""
    if not terms:
        return text
    aliases: dict[str, str | None] = {allowed: None for term in terms for allowed in term.allowed}
    aliases.update({term.text: term.alias for term in terms})
    longest_first = sorted(aliases.items(), key=lambda part: len(part[0]), reverse=True)
    pattern = re.compile("|".join(f"({re.escape(part)})" for part, _ in longest_first), re.IGNORECASE)

    def alias(match: re.Match[str]) -> str | None:
        return longest_first[(match.lastindex or 0) - 1][1]

    if found_terms(pattern.sub(lambda match: "\n" if alias(match) else match.group(), text), terms):
        return MASK
    return pattern.sub(lambda match: alias(match) or match.group(), text)


@dataclass(frozen=True)
class SecretKind:
    """A kind of secret, such as a GitHub token, and the pattern of its value. A public text gets no
    mask of a secret, because no report needs the value of a secret: the GitHub origin refuses the
    text."""

    label: str
    pattern: re.Pattern[str]


#: Each kind of secret that a text for a public repository must not hold. Each pattern needs the
#: length of a real value, so that a text that names only the form, such as `ghp_…`, passes.
SECRET_KINDS = (
    # The new format of an App's token, which GitHub gives since 2026-04-27, is `ghs_<app id>_` and three
    # parts joined by dots.
    SecretKind(
        "a GitHub token",
        re.compile(
            r"\b(?:ghs_[0-9]+_[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})",
            re.ASCII,
        ),
    ),
    SecretKind("an API key that starts with sk-", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    SecretKind("a Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    SecretKind("a Slack webhook", re.compile(r"hooks\.slack\.com/services/T\w+/B\w+/[\w-]{8,}")),
    SecretKind("an AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    # The match runs to the key's END line, or to the end of a text without one, so that a replacement
    # leaves no part of the key.
    SecretKind(
        "a private key",
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:\s|\\+[rn])+[A-Za-z0-9+/=]{40,}"
            r"[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
        ),
    ),
    # The header as a line of HTTP, and as a key of a printed dictionary or of JSON.
    SecretKind(
        "the value of an Authorization header",
        re.compile(r"""\bAuthorization["']?\s*[:=]\s*["']?(?:Bearer|token|Basic)\s+[\w.~+/=-]{8,}""", re.IGNORECASE),
    ),
)


#: The variables of the machine config's `[usage] worker_environment_file` whose values are secrets:
#: the sign-in token of Claude Code, and a GitHub token that the file still holds, such as the token
#: of the earlier agents' account, which no process gets any more.
WORKER_SECRET_VARIABLES = (CLAUDE_TOKEN_VARIABLE, *GH_TOKEN_VARIABLES)
#: The variables of the machine config's `[notices] environment_file`: the webhook of each Slack
#: channel and the URL of the ntfy topic.
NOTICE_SECRET_VARIABLES = (*dict.fromkeys(SLACK_CHANNEL_VARIABLES.values()), NTFY_TOPIC_VARIABLE)


def machine_secrets() -> list[LeakTerm]:
    """The value of each secret of this machine: each variable of `WORKER_SECRET_VARIABLES` in the
    worker environment file, and each variable of `NOTICE_SECRET_VARIABLES` in the notices file. The
    label names the variable, never the value. A missing file and an empty value give no term."""
    machine = load_machine_config()
    return [
        *_secret_values(machine.usage.worker_environment_file, WORKER_SECRET_VARIABLES),
        *_secret_values(machine.notices.environment_file, NOTICE_SECRET_VARIABLES),
    ]


def _secret_values(env_file: Path, variables: Sequence[str]) -> list[LeakTerm]:
    """The value of each of `variables` that the dotenv file sets to a text that is not empty."""
    values = dotenv_values(env_file) if env_file.is_file() else {}
    return [LeakTerm(f"the value of {variable}", values[variable]) for variable in variables if values.get(variable)]


def found_secrets(texts: Sequence[str]) -> tuple[str, ...]:
    """The label of each kind of `SECRET_KINDS` whose form one of `texts` holds, then the label of each
    secret of `machine_secrets` whose value one of `texts` holds, in any format around the value."""
    kinds = tuple(kind.label for kind in SECRET_KINDS if any(kind.pattern.search(text) for text in texts))
    return kinds + found_labels(texts, machine_secrets())


def without_secrets(text: str) -> str:
    """`text` with `SECRET_MASK` in place of each secret that `found_secrets` finds. A secret that only
    case folding finds replaces the whole text."""
    for secret in machine_secrets():
        text = re.sub(re.escape(secret.text), SECRET_MASK, text, flags=re.IGNORECASE)
    for kind in SECRET_KINDS:
        text = kind.pattern.sub(SECRET_MASK, text)
    return SECRET_MASK if found_secrets([text]) else text
