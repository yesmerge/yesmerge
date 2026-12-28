"""The connection check: whether this Mac has the internet. The check asks Google's page
`generate_204` over a verified HTTPS connection, and answers online only for its own status 204. A
captive portal answers with a page or a redirect, so the check answers offline behind one. The module
also holds how a failed command prints that it lost its connection."""

from http.client import BadStatusLine, HTTPSConnection

#: The host and the path of the page that answers status 204 to a Mac with the internet.
PROBE_HOST = "www.google.com"
PROBE_PATH = "/generate_204"
#: The status by which the page answers.
ONLINE_STATUS = 204
#: How long each socket operation of the check may take. Offline, the DNS lookup fails at once.
NETWORK_PROBE_TIMEOUT_SECONDS = 5.0
#: The alternatives of a regular expression, without regard to case, for how curl, git and a Go program,
#: such as gh, print a failed name lookup, a timeout or a connection that broke. A Go program prints a
#: lost connection as the quoted URL, then `: unexpected EOF`. The quote keeps out the `unexpected EOF`
#: that gh prints for an incomplete `--jq` expression.
LOST_CONNECTION = (
    r"Could not resolve host|no such host|TLS handshake timeout|i/o timeout|connection timed out"
    r'|operation timed out|connection reset|": unexpected EOF'
)


def is_online() -> bool:
    """Whether `PROBE_HOST` itself answers status 204 to a GET of `PROBE_PATH`, with no redirect
    followed. An `OSError`, such as a DNS, TLS or socket failure or a timeout, and a `BadStatusLine`
    answer offline. Every other exception raises."""
    connection = HTTPSConnection(PROBE_HOST, timeout=NETWORK_PROBE_TIMEOUT_SECONDS)
    try:
        connection.request("GET", PROBE_PATH)
        status = connection.getresponse().status
    except OSError, BadStatusLine:
        return False
    finally:
        connection.close()
    return status == ONLINE_STATUS
