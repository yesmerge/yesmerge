"""The private text that a public repository must not hold: the names of the names file and the home
folder.

The names file, by default `~/.config/yesmerge/private-names.txt`, holds the private names, such as
the names of private projects and the maintainer's mail address, one per line. A line that starts
with `#` is a comment. The file stays outside the repository, because the repository is public.
Without the file, the terms hold only the home folder, as on the machine of a contributor who has no
private names. The home folder counts also in the form of the folder names of Claude Code, such as
`-Users-alex`.

The leak check of `scripts/leak_check.py` and the export of `scripts/export.py` refuse such text in a
commit. The GitHub origin masks such text in each text that it writes to a public repository. The
guard's rule `public-text` warns on an agent's `gh` call that posts such text to a public repository.
The health source `public-texts` scans the texts of a public repository once a day for such text.

A secret, such as a token, gets no mask before a post: the GitHub origin and the guard's rule
`public-text` refuse a text for a public repository that holds the form of a kind of `SECRET_KINDS`,
or the value of one of this machine's own secrets. Only the daily scan, which finds a text after its
post, writes `SECRET_MASK` in place of a secret."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from yesmerge.config import CLAUDE_TOKEN_VARIABLE, load_machine_config
from yesmerge.config.agents_account import AGENTS_TOKEN_VARIABLE
from yesmerge.config.files import dotenv_values
from yesmerge.models.notices import NTFY_TOPIC_VARIABLE, SLACK_CHANNEL_VARIABLES

#: The file of the private names, one per line. A line that starts with `#` is a comment.
NAMES_FILE = Path.home() / ".config" / "yesmerge" / "private-names.txt"
#: The first character of a comment line, and the empty first character of a blank line.
COMMENT_OR_BLANK = ("#", "")
#: The text that stands in place of a private name.
MASK = "<private>"
#: The text that stands in a public text in place of the home folder, so that each path below the
#: home folder still names its place.
HOME_MASK = "~"
#: The text that the daily scan writes in place of a secret. The braces keep it visible, because a page
#: of GitHub hides a word in angle brackets as an HTML tag.
SECRET_MASK = "{secret}"


@dataclass(frozen=True)
class LeakTerm:
    """A text that the repository must not publish, and how a report names it."""

    label: str
    text: str


def private_names(names_file: Path) -> list[LeakTerm]:
    """The private names of `names_file`, or no name when the file does not exist."""
    if not names_file.is_file():
        return []
    lines = enumerate((line.strip() for line in names_file.read_text(encoding="utf-8").splitlines()), start=1)
    return [
        LeakTerm(f"name {number} of the names file", line) for number, line in lines if line[:1] not in COMMENT_OR_BLANK
    ]


def home_terms(home: Path) -> list[LeakTerm]:
    """The home folder, and the home folder in the form of the folder names of Claude Code."""
    home_text = home.as_posix()
    return [LeakTerm("the home folder", home_text), LeakTerm("the home folder", home_text.replace("/", "-"))]


def machine_terms() -> list[LeakTerm]:
    """The names of `NAMES_FILE` and the home folder of this machine."""
    return [*private_names(NAMES_FILE), *home_terms(Path.home())]


def found_terms(text: str, terms: Sequence[LeakTerm]) -> list[LeakTerm]:
    """The terms that `text` holds, in any case."""
    folded = text.casefold()
    return [term for term in terms if term.text.casefold() in folded]


def found_labels(texts: Sequence[str], terms: Sequence[LeakTerm]) -> tuple[str, ...]:
    """The label of each term that one of `texts` holds, each once, so that a report names no term."""
    return tuple(dict.fromkeys(term.label for text in texts for term in found_terms(text, terms)))


def masked(text: str, terms: Sequence[LeakTerm]) -> str:
    """`text` with `MASK` in place of each term, so that a report can name the place of a leak. A term
    that only case folding finds, such as `STRASSE` for `Straße`, masks the whole text."""
    for term in terms:
        text = re.sub(re.escape(term.text), MASK, text, flags=re.IGNORECASE)
    return MASK if found_terms(text, terms) else text


def public_text(text: str) -> str:
    """`text` with `HOME_MASK` in place of the home folder, and with the mask of `masked` in place of
    each other term of `machine_terms`."""
    home = re.sub(re.escape(Path.home().as_posix()), HOME_MASK, text, flags=re.IGNORECASE)
    return masked(home, machine_terms())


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
    SecretKind("a GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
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
#: the sign-in token of Claude Code and the token of the agents' own GitHub account.
WORKER_SECRET_VARIABLES = (CLAUDE_TOKEN_VARIABLE, AGENTS_TOKEN_VARIABLE)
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
