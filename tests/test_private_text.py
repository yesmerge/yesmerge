"""The private names, the home folder, their masks and their aliases, in `yesmerge.config.private_text`."""

import json
import os
import sys
from pathlib import Path

import pytest

from yesmerge.config import private_text
from yesmerge.config.private_text import (
    ALIAS_KEY_FILE_NAME,
    LeakTerm,
    found_labels,
    found_secrets,
    home_terms,
    machine_secrets,
    machine_terms,
    masked,
    public_text,
    with_private_names,
    without_secrets,
)
from yesmerge.models import YesMergeError

PRIVATE_NAME = "Hushproject"
#: The key of the aliases in the tests that name an alias, and the alias of `PRIVATE_NAME` under it.
ALIAS_KEY = "0b" * 32
NAME_ALIAS = "{private-357652d5}"
TERMS = [LeakTerm("name 1", PRIVATE_NAME), LeakTerm("name 2", "Straße"), *home_terms(Path("/Users/alex"))]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("src/HUSHPROJECT/app.py", "src/{private}/app.py"),
        ("src/STRASSE/app.py", "{private}"),
        ("src/app.py", "src/app.py"),
    ],
)
def test_the_mask_hides_each_form_of_a_name_that_the_leak_check_finds(text: str, expected: str) -> None:
    assert masked(text, TERMS) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Read <home>/dev/HUSHPROJECT/app.py", f"Read ~/dev/{NAME_ALIAS}/app.py"),
        (
            "Read <home>/.claude/projects/<home name>-dev-app/1.jsonl",
            "Read ~/.claude/projects/<home parent>-{user}-dev-app/1.jsonl",
        ),
        ("Read STRASSE/app.py", "{private}"),
        ("Read ~/dev/app.py", "Read ~/dev/app.py"),
    ],
    ids=["home-and-name", "folder-name-of-claude-code", "only-case-folding", "clean"],
)
def test_a_public_text_shows_the_home_folder_as_a_tilde_and_each_name_as_its_alias(text: str, expected: str) -> None:
    """`<home>` and `<home name>` stand for the test process's home folder and its form in the folder
    names of Claude Code, and `<home parent>` for that form of the folder above."""
    private_text.NAMES_FILE.write_text(f"{PRIVATE_NAME}\nStraße\n", encoding="utf-8")
    key_file().write_text(ALIAS_KEY, encoding="utf-8")
    home = Path.home().as_posix()
    text = text.replace("<home name>", home.replace("/", "-")).replace("<home>", home.upper())

    assert public_text(text) == expected.replace("<home parent>", Path.home().parent.as_posix().replace("/", "-"))


def key_file() -> Path:
    """The key file of the test's names file."""
    return private_text.NAMES_FILE.with_name(ALIAS_KEY_FILE_NAME)


def test_a_public_text_reads_back_after_the_lines_of_the_names_file_change() -> None:
    private_text.NAMES_FILE.write_text("gone-public\nhushproject\nwidget-co\n", encoding="utf-8")
    posted = public_text("gone-public, hushproject and widget-co failed")
    assert not any(name in posted for name in ("gone-public", "hushproject", "widget-co"))

    private_text.NAMES_FILE.write_text("widget-co\nnew-name\nhushproject\n", encoding="utf-8")

    removed, _, rest = with_private_names(posted).partition(", ")
    assert rest == "hushproject and widget-co failed"
    assert private_text.NAME_ALIAS_PATTERN.fullmatch(removed)


def test_a_name_inside_another_name_the_home_folder_or_an_alias_leaves_them_whole() -> None:
    """The name `private` stands in the text of every alias."""
    home_owner = Path.home().name
    private_text.NAMES_FILE.write_text(f"widget\nwidget-co\nprivate\n{home_owner}\n", encoding="utf-8")
    text = f"{home_owner}: widget-co, widget and private"

    posted = public_text(f"~ {Path.home().as_posix()} {text}")

    assert posted.startswith("~ ~ {private-")
    assert len(set(private_text.NAME_ALIAS_PATTERN.findall(posted))) == 4
    assert with_private_names(posted) == f"~ ~ {text}"


def test_the_key_file_is_written_once_and_only_the_owner_reads_it() -> None:
    private_text.NAMES_FILE.write_text(f"{PRIVATE_NAME}\n", encoding="utf-8")
    assert public_text(f"clean {Path.home().as_posix()}") == "clean ~"
    assert not key_file().exists()

    posted = public_text(PRIVATE_NAME)

    assert public_text(PRIVATE_NAME.upper()) == posted
    assert sys.platform == "win32" or key_file().stat().st_mode & 0o777 == 0o600
    assert {path.name for path in key_file().parent.glob("private-names*")} == {"private-names.txt", key_file().name}


def test_a_process_that_loses_the_race_for_the_key_file_takes_the_key_of_the_winner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private_text.NAMES_FILE.write_text(f"{PRIVATE_NAME}\n", encoding="utf-8")
    link = os.link

    def link_after_the_winner(draft: Path, target: Path) -> None:
        target.write_text(ALIAS_KEY, encoding="utf-8")
        link(draft, target)

    monkeypatch.setattr(os, "link", link_after_the_winner)

    assert public_text(PRIVATE_NAME) == NAME_ALIAS


@pytest.mark.parametrize("key", ["", "0b0b", "no hex digits"])
def test_a_damaged_key_file_stops_the_public_text(key: str) -> None:
    private_text.NAMES_FILE.write_text(f"{PRIVATE_NAME}\n", encoding="utf-8")
    key_file().write_text(key, encoding="utf-8")

    with pytest.raises(YesMergeError, match="does not hold 64 hex digits"):
        public_text(PRIVATE_NAME)
    assert public_text("clean") == "clean"


def test_the_terms_of_the_machine_are_the_names_of_the_names_file_and_the_home_folder() -> None:
    private_text.NAMES_FILE.write_text(f"# The private projects.\n\n{PRIVATE_NAME}\n", encoding="utf-8")

    assert machine_terms() == [
        LeakTerm("name 3 of the names file", PRIVATE_NAME),
        *home_terms(Path.home()),
    ]


def test_the_labels_of_the_found_terms_come_once_each_in_the_order_of_the_texts() -> None:
    texts = ["see /Users/alex/x and Hushproject", "and HUSHPROJECT again", "clean"]
    assert found_labels(texts, TERMS) == ("name 1", "the home folder")


def test_an_allowed_text_of_the_names_file_belongs_to_each_name_that_it_holds() -> None:
    private_text.NAMES_FILE.write_text("doe\n!AlexDoe\n!Jane Doe\nwidget\n!the shop\n", encoding="utf-8")

    assert machine_terms()[:2] == [
        LeakTerm("name 1 of the names file", "doe", allowed=("AlexDoe", "Jane Doe")),
        LeakTerm("name 4 of the names file", "widget"),
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ask alexdoe/shop and Jane Doe.", "Ask alexdoe/shop and Jane Doe."),
        ("Ask alexdoe-janedoe.", "Ask alexdoe-janedoe."),
        ("Ask alexdoe and doe-family-test.", "Ask alexdoe and {private-name}-family-test."),
        ("Mail alexdoe@example.com.", "Mail {private-mail}."),
    ],
    ids=[
        "only-allowed-texts",
        "a-shorter-allowed-text-inside-a-longer-one",
        "name-outside-an-allowed-text",
        "longer-name-holds-the-allowed-text",
    ],
)
def test_a_public_text_keeps_each_allowed_text_whole_and_hides_the_name_everywhere_else(
    text: str, expected: str
) -> None:
    """`{private-name}` and `{private-mail}` stand for the aliases of the two names."""
    private_text.NAMES_FILE.write_text(
        "doe\nalexdoe@example.com\n!alexdoe\n!Jane Doe\n!alexdoe-janedoe\n", encoding="utf-8"
    )
    key_file().write_text(ALIAS_KEY, encoding="utf-8")
    names = private_text.with_name_aliases(machine_terms())

    posted = public_text(text)

    assert posted == expected.replace("{private-name}", names[0].alias).replace("{private-mail}", names[1].alias)
    assert with_private_names(posted) == text
    assert bool(found_labels([text], names)) == (posted != text)


@pytest.mark.parametrize(
    ("text", "terms"),
    [
        ("alexdoe-old and doe", [LeakTerm("name 1", "doe", allowed=("alexdoe",)), LeakTerm("name 2", "doe-old")]),
        (
            "my/Users/alex/page and doe",
            [LeakTerm("name 1", "doe", allowed=("my/Users/alex",)), *home_terms(Path("/Users/alex"))],
        ),
    ],
    ids=["another-name", "the-home-folder"],
)
def test_a_term_inside_the_allowed_text_of_another_term_masks_the_whole_text(text: str, terms: list[LeakTerm]) -> None:
    assert masked(text, terms) == "{private}"


#: The tail of a made-up token, built at run time, so that no secret scan of a push reads this file
#: as a real token.
TOKEN_TAIL = "a1B2" * 9
#: A made-up token of an App in GitHub's new format: the App ID, then three parts joined by dots.
APP_TOKEN = f"ghs_123456_{TOKEN_TAIL[:12]}-x.{TOKEN_TAIL}_y.{TOKEN_TAIL[:20]}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"gh: HTTP 401 for ghp_{TOKEN_TAIL}", ("a GitHub token",)),
        (f"token github_pat_{TOKEN_TAIL}", ("a GitHub token",)),
        (f"oauth_token: {APP_TOKEN}", ("a GitHub token",)),
        (f"key sk-ant-oat01-{TOKEN_TAIL}", ("an API key that starts with sk-",)),
        (f"xoxb-{TOKEN_TAIL}", ("a Slack token",)),
        (f"https://hooks.slack.com/services/T0AB/B0CD/{TOKEN_TAIL}", ("a Slack webhook",)),
        (f"AKIA{TOKEN_TAIL[:16].upper()}", ("an AWS access key",)),
        (f"-----BEGIN OPENSSH PRIVATE KEY-----\n{TOKEN_TAIL * 2}", ("a private key",)),
        (json.dumps({"private_key": f"-----BEGIN PRIVATE KEY-----\n{TOKEN_TAIL * 2}\n"}), ("a private key",)),
        (
            json.dumps({"log": json.dumps({"key": f"-----BEGIN PRIVATE KEY-----\n{TOKEN_TAIL * 2}"})}),
            ("a private key",),
        ),
        (f"> authorization: Bearer {TOKEN_TAIL}", ("the value of an Authorization header",)),
        (f"headers={{'Authorization': 'token {TOKEN_TAIL}'}}", ("the value of an Authorization header",)),
        ("A GitHub token starts with ghp_, and an Anthropic key with sk-ant-.", ()),
        ("An App token reads ghs_<app id>_<part>.<part>.<part>, as in ghs_123456_….", ()),
        ("Send the header Authorization: Bearer $GH_TOKEN, as `gh` does.", ()),
        ("Post to hooks.slack.com/services/... with the webhook of the channel.", ()),
        ("A key file starts with -----BEGIN OPENSSH PRIVATE KEY-----.", ()),
        ("-----BEGIN PRIVATE KEY-----\nand then some plain words that hold no key material at all", ()),
    ],
    ids=[
        "github-classic",
        "github-fine-grained",
        "github-app-new-format",
        "anthropic",
        "slack-token",
        "slack-webhook",
        "aws",
        "private-key",
        "private-key-in-json",
        "private-key-in-json-in-json",
        "authorization-header",
        "authorization-in-a-dictionary",
        "only-the-prefixes",
        "github-app-new-format-alone",
        "header-with-a-variable",
        "webhook-without-a-value",
        "private-key-header-alone",
        "private-key-header-and-words",
    ],
)
def test_a_secret_is_found_by_its_value_and_not_by_its_form(text: str, expected: tuple[str, ...]) -> None:
    assert found_secrets(["clean", text]) == expected


#: A made-up value of a secret in a format that no kind of `SECRET_KINDS` knows, built at run time.
MACHINE_SECRET = f"oat01-{TOKEN_TAIL}"


def test_the_secrets_of_the_machine_are_the_tokens_of_the_worker_file_and_the_urls_of_the_notices_file(
    tmp_path: Path,
) -> None:
    """The test's machine config folder is `tmp_path`, so the two files are its `worker.env` and
    `notices.env`."""
    (tmp_path / "worker.env").write_text(
        f"CLAUDE_CODE_OAUTH_TOKEN={MACHINE_SECRET}\nGH_TOKEN=\nCLAUDE_CODE_MAX_OUTPUT_TOKENS=32000\n", encoding="utf-8"
    )
    (tmp_path / "notices.env").write_text(
        "SLACK_YESMERGE_WEBHOOK_URL=https://hooks.example/one\nNTFY_TOPIC_URL='https://ntfy.example/topic'\n",
        encoding="utf-8",
    )

    assert machine_secrets() == [
        LeakTerm("the value of CLAUDE_CODE_OAUTH_TOKEN", MACHINE_SECRET),
        LeakTerm("the value of SLACK_YESMERGE_WEBHOOK_URL", "https://hooks.example/one"),
        LeakTerm("the value of NTFY_TOPIC_URL", "https://ntfy.example/topic"),
    ]


def test_a_machine_without_the_two_files_has_no_secret_values(tmp_path: Path) -> None:
    (tmp_path / "worker.env").unlink()

    assert machine_secrets() == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"log: token={MACHINE_SECRET}", ("the value of CLAUDE_CODE_OAUTH_TOKEN",)),
        (json.dumps({"env": {"t": MACHINE_SECRET}}), ("the value of CLAUDE_CODE_OAUTH_TOKEN",)),
        (
            f"gh: HTTP 401 for ghp_{TOKEN_TAIL}, then {MACHINE_SECRET}",
            ("a GitHub token", "the value of CLAUDE_CODE_OAUTH_TOKEN"),
        ),
        (f"log: token={MACHINE_SECRET[:-1]}", ()),
    ],
    ids=["unknown-format", "inside-json", "a-kind-and-a-value", "a-part-of-the-value"],
)
def test_a_secret_of_the_machine_is_found_by_its_value_in_any_format(
    tmp_path: Path, text: str, expected: tuple[str, ...]
) -> None:
    (tmp_path / "worker.env").write_text(f"CLAUDE_CODE_OAUTH_TOKEN={MACHINE_SECRET}\n", encoding="utf-8")

    assert found_secrets(["clean", text]) == expected


def test_the_mask_of_a_secret_hides_its_whole_value_and_keeps_the_text_around_it(tmp_path: Path) -> None:
    """The test's machine config folder is `tmp_path`, so the worker file is its `worker.env`."""
    (tmp_path / "worker.env").write_text(f"CLAUDE_CODE_OAUTH_TOKEN=oat01-{TOKEN_TAIL}\n", encoding="utf-8")
    key = f"-----BEGIN PRIVATE KEY-----\n{TOKEN_TAIL * 2}\n{TOKEN_TAIL}\n-----END PRIVATE KEY-----"

    text = without_secrets(f"a ghp_{TOKEN_TAIL} b OAT01-{TOKEN_TAIL} c {key} d {APP_TOKEN}.")

    assert text == "a {secret} b {secret} c {secret} d {secret}."
    assert without_secrets(f"cut {key[:-30]}") == "cut {secret}"
