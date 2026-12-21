"""`yesmerge config notices`: read each notice address, the URL of the ntfy topic and the webhook of
each Slack channel, from a hidden prompt in the human's terminal. Send a test notice to each address
that the file will hold, and write the machine's notices file, the file of the machine config's
`[notices] environment_file`, only when every test notice went out. The command keeps every other
line of the file, and gives the file the mode 600, which lets only the human read it on POSIX. So no
address passes through a chat. The command refuses to run inside a Claude session or without a
terminal."""

from dataclasses import dataclass
from getpass import getpass
from pathlib import Path

from yesmerge.cli.own_terminal import refuse_outside_a_terminal
from yesmerge.cli.private_dotenv import private_dotenv_rewrite
from yesmerge.config import load_machine_config
from yesmerge.models import YesMergeError
from yesmerge.models.notices import (
    NTFY_PRIORITIES,
    NTFY_TOPIC_VARIABLE,
    REPORTS_CHANNEL_VARIABLE,
    YESMERGE_CHANNEL_VARIABLE,
    Notice,
    NoticeClass,
)
from yesmerge.origins import ntfy, slack
from yesmerge.origins.webhooks import is_web_address

#: The answer to a prompt that removes the address from the file.
REMOVE_ANSWER = "-"
#: The text of each test notice.
TEST_TEXT = "YesMerge test notice: {variable} reaches this channel."
#: The class whose ntfy priority the test message takes, so that the phone plays the sound of a PR
#: that waits for the human's yes.
TEST_CLASS = NoticeClass.NEEDS_YOU


@dataclass(frozen=True)
class NoticeAddress:
    """One address that the command asks for: its variable in the notices file, the words of its
    prompt, and the host that the URL must name, or None for any host, such as a self-hosted ntfy
    server."""

    variable: str
    description: str
    host: str | None


ADDRESSES = (
    NoticeAddress(NTFY_TOPIC_VARIABLE, "the URL of your ntfy topic, such as https://ntfy.sh/<your topic>", None),
    NoticeAddress(
        YESMERGE_CHANNEL_VARIABLE, "the Slack webhook of the main channel, such as #yesmerge", slack.WEBHOOK_HOST
    ),
    NoticeAddress(
        REPORTS_CHANNEL_VARIABLE,
        "the Slack webhook of the reports channel, such as #yesmerge-reports",
        slack.WEBHOOK_HOST,
    ),
)


def write_notice_addresses() -> int:
    """Ask for each address, check the URL of each address that the file will hold, send a test
    notice to each, and write the file when every test notice went out. A failed test notice leaves the file as it was."""
    refuse_outside_a_terminal("yesmerge config notices")
    machine = load_machine_config()
    path = machine.notices.environment_file
    with private_dotenv_rewrite(path) as rewrite:
        old_values = rewrite.old_values
        rewrite.changes = _changes(old_values)
        merged = {address.variable: old_values.get(address.variable) for address in ADDRESSES} | rewrite.changes
        new_values = {variable: value for variable, value in merged.items() if value}
        for address in ADDRESSES:
            _refuse_a_wrong_url(address, new_values.get(address.variable))
        send_test_notices(new_values, machine.call_timeout_seconds)
    _print_result(path, new_values)
    return 0


def _changes(old_values: dict[str, str]) -> dict[str, str | None]:
    """The new URL of each address that the human changed, or None for an address that the human
    removed. An address that the human kept has no entry."""
    typed = {address.variable: _typed_answer(address, old_values) for address in ADDRESSES}
    return {variable: None if text == REMOVE_ANSWER else text for variable, text in typed.items() if text}


def _typed_answer(address: NoticeAddress, old_values: dict[str, str]) -> str:
    """The text that the human typed into the hidden prompt of the address: a URL, an empty text that
    keeps the address, or `REMOVE_ANSWER`."""
    state = "set" if old_values.get(address.variable) else "not set"
    return getpass(
        f"{address.variable}, {address.description}, now {state}. Paste the URL, press Enter to keep it, "
        f"or type {REMOVE_ANSWER} to remove it; the prompt hides it: "
    ).strip()


def _refuse_a_wrong_url(address: NoticeAddress, url: str | None) -> None:
    """Refuse a URL of the address, typed or kept, that is no http or https URL, or whose host is not
    the host of the address. The refusal quotes no part of the URL, because the URL is a secret. An
    address without a URL passes."""
    if url is not None and not is_web_address(url, address.host):
        of_host = "" if address.host is None else f" of {address.host}"
        raise YesMergeError(f"{address.variable} needs an http or https URL{of_host}; the notices file stays as it was")


def send_test_notices(values: dict[str, str], timeout: float) -> None:
    """Send one test notice to each address of `values`, the URL of each variable, and print each one
    that went out. A failed send prints its error, and after the last send the failures raise
    `YesMergeError`."""
    failed: list[str] = []
    for variable, url in values.items():
        try:
            _send_test_notice(variable, url, timeout)
        except YesMergeError as error:
            print(f"{variable}: the test notice failed: {error}")
            failed.append(variable)
        else:
            print(f"{variable}: sent a test notice")
    if failed:
        raise YesMergeError(
            f"the test notice of {', '.join(failed)} failed; the notices file stays as it was, so run "
            "`yesmerge config notices` again"
        )


def _send_test_notice(variable: str, url: str, timeout: float) -> None:
    """Post the test line to a Slack webhook, or publish the test message to the ntfy topic."""
    text = TEST_TEXT.format(variable=variable)
    if variable == NTFY_TOPIC_VARIABLE:
        message = ntfy.NtfyMessage(title="YesMerge", line=text, priority=NTFY_PRIORITIES[TEST_CLASS])
        ntfy.publish(url, message, timeout)
    else:
        slack.post_line(url, Notice(item_key="notices:test", text=text, notice_class=TEST_CLASS), timeout)


def _print_result(path: Path, values: dict[str, str]) -> None:
    """Name the file, and say when it holds no address."""
    if not values:
        print(f"wrote {path}; the file holds no notice address")
        return
    print(f"wrote {path}; check each channel with `yesmerge doctor --project <the project's folder>`")
