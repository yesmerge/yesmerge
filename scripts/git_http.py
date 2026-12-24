"""A local server of git's smart HTTP protocol, for the phase `upgrade` of `scripts/platform_check.py`.

`claude plugin marketplace add` refuses a local path or a `file://` address with a tag after `#`. It
takes an `http://` address, which it clones shallow, and git's dumb HTTP protocol refuses a shallow
clone. So this server hands each request to `git http-backend`, which speaks the smart protocol,
without the web server that git's documentation names."""

import os
import subprocess
import threading
import urllib.parse
from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

#: The address on which the server listens. Port 0 lets the operating system choose a free port.
LOOPBACK = "127.0.0.1"
#: How long one run of `git http-backend` may take.
BACKEND_TIMEOUT_SECONDS = 120
#: The line end of the headers of a CGI answer, and the blank line that ends them.
_HEADER_END = b"\r\n\r\n"
_LINE_END = "\r\n"
#: The header of a CGI answer that holds the HTTP status, such as `404 Not Found`.
_STATUS_HEADER = "status"


class _BackendHandler(BaseHTTPRequestHandler):
    """Answers each GET and each POST of a git client with the answer of `git http-backend` for the
    repositories below `root`."""

    def __init__(self, *arguments: object, root: Path) -> None:
        self.root = root
        super().__init__(*arguments)  # type: ignore[arg-type]

    def do_GET(self) -> None:  # noqa: N802 -- the name that BaseHTTPRequestHandler calls
        self._answer()

    def do_POST(self) -> None:  # noqa: N802 -- the name that BaseHTTPRequestHandler calls
        self._answer()

    def log_message(self, format: str, *arguments: object) -> None:  # noqa: A002 -- the name of the base method
        """Log no request: a clone makes three, and the phase prints only its cases."""

    def _answer(self) -> None:
        """Run `git http-backend` for the request, and send its answer. A git client sends a body without
        `Content-Length` only above its `http.postBuffer` of 1 MiB, which a clone of one tag stays below."""
        address = urllib.parse.urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        variables = {
            "GIT_PROJECT_ROOT": str(self.root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "REQUEST_METHOD": self.command,
            "PATH_INFO": address.path,
            "QUERY_STRING": address.query,
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(len(body)),
            "REMOTE_ADDR": LOOPBACK,
            "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
            "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
        }
        result = subprocess.run(
            ["git", "http-backend"],
            input=body,
            capture_output=True,
            env={**os.environ, **variables},
            timeout=BACKEND_TIMEOUT_SECONDS,
            check=True,
        )
        status, headers, payload = cgi_answer(result.stdout)
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def cgi_answer(output: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
    """The HTTP status, the headers and the body of the CGI answer `output`. An answer without the
    header `Status` has the status 200."""
    head, _, payload = output.partition(_HEADER_END)
    status = HTTPStatus.OK.value
    headers = list[tuple[str, str]]()
    for line in head.decode("ascii").split(_LINE_END):
        name, _, value = line.partition(":")
        if name.lower() == _STATUS_HEADER:
            status = int(value.split()[0])
        elif name:
            headers.append((name, value.strip()))
    return status, headers, payload


@contextmanager
def served(root: Path) -> Generator[str]:
    """Serve the git repositories below `root` on a free port of the loopback address, and yield the
    address of `root`, such as `http://127.0.0.1:52144`. A repository `<root>/market.git` then has the
    address `<the yielded address>/market.git`."""
    server = ThreadingHTTPServer((LOOPBACK, 0), partial(_BackendHandler, root=root))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{LOOPBACK}:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
