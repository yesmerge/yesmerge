"""`yesmerge dashboard serve`: the dashboard server on 127.0.0.1. Only `serve` and
`yesmerge inbox --json` import `yesmerge.dashboard`, the one package that imports the web libraries,
each at its run. So no other command and no hook loads them."""

import contextlib
import errno
import socket

from yesmerge.cli.service import DASHBOARD_JOB_NAME, job_name_of_this_process
from yesmerge.cli.watchdog import start_watchdog
from yesmerge.models import YesMergeError

#: The port of the dashboard job that `yesmerge service install` loads.
DEFAULT_PORT = 8010
HOST = "127.0.0.1"
#: How long the port check waits for an answer before it reads the port as free.
_PROBE_SECONDS = 1.0


def serve(port: int) -> int:
    """Serve until the process is stopped. Refuses a port that another process holds. Only the
    dashboard job starts the runner watchdog, so a preview dashboard restarts no runner job and
    sends no notice."""
    listener = bound_socket(port)
    from yesmerge.dashboard.server import run

    if job_name_of_this_process() == DASHBOARD_JOB_NAME:
        start_watchdog()

    print(f"serving the dashboard on http://{HOST}:{port}/", flush=True)
    run(listener)
    return 0


def bound_socket(port: int) -> socket.socket:
    """A socket bound to the port on `HOST`, which the server listens on. Raises, naming the port,
    when another process holds the port."""
    # A connection reaches a listener on `HOST` and one on every address. The bind below refuses
    # only the first, because the socket reuses addresses.
    with (
        contextlib.suppress(ConnectionRefusedError, TimeoutError),
        socket.create_connection((HOST, port), _PROBE_SECONDS),
    ):
        raise YesMergeError(f"port {port} is held by another process")
    listener = socket.socket()
    # As the server's own sockets do, so a restart binds while the old connections still close.
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((HOST, port))
    except OSError as error:
        listener.close()
        if error.errno == errno.EADDRINUSE:
            raise YesMergeError(f"port {port} is held by another process") from error
        raise
    return listener
