"""`yesmerge config notices`: the hidden prompt of each notice address, the test notice of each
address that the file will hold, the machine's notices file that the command writes, and the
refusals that leave the file as it was. Fakes stand in for the Slack and the ntfy sends, which
`test_notice_origins.py` tests against fake servers."""

import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from platform_marks import only_on_posix

from yesmerge.cli import main, notice_addresses
from yesmerge.models import YesMergeError
from yesmerge.models.notices import Notice
from yesmerge.origins import ntfy, slack

NTFY_URL = "https://ntfy.sh/a-secret-topic"
MAIN_WEBHOOK = "https://hooks.slack.com/services/T1/B1/main"
REPORTS_WEBHOOK = "https://hooks.slack.com/services/T1/B2/reports"
OLD_TEXT = (
    f"# notices\nOTHER=1\nNTFY_TOPIC_URL=https://ntfy.sh/old\nSLACK_YESMERGE_REPORTS_WEBHOOK_URL={REPORTS_WEBHOOK}\n"
)


@pytest.fixture
def notices_file(tmp_path: Path) -> Path:
    """The machine's notices file, at its default place beside the machine config, with an old
    ntfy topic, a reports webhook and another line."""
    path = tmp_path / "notices.env"
    path.write_text(OLD_TEXT, encoding="utf-8")
    return path


class FakeSends:
    """The URL of each test notice, and the URLs whose send fails."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.ntfy_priorities: list[int] = []
        self.failing: set[str] = set()

    def send(self, url: str) -> None:
        self.urls.append(url)
        if url in self.failing:
            raise YesMergeError("the fake service took no line")


@pytest.fixture
def sends(monkeypatch: pytest.MonkeyPatch) -> FakeSends:
    fake = FakeSends()

    def post_line(url: str, _notice: Notice, _timeout: float) -> None:
        fake.send(url)

    def publish(url: str, message: ntfy.NtfyMessage, _timeout: float) -> None:
        fake.ntfy_priorities.append(message.priority)
        fake.send(url)

    monkeypatch.setattr(slack, "post_line", post_line)
    monkeypatch.setattr(ntfy, "publish", publish)
    return fake


def typed_into_the_prompts(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> list[str]:
    """Let the hidden prompts of the command read `answers`, one per prompt, and return the prompts."""
    prompts: list[str] = []
    typed: Iterator[str] = iter(answers)

    def hidden_prompt(prompt: str) -> str:
        prompts.append(prompt)
        return next(typed)

    monkeypatch.setattr(notice_addresses, "getpass", hidden_prompt)
    return prompts


@only_on_posix
@pytest.mark.usefixtures("in_a_terminal")
def test_the_command_tests_each_address_and_writes_a_private_file(  # noqa: PLR0913 -- pytest passes each fixture as a parameter of its own
    notices_file: Path, sends: FakeSends, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The ntfy topic changes, the main channel gets a webhook, and the reports channel loses its
    webhook. Every other line stays."""
    prompts = typed_into_the_prompts(monkeypatch, [f" {NTFY_URL} ", MAIN_WEBHOOK, "-"])
    notices_file.chmod(0o644)

    assert main(["config", "notices"]) == 0

    assert notices_file.read_text(encoding="utf-8") == (
        f"# notices\nOTHER=1\nNTFY_TOPIC_URL={NTFY_URL}\nSLACK_YESMERGE_WEBHOOK_URL={MAIN_WEBHOOK}\n"
    )
    assert stat.S_IMODE(notices_file.stat().st_mode) == 0o600
    assert sends.urls == [NTFY_URL, MAIN_WEBHOOK]
    assert sends.ntfy_priorities == [4]
    assert ["now set" in prompt for prompt in prompts] == [True, False, True]
    output = capsys.readouterr().out
    assert "NTFY_TOPIC_URL: sent a test notice" in output
    assert NTFY_URL not in output


@pytest.mark.usefixtures("in_a_terminal")
def test_enter_keeps_each_address_and_still_tests_it(
    notices_file: Path, sends: FakeSends, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed_into_the_prompts(monkeypatch, ["", "", ""])

    assert main(["config", "notices"]) == 0

    assert notices_file.read_text(encoding="utf-8") == OLD_TEXT
    assert sends.urls == ["https://ntfy.sh/old", REPORTS_WEBHOOK]


@pytest.mark.usefixtures("in_a_terminal")
def test_a_missing_file_without_an_address_says_that_the_file_holds_none(  # noqa: PLR0913 -- pytest passes each fixture as a parameter of its own
    tmp_path: Path, sends: FakeSends, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    typed_into_the_prompts(monkeypatch, ["", "", ""])

    assert main(["config", "notices"]) == 0

    assert (tmp_path / "notices.env").read_text(encoding="utf-8") == ""
    assert sends.urls == []
    assert "the file holds no notice address" in capsys.readouterr().out


@pytest.mark.usefixtures("in_a_terminal")
def test_a_failed_test_notice_leaves_the_file_as_it_was(  # noqa: PLR0913 -- pytest passes each fixture as a parameter of its own
    notices_file: Path, sends: FakeSends, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The other address still gets its test notice, so the human learns about each one in one run."""
    typed_into_the_prompts(monkeypatch, [NTFY_URL, MAIN_WEBHOOK, ""])
    sends.failing.add(MAIN_WEBHOOK)

    assert main(["config", "notices"]) == 1

    assert notices_file.read_text(encoding="utf-8") == OLD_TEXT
    assert sends.urls == [NTFY_URL, MAIN_WEBHOOK, REPORTS_WEBHOOK]
    captured = capsys.readouterr()
    assert "SLACK_YESMERGE_WEBHOOK_URL: the test notice failed: the fake service took no line" in captured.out
    assert "the test notice of SLACK_YESMERGE_WEBHOOK_URL failed; the notices file stays as it was" in captured.err


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        (["ntfy.sh/a-secret-topic", "", ""], "NTFY_TOPIC_URL needs an http or https URL"),
        (
            ["", "https://ntfy.sh/a-secret-slack", ""],
            "SLACK_YESMERGE_WEBHOOK_URL needs an http or https URL of hooks.slack.com",
        ),
        (["", "", "a-secret text"], "SLACK_YESMERGE_REPORTS_WEBHOOK_URL needs an http or https URL of hooks.slack.com"),
    ],
)
@pytest.mark.usefixtures("in_a_terminal")
def test_a_wrong_url_refuses_without_a_quote_of_the_url(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own
    notices_file: Path,
    sends: FakeSends,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answers: list[str],
    message: str,
) -> None:
    typed_into_the_prompts(monkeypatch, answers)

    assert main(["config", "notices"]) == 1

    error = capsys.readouterr().err
    assert message in error
    assert "secret" not in error
    assert sends.urls == []
    assert notices_file.read_text(encoding="utf-8") == OLD_TEXT


@pytest.mark.usefixtures("in_a_terminal")
def test_a_kept_url_with_a_space_refuses_before_any_send(  # noqa: PLR0913 -- pytest passes each fixture as a parameter of its own
    notices_file: Path, sends: FakeSends, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A URL that a hand edit saved is checked as a typed URL is, so that no send error quotes it."""
    text = "NTFY_TOPIC_URL=https://ntfy.sh/a secret topic\n"
    notices_file.write_text(text, encoding="utf-8")
    typed_into_the_prompts(monkeypatch, ["", "", ""])

    assert main(["config", "notices"]) == 1

    error = capsys.readouterr().err
    assert "NTFY_TOPIC_URL needs an http or https URL; the notices file stays as it was" in error
    assert "secret" not in error
    assert sends.urls == []
    assert notices_file.read_text(encoding="utf-8") == text


@pytest.mark.usefixtures("outside_its_own_terminal")
def test_the_command_refuses_inside_a_session_or_without_a_terminal(
    notices_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts = typed_into_the_prompts(monkeypatch, [NTFY_URL, "", ""])

    assert main(["config", "notices"]) == 1

    assert "run `yesmerge config notices` in a terminal of your own, outside Claude Code" in capsys.readouterr().err
    assert prompts == []
    assert notices_file.read_text(encoding="utf-8") == OLD_TEXT
