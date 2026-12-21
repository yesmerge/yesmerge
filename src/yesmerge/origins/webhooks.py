"""One POST to a secret URL of a notice service, such as a Slack webhook or an ntfy topic, and the
error that tells a failure that a later post can repair from every other failure."""

import errno
import http.client
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from yesmerge.models import YesMergeError

#: The HTTP status with which a rate limit refuses a post.
_TOO_MANY_REQUESTS = 429
#: The lowest HTTP status of a failure on the service's side.
_FIRST_SERVER_ERROR = 500
#: The errors with which a connection finds no route to the host. Python raises them as a plain
#: `OSError`, and not as a `ConnectionError`.
_NO_ROUTE_ERRNOS = frozenset({errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN})
#: The schemes of the URL of a notice service.
_WEB_SCHEMES = frozenset({"http", "https"})
#: A character that `http.client` refuses in a URL, a space or a control character. Its error then
#: quotes the URL's path, which holds the secret.
_REFUSED_URL_CHARACTER = re.compile(r"[\x00-\x20\x7f]")


class RetryLaterError(YesMergeError):
    """A failed post that a later post can get through without a change by a person: no connection to
    the service's host, a timeout, a failure on the service's side or the service's rate limit."""


@dataclass(frozen=True)
class WebhookPost:
    """One post. `url` is the service's secret, so no error names it."""

    #: What the errors call the URL, such as "the Slack webhook".
    subject: str
    #: The host of the service. A failed connection to this host is a failure of the network or of
    #: the service, and never a mistyped host in the setting.
    service_host: str
    url: str
    body: bytes
    headers: dict[str, str]


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Follow no redirect, so that a 3xx answer raises `HTTPError`. Slack answers a webhook path
    that Slack does not know with a 302 to a page, and a followed redirect would read as a sent
    line."""

    def redirect_request(self, *_arguments: object, **_keywords: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_RefuseRedirect)


def is_web_address(url: str, host: str | None) -> bool:
    """Whether `url` is an http or https URL with a host and without a character that `http.client`
    refuses, and names `host` when `host` is not None. A URL that `urlsplit` cannot split, such as one
    with an unmatched IPv6 bracket, is no web address."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    allowed = _REFUSED_URL_CHARACTER.search(url) is None
    return allowed and parts.scheme in _WEB_SCHEMES and bool(parts.hostname) and host in {None, parts.hostname}


def post(webhook: WebhookPost, timeout: float) -> None:
    """Send the post. A failed post or a redirect raises `YesMergeError`, which never names the URL. A
    failure that a later post can repair raises `RetryLaterError`."""
    try:
        request = urllib.request.Request(webhook.url, data=webhook.body, headers=webhook.headers, method="POST")
    except ValueError as error:
        raise YesMergeError(f"{webhook.subject} holds no http or https URL") from error
    try:
        with _OPENER.open(request, timeout=timeout):
            pass
    except (OSError, http.client.HTTPException) as error:
        failure = RetryLaterError if _later_post_can_repair(error, webhook) else YesMergeError
        raise failure(f"{webhook.subject} took no line: {error}") from error


def _later_post_can_repair(error: OSError | http.client.HTTPException, webhook: WebhookPost) -> bool:
    """Whether a later post can get through: a rate limit, a 5xx status, or a lost connection to the
    service's host. A lost connection is a failed host lookup, no route to the host, a refused, reset
    or cut connection, or a timeout. A failed certificate check, a malformed port and a URL scheme
    without a handler are not lost connections."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code == _TOO_MANY_REQUESTS or error.code >= _FIRST_SERVER_ERROR
    if urllib.parse.urlsplit(webhook.url).hostname != webhook.service_host:
        return False
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, socket.gaierror | ConnectionError | TimeoutError):
        return True
    return isinstance(reason, OSError) and reason.errno in _NO_ROUTE_ERRNOS
