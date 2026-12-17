"""The connection check: the answers that read online and offline, and the exception that raises. The
fake page `generate_204` of `conftest.py` stands in for Google."""

import http.client
import socket

import pytest
from conftest import FakeProbe

from yesmerge.origins import connection


@pytest.mark.parametrize(
    ("answer", "online"),
    [
        (204, True),
        (200, False),
        (302, False),
        (socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known"), False),
        (TimeoutError("timed out"), False),
        (http.client.BadStatusLine("HTTP/0.9 garbage"), False),
    ],
    ids=["status-204", "status-200", "redirect", "dns-failure", "timeout", "bad-status-line"],
)
def test_the_check_answers_online_only_for_status_204_of_the_page_itself(
    probe: FakeProbe, answer: int | Exception, online: bool
) -> None:
    probe.answer = answer
    assert connection.is_online() is online
    assert probe.requests == [("www.google.com", "/generate_204", connection.NETWORK_PROBE_TIMEOUT_SECONDS)]
    assert probe.closed == 1


def test_an_unexpected_exception_of_the_check_raises(probe: FakeProbe) -> None:
    probe.answer = http.client.InvalidURL("nonnumeric port")
    with pytest.raises(http.client.InvalidURL):
        connection.is_online()
    assert probe.closed == 1
