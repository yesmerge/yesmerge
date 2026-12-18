"""`yesmerge health public-texts --since <time>`, a `command` source of the `[health]` section of
YesMerge's own `yesmerge.toml`. The health monitor runs the command with `--replace` on every pass, in
the project's primary checkout, with the time of the source's last line. A day after that line, the
command reads whether the repository of the current folder is public. In a public repository, it reads
each issue, PR, conversation comment and review comment of a trusted author that changed since that
line, and every review summary of a changed PR by a trusted author. It looks in each title and body for the terms of `machine_terms`, a private
name or the home folder, and for the secrets of `found_secrets`, such as a token.

With `--replace`, the command writes the masks of `config.private_text` in place of each term and each
secret on GitHub, and logs each such text to the log of `store.masked_github_texts`. GitHub still shows
the earlier revision to every reader, and only its page deletes a revision: its API has no call for it.
Without `--replace`, as in a scan of the whole history that a person starts, the command changes nothing.

The command prints one line for each term label and each kind of secret that it finds, never with
the term or the secret. The message holds the repository, the label, the count and what the health
review's worker investigates. The text of the line starts with the place of each text. A private name
and the home folder print an ERROR line, so the health monitor files a health review. A secret prints a
CRITICAL line, so the health monitor also sends the urgent notice. Last, the command prints one INFO
line that the scan ran, which moves the source's cursor, so the scan runs once a day and reads each
change once.

A text can pass the mask of `yesmerge.origins.github` and the guard's rule `public-text`, such as a
comment that the human writes in the browser. The scan finds such a text a day later at the latest.
A failed read of GitHub makes the command exit with the error, so the health monitor keeps the cursor
and reads the same day again at the next pass. A replacement that GitHub refuses prints a line of its
own, and the scan goes on.

After a scan that replaced one text or more, the command files one issue for the human, with the label
`human-action`, that lists the link and the labels of each replaced text, and the steps that delete
its old version on GitHub's page. It files only in a private issue repository other than the scanned
one, which `[health] issue_repos` of the machine config names, because a public list would point each
reader to the old versions. Without such a repository, and after a failed filing, it prints one ERROR
line that names the log of the links in place of the issue, and the scan goes on."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from yesmerge.cli.backlog import BacklogItem, file_issue
from yesmerge.config import load_machine_config, repository_for_issues
from yesmerge.config.private_text import (
    found_labels,
    found_secrets,
    found_terms,
    machine_terms,
    public_text,
    without_secrets,
)
from yesmerge.domain.backlog import HUMAN_ACTION_LABEL
from yesmerge.models import YesMergeError
from yesmerge.models.github import PostedText, same_repository
from yesmerge.origins import git, github
from yesmerge.origins.log_sources import CommandLine
from yesmerge.store.logs import LogLevel
from yesmerge.store.masked_github_texts import MASKED_GITHUB_TEXTS_LOG, ReplacedTextLine, log_replaced_text

#: How long after the source's last line the command scans again.
_RUN_INTERVAL = timedelta(days=1)
#: The service of every line, which the signature of a line starts with.
SERVICE = "public-texts"
#: The level of a line of a private name or the home folder, which makes the health monitor file a
#: health review, and of a line of a secret, which also sends the urgent notice.
_TERM_LEVEL: LogLevel = "ERROR"
_SECRET_LEVEL: LogLevel = "CRITICAL"
#: What a line says first of its texts, by what the scan did with them.
_HELD = "hold"
_REPLACED = "held, and now hold a mask in place of,"
_REFUSED = "still hold, because GitHub refused the replacement of,"
#: What the worker of the health review does. The review shows only the message of a line.
_CAUSE_STEP = (
    "Find how each text reached GitHub, and fix that path. The log masked-github-texts holds the page, the "
    "author and the original lines of each text. Write none of the original words into a public text."
)
#: What the worker does first with a text that the scan could not change.
_REFUSED_STEP = "Remove the words from each text first. The field error of the log says why GitHub refused."
#: What the worker of the health review does first with a secret, because a reader may have copied it.
_REVOKE_STEP = (
    "Revoke the secret first, because a reader may have copied it. When only the human can revoke it, file an "
    "issue with the label human-action."
)
#: What an entry of a text with a secret adds, in the issue that lists the old versions.
_REVOKE_FIRST = " Revoke the secret before anything else, because a reader may have copied it."
#: What an entry of a text whose title the scan changed adds, because GitHub keeps an old title out of
#: the edit history, in the event "changed the title" of the timeline.
_OLD_TITLE = (
    ' Its title held such words: the steps delete no old title, and the event "changed the title" of the '
    "timeline still shows it."
)
#: The steps of the human in the issue that lists the old versions, before the list.
_DELETE_STEPS = (
    "GitHub still shows the old version of each text below to every reader, and only GitHub's page deletes "
    "an old version. For each text, in the order of the list:\n\n"
    '1. Open the link, click "edited" above the text, and choose the oldest version.\n'
    '2. In the window of that version, click Options, choose "Delete revision from history", and confirm. '
    "Repeat for each version that still holds the words."
)


def public_text_lines(since: datetime, *, replace: bool) -> int:
    """Print the lines of the scan when a day passed since `since`, else print nothing. With `replace`,
    the scan replaces each term and each secret on GitHub."""
    now = datetime.now(UTC)
    if now - since < _RUN_INTERVAL:
        return 0
    timeout = load_machine_config().call_timeout_seconds
    repo = git.origin_repository(Path.cwd(), timeout)
    if github.repository_is_private(repo, timeout):
        lines = [_line(now, "INFO", f"{repo} is private, so the scan read no text")]
    else:
        posted = github.texts_changed_since(repo, since, timeout)
        held = [text for text in posted if found_labels(text.texts, machine_terms()) or found_secrets(text.texts)]
        by_state = _replace(repo, held, timeout) if replace else {_HELD: held}
        hits = [line for state, texts in by_state.items() for line in hit_lines(f"{repo} that {state}", texts, now)]
        listed = _file_the_old_versions(repo, by_state.get(_REPLACED, []), now, timeout)
        ran = f"the scan read {len(posted)} public texts of {repo}, and {len(held)} of them hold a private term or a secret"
        lines = [*hits, *listed, _line(now, "INFO", ran)]
    for line in lines:
        print(line.model_dump_json())
    return 0


def _replace(repo: str, held: Sequence[PostedText], timeout: float) -> dict[str, list[PostedText]]:
    """Replace each term and each secret of each text of `held` on GitHub, and log the text. Return the
    texts as they stood, under `_REPLACED` or under `_REFUSED`."""
    by_state: dict[str, list[PostedText]] = {_REPLACED: [], _REFUSED: []}
    for text in held:
        error = None
        try:
            github.edit_posted_text(repo, _changed_parts(text), timeout)
        except YesMergeError as refusal:
            error = str(refusal)
        log_replaced_text(
            ReplacedTextLine(
                repo=repo,
                place=text.place,
                author=text.author,
                kind=text.kind,
                terms=(*found_labels(text.texts, machine_terms()), *found_secrets(text.texts)),
                original_lines=_original_lines(text),
                error=error,
            )
        )
        by_state[_REPLACED if error is None else _REFUSED].append(text)
    return by_state


def _file_the_old_versions(  # noqa: PLR0913 -- a model of the scan would hold its repository, time and timeout for this one call
    repo: str, replaced: Sequence[PostedText], now: datetime, timeout: float
) -> list[CommandLine]:
    """File the issue for the human that lists the old version of each text of `replaced`, in the issue
    repository of `repo` when that repository is private and is not `repo`. Return an INFO line that
    names the filed issue, or the ERROR line of a scan that filed nothing, or no line when `replaced` is
    empty. The message of the ERROR line names the cause and the log of the links, so that each cause
    makes one signature of the health monitor. The text of a failed filing adds the error."""
    if not replaced:
        return []
    issue_repo = repository_for_issues(repo)
    try:
        if same_repository(issue_repo, repo) or not github.repository_is_private(issue_repo, timeout):
            cause, error_text = f"[health] issue_repos of the machine config maps {repo} to no private repository", ""
        else:
            filed = file_issue(issue_repo, timeout, _old_versions_item(repo, replaced, now))
            return [_line(now, "INFO", f"the scan listed {len(replaced)} old versions in {issue_repo}#{filed.number}")]
    except YesMergeError as error:
        cause, error_text = "the filing in the issue repository failed", f"\n{issue_repo}: {error}"
    message = (
        f"the scan filed no list of the old versions of {len(replaced)} replaced public texts of {repo} for the "
        f"human, because {cause}. The log {MASKED_GITHUB_TEXTS_LOG} holds the link of each text."
    )
    return [CommandLine(at=now, level="ERROR", message=message, service=SERVICE, text=f"{message}{error_text}")]


def _old_versions_item(repo: str, replaced: Sequence[PostedText], now: datetime) -> BacklogItem:
    """The issue that lists the link and the labels of each text of `replaced`, a text with a secret
    first, and never the words that the text held. An entry whose title the scan changed says that the
    steps delete no old title."""
    terms = machine_terms()
    entries = sorted(
        (
            (found_secrets(text.texts), found_labels(text.texts, terms), text.place, _masked_or_none(text.title))
            for text in replaced
        ),
        key=lambda entry: not entry[0],
    )
    listed = "\n".join(
        f"- {place}: {', '.join((*secrets, *labels))}.{_REVOKE_FIRST if secrets else ''}"
        f"{'' if new_title is None else _OLD_TITLE}"
        for secrets, labels, place, new_title in entries
    )
    return BacklogItem(
        title=f"Delete the old versions of {len(replaced)} public texts of {repo} that the daily scan replaced",
        labels=(HUMAN_ACTION_LABEL,),
        why=f"{_DELETE_STEPS}\n\n{listed}",
        where=f"each link of the list; the log {MASKED_GITHUB_TEXTS_LOG} holds the original lines of each text",
        source=f"the daily scan public-texts of {repo} at {now:%Y-%m-%d %H:%M} UTC",
    )


def _changed_parts(text: PostedText) -> PostedText:
    """`text` with the masks, and without the title or the body that needs none."""
    return text.model_copy(update={"title": _masked_or_none(text.title), "body": _masked_or_none(text.body)})


def _masked_or_none(part: str | None) -> str | None:
    """`part` with the masks, or None when it needs none."""
    masked = public_text(without_secrets(part or ""))
    return None if masked == (part or "") else masked


def _original_lines(text: PostedText) -> tuple[str, ...]:
    """Each line of `text` that holds a private name or the home folder, without the value of a secret."""
    lines = (line for part in text.texts for line in without_secrets(part).splitlines())
    return tuple(line for line in lines if found_terms(line, machine_terms()))


def hit_lines(which: str, posted: Sequence[PostedText], now: datetime) -> list[CommandLine]:
    """One line per term label and per kind of secret that a text of `posted` holds, with the place of
    each such text. `which` names the repository and what the scan did, such as `acme/widget that hold`."""
    return [_hit_line(which, hit, now) for hit in _places_by_label(posted).items()]


def _places_by_label(posted: Sequence[PostedText]) -> dict[tuple[LogLevel, str], list[str]]:
    """The place of each text of `posted` under the level and the label of each term and each secret
    that the text holds, in the order of `posted`: ERROR for a term, CRITICAL for a secret."""
    terms = machine_terms()
    places: dict[tuple[LogLevel, str], list[str]] = {}
    for text in posted:
        found: dict[LogLevel, Sequence[str]] = {
            _TERM_LEVEL: found_labels(text.texts, terms),
            _SECRET_LEVEL: found_secrets(text.texts),
        }
        for level, labels in found.items():
            for label in labels:
                places.setdefault((level, label), []).append(text.place)
    return places


def _hit_line(which: str, hit: tuple[tuple[LogLevel, str], Sequence[str]], now: datetime) -> CommandLine:
    """The line of `hit`, a level and a label, and the places of the texts that hold it. The message
    names the repository, the label, the count and the steps of the health review's worker, because the
    review shows only the message. Its words stay the same at each count, so that each scan of one label
    makes one signature of the health monitor. The signature replaces the number in the label of a
    private name, so all private names share one health review, and the log tells them apart. The text of the line starts with each place, so that the
    urgent notice, which cuts the text, shows the places."""
    (level, label), places = hit
    steps = [
        *([_REVOKE_STEP] if level == _SECRET_LEVEL else []),
        *([_REFUSED_STEP] if which.endswith(_REFUSED) else []),
        _CAUSE_STEP,
    ]
    message = f"public texts of {which} {label}: {len(places)}. {' '.join(steps)}"
    text = "\n".join([*(f"- {place}" for place in places), message])
    return CommandLine(at=now, level=level, message=message, service=SERVICE, text=text)


def _line(at: datetime, level: LogLevel, message: str) -> CommandLine:
    return CommandLine(at=at, level=level, message=message, service=SERVICE, text=message)
