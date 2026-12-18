"""The private names, the home folder and their masks, in `yesmerge.config.private_text`."""

import json
from pathlib import Path

import pytest

from yesmerge.config import private_text
from yesmerge.config.private_text import (
    LeakTerm,
    found_labels,
    found_secrets,
    home_terms,
    machine_secrets,
    machine_terms,
    masked,
    public_text,
    without_secrets,
)

PRIVATE_NAME = "Hushproject"
TERMS = [LeakTerm("name 1", PRIVATE_NAME), LeakTerm("name 2", "Straße"), *home_terms(Path("/Users/alex"))]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("src/HUSHPROJECT/app.py", "src/<private>/app.py"),
        ("src/STRASSE/app.py", "<private>"),
        ("src/app.py", "src/app.py"),
    ],
)
def test_the_mask_hides_each_form_of_a_name_that_the_leak_check_finds(text: str, expected: str) -> None:
    assert masked(text, TERMS) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Read <home>/dev/HUSHPROJECT/app.py", "Read ~/dev/<private>/app.py"),
        (
            "Read <home>/.claude/projects/<home name>-dev-app/1.jsonl",
            "Read ~/.claude/projects/<private>-dev-app/1.jsonl",
        ),
        ("Read STRASSE/app.py", "<private>"),
        ("Read ~/dev/app.py", "Read ~/dev/app.py"),
    ],
    ids=["home-and-name", "folder-name-of-claude-code", "only-case-folding", "clean"],
)
def test_a_public_text_shows_the_home_folder_as_a_tilde_and_masks_each_other_term(text: str, expected: str) -> None:
    """`<home>` and `<home name>` stand for the test process's home folder and its form in the folder
    names of Claude Code."""
    private_text.NAMES_FILE.write_text(f"{PRIVATE_NAME}\nStraße\n", encoding="utf-8")
    home = Path.home().as_posix()
    text = text.replace("<home name>", home.replace("/", "-")).replace("<home>", home.upper())

    assert public_text(text) == expected


def test_the_terms_of_the_machine_are_the_names_of_the_names_file_and_the_home_folder() -> None:
    private_text.NAMES_FILE.write_text(f"# The private projects.\n\n{PRIVATE_NAME}\n", encoding="utf-8")

    assert machine_terms() == [LeakTerm("name 3 of the names file", PRIVATE_NAME), *home_terms(Path.home())]


def test_the_labels_of_the_found_terms_come_once_each_in_the_order_of_the_texts() -> None:
    texts = ["see /Users/alex/x and Hushproject", "and HUSHPROJECT again", "clean"]
    assert found_labels(texts, TERMS) == ("name 1", "the home folder")


#: The tail of a made-up token, built at run time, so that no secret scan of a push reads this file
#: as a real token.
TOKEN_TAIL = "a1B2" * 9


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"gh: HTTP 401 for ghp_{TOKEN_TAIL}", ("a GitHub token",)),
        (f"token github_pat_{TOKEN_TAIL}", ("a GitHub token",)),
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
        ("Send the header Authorization: Bearer $GH_TOKEN, as `gh` does.", ()),
        ("Post to hooks.slack.com/services/... with the webhook of the channel.", ()),
        ("A key file starts with -----BEGIN OPENSSH PRIVATE KEY-----.", ()),
        ("-----BEGIN PRIVATE KEY-----\nand then some plain words that hold no key material at all", ()),
    ],
    ids=[
        "github-classic",
        "github-fine-grained",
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

    text = without_secrets(f"a ghp_{TOKEN_TAIL} b OAT01-{TOKEN_TAIL} c {key} d")

    assert text == "a {secret} b {secret} c {secret} d"
    assert without_secrets(f"cut {key[:-30]}") == "cut {secret}"
