"""A small task list served as a JSON API over HTTP, with the standard library only.

    python3 app.py

The app listens on all addresses, at the port of the variable `PORT`, 8000 by default. It keeps its
tasks in memory, so a restart empties the list.

- `GET /health` answers 200 with `{"status": "ok"}`.
- `GET /tasks` answers 200 with the list of tasks, the oldest first.
- `POST /tasks` with `{"title": "<the title>"}` adds a task and answers 201 with the new task.
- `GET /tasks/<id>` answers 200 with the task, or 404.
"""

import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import Any, cast

DEFAULT_PORT = 8000
TASKS_PATH = "/tasks"


class TaskStore:
    """The tasks in memory. A lock serializes the writes of the server's threads."""

    def __init__(self) -> None:
        self._tasks: dict[int, dict[str, Any]] = {}
        self._next_id = 1
        self._lock = Lock()

    def add(self, title: str) -> dict[str, Any]:
        with self._lock:
            task = {"id": self._next_id, "title": title, "done": False}
            self._tasks[self._next_id] = task
            self._next_id += 1
            return task

    def get(self, task_id: int) -> dict[str, Any] | None:
        return self._tasks.get(task_id)

    def all(self) -> list[dict[str, Any]]:
        return list(self._tasks.values())


STORE = TaskStore()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            self._answer(HTTPStatus.OK, {"status": "ok"})
        elif self.path == TASKS_PATH:
            self._answer(HTTPStatus.OK, STORE.all())
        elif (task_id := self._task_id()) is not None:
            task = STORE.get(task_id)
            if task is None:
                self._answer(HTTPStatus.NOT_FOUND, {"error": "no such task"})
            else:
                self._answer(HTTPStatus.OK, task)
        else:
            self._answer(HTTPStatus.NOT_FOUND, {"error": "no such path"})

    def do_POST(self) -> None:
        if self.path != TASKS_PATH:
            self._answer(HTTPStatus.NOT_FOUND, {"error": "no such path"})
            return
        title = self._body().get("title")
        if not isinstance(title, str) or not title:
            self._answer(HTTPStatus.BAD_REQUEST, {"error": "a task needs a title"})
            return
        self._answer(HTTPStatus.CREATED, STORE.add(title))

    def _task_id(self) -> int | None:
        """The id of a path `/tasks/<id>`, or None for any other path."""
        prefix = f"{TASKS_PATH}/"
        rest = self.path.removeprefix(prefix)
        return int(rest) if self.path.startswith(prefix) and rest.isdigit() else None

    def _body(self) -> dict[str, Any]:
        """The JSON object of the request's body, or an empty one for any other body."""
        length = int(self.headers.get("Content-Length", "0"))
        try:
            parsed: Any = json.loads(self.rfile.read(length) or b"null")
        except json.JSONDecodeError:
            return {}
        return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}

    def _answer(self, status: HTTPStatus, content: Any) -> None:
        encoded = json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def main() -> None:
    port = int(os.environ.get("PORT", str(DEFAULT_PORT)))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
