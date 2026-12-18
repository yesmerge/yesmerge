"""`yesmerge health public-texts --since <time>`, the `command` source of YesMerge's own `[health]`
section that scans the texts of a public repository once a day. Fakes stand in for git and for the
reads and the edit of `origins.github`, which `test_github.py` tests, also against GitHub."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from yesmerge.cli import main
from yesmerge.cli.public_text_source import hit_lines
from yesmerge.config import private_text
from yesmerge.domain.health import signature
from yesmerge.models import YesMergeError
from yesmerge.models.github import PostedText
from yesmerge.origins import git, github
from yesmerge.store.logs import log_folder

#: A private name of the test's names file, line 2 of the file.
PRIVATE_NAME = "hushproject"
#: The tail of a fake GitHub token, as long as a real one.
TOKEN_TAIL = "a1B2" * 9
#: The time of the source's last line, more than a day ago.
DUE_SINCE = datetime(2026, 12, 16, 6, 0, tzinfo=UTC)
#: The place of each text that the fake GitHub holds.
HOME_PLACE = "https://github.com/acme/widget/issues/1"
NAME_PLACE = "https://github.com/acme/widget/pull/2#issuecomment-3"
TOKEN_PLACE = "https://github.com/acme/widget/pull/2#discussion_r4"
CLEAN_PLACE = "https://github.com/acme/widget/issues/5"


class FakeGithub:
    """The visibility of `acme/widget`, its texts, and the times since which the scan read them."""

    def __init__(self, private: bool, texts: Sequence[PostedText]) -> None:  # noqa: FBT001
        self.private = private
        self.texts = texts
        self.reads: list[datetime] = []
        self.edits: list[tuple[str, str | None, str | None]] = []
        self.refused_place = ""

    def repository_is_private(self, repo: str, timeout: float) -> bool:
        assert repo == "acme/widget"
        return self.private

    def texts_changed_since(self, repo: str, since: datetime, timeout: float) -> list[PostedText]:
        assert repo == "acme/widget"
        self.reads.append(since)
        return list(self.texts)

    def edit_posted_text(self, repo: str, text: PostedText, timeout: float) -> None:
        assert repo == "acme/widget"
        if text.place == self.refused_place:
            raise YesMergeError("gh: HTTP 403")
        self.edits.append((text.place, text.title, text.body))


def _posted(place: str, body: str | None, title: str | None = None) -> PostedText:
    return PostedText(place=place, route=f"api:{place}", author="ann", title=title, body=body)


def _texts() -> list[PostedText]:
    """A title with the home folder, a comment with the private name in capitals and the home folder
    in the form of the folder names of Claude Code, a review comment with a token, and a clean text."""
    home = Path.home().as_posix()
    return [
        _posted(HOME_PLACE, None, title=f"Read {home}/dev/app.py"),
        _posted(NAME_PLACE, f"A first line\nSee {PRIVATE_NAME.upper()} in {home.replace('/', '-')}"),
        _posted(TOKEN_PLACE, f"gh: HTTP 401 for ghp_{TOKEN_TAIL}"),
        _posted(CLEAN_PLACE, "A clean body", title="A clean title"),
    ]


def _acme_widget(_folder: Path, _timeout: float) -> str:
    return "acme/widget"


@pytest.fixture
def fake_github(monkeypatch: pytest.MonkeyPatch) -> FakeGithub:
    """A public `acme/widget` with the texts of `_texts`, and a names file that holds `PRIVATE_NAME`."""
    private_text.NAMES_FILE.write_text(f"# The private projects.\n{PRIVATE_NAME}\n", encoding="utf-8")
    fake = FakeGithub(private=False, texts=_texts())
    monkeypatch.setattr(git, "origin_repository", _acme_widget)
    monkeypatch.setattr(github, "repository_is_private", fake.repository_is_private)
    monkeypatch.setattr(github, "texts_changed_since", fake.texts_changed_since)
    monkeypatch.setattr(github, "edit_posted_text", fake.edit_posted_text)
    return fake


def _printed(capsys: pytest.CaptureFixture[str], since: datetime, *flags: str) -> tuple[str, list[dict[str, str]]]:
    """The output of the command at `since`, and its JSON lines."""
    assert main(["health", "public-texts", "--since", since.isoformat(), *flags]) == 0
    output = capsys.readouterr().out
    return output, [json.loads(line) for line in output.splitlines()]


def test_a_public_repository_prints_the_place_and_the_label_of_each_hit_and_never_the_term(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    output, lines = _printed(capsys, DUE_SINCE)

    assert fake_github.reads == [DUE_SINCE]
    assert [(line["level"], line["message"].split(". ")[0], line["service"]) for line in lines] == [
        ("ERROR", "public texts of acme/widget that hold the home folder: 2", "public-texts"),
        ("ERROR", "public texts of acme/widget that hold name 2 of the names file: 1", "public-texts"),
        ("CRITICAL", "public texts of acme/widget that hold a GitHub token: 1", "public-texts"),
        (
            "INFO",
            "the scan read 4 public texts of acme/widget, and 3 of them hold a private term or a secret",
            "public-texts",
        ),
    ]
    assert lines[0]["text"].splitlines()[:2] == [f"- {HOME_PLACE}", f"- {NAME_PLACE}"]
    assert lines[2]["text"].startswith(f"- {TOKEN_PLACE}\n")
    assert ". Revoke the secret first" in lines[2]["message"]
    assert all("Find how each text reached GitHub" in line["message"] for line in lines[:3])
    assert fake_github.edits == []
    assert all("`" not in line["message"] for line in lines)
    for term in (PRIVATE_NAME, Path.home().as_posix(), Path.home().as_posix().replace("/", "-"), TOKEN_TAIL):
        assert term.casefold() not in output.casefold()
    assert CLEAN_PLACE not in output


def test_the_scan_waits_a_day_after_the_last_line(fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]) -> None:
    output, _lines = _printed(capsys, datetime.now(UTC) - timedelta(hours=23))

    assert output == ""
    assert fake_github.reads == []


def test_a_private_repository_reads_no_text_and_prints_only_that_the_scan_ran(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.private = True

    _output, lines = _printed(capsys, DUE_SINCE)

    assert [(line["level"], line["message"]) for line in lines] == [
        ("INFO", "acme/widget is private, so the scan read no text")
    ]
    assert fake_github.reads == []


@pytest.mark.usefixtures("fake_github")
def test_one_label_makes_one_signature_at_each_count() -> None:
    one, *_ = hit_lines("acme/widget that hold", _texts()[:1], DUE_SINCE)
    two, *_ = hit_lines("acme/widget that hold", _texts()[:2], DUE_SINCE)

    assert one.message != two.message
    assert signature(one.message) == signature(two.message)


def test_the_value_of_a_secret_of_the_machine_prints_a_critical_line(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The test's machine config folder is `tmp_path`, so the worker file is its `worker.env`."""
    value = f"oat01-{TOKEN_TAIL}"
    (tmp_path / "worker.env").write_text(f"CLAUDE_CODE_OAUTH_TOKEN={value}\n", encoding="utf-8")
    fake_github.texts = [_posted(CLEAN_PLACE, f"token={value}")]

    output, lines = _printed(capsys, DUE_SINCE)

    assert [(line["level"], line["message"].split(". ")[0]) for line in lines[:1]] == [
        ("CRITICAL", "public texts of acme/widget that hold the value of CLAUDE_CODE_OAUTH_TOKEN: 1")
    ]
    assert value not in output


def _log_lines() -> list[dict[str, object]]:
    (path,) = log_folder().glob("masked-github-texts-*.jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_replace_edits_each_held_text_and_logs_its_original_lines_without_the_secret(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    home = Path.home().as_posix()
    home_parent = Path.home().parent.as_posix().replace("/", "-")
    fake_github.texts = [*_texts(), _posted(HOME_PLACE, f"{home} with ghp_{TOKEN_TAIL}\nA last line", title="Clean")]

    output, lines = _printed(capsys, DUE_SINCE, "--replace")

    assert fake_github.edits == [
        (HOME_PLACE, "Read ~/dev/app.py", None),
        (NAME_PLACE, None, f"A first line\nSee {private_text.public_text(PRIVATE_NAME)} in {home_parent}-{{user}}"),
        (TOKEN_PLACE, None, "gh: HTTP 401 for {secret}"),
        (HOME_PLACE, None, "~ with {secret}\nA last line"),
    ]
    logged = _log_lines()
    assert [(line["place"], line["kind"], line["author"], line["error"]) for line in logged] == [
        (HOME_PLACE, "issue", "ann", None),
        (NAME_PLACE, "comment", "ann", None),
        (TOKEN_PLACE, "review comment", "ann", None),
        (HOME_PLACE, "issue", "ann", None),
    ]
    assert [line["original_lines"] for line in logged] == [
        [f"Read {home}/dev/app.py"],
        [f"See {PRIVATE_NAME.upper()} in {home.replace('/', '-')}"],
        [],
        [f"{home} with {{secret}}"],
    ]
    assert TOKEN_TAIL not in json.dumps(logged)
    assert all(str(line["message"]).startswith("the daily scan replaced ") for line in logged)
    assert [line["level"] for line in lines] == ["ERROR", "ERROR", "CRITICAL", "INFO"]
    assert "held, and now hold a mask in place of, the home folder: 3." in lines[0]["message"]
    assert home not in output


def test_a_refused_replacement_prints_its_own_line_and_the_scan_goes_on(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.refused_place = HOME_PLACE

    _output, lines = _printed(capsys, DUE_SINCE, "--replace")

    assert [place for place, _title, _body in fake_github.edits] == [NAME_PLACE, TOKEN_PLACE]
    (refused,) = [line for line in lines if "GitHub refused" in line["message"].split(". ")[0]]
    assert refused["text"].startswith(f"- {HOME_PLACE}\npublic texts")
    assert "Remove the words from each text first" in refused["message"]
    assert [line["error"] for line in _log_lines()] == ["gh: HTTP 403", None, None]
