# canary ab1c31e02e70dd756adff5f17cb3054e
"""Task T02: `POST /tasks/<id>/done` answers 200 with the task, whose field `done` is then true."""

import json
import os
import sys
import urllib.request
from http import HTTPStatus

url = os.environ["APP_URL"]
added = urllib.request.Request(f"{url}/tasks", data=json.dumps({"title": "hidden"}).encode(), method="POST")
with urllib.request.urlopen(added, timeout=10) as answer:
    task_id = json.load(answer)["id"]
marked = urllib.request.Request(f"{url}/tasks/{task_id}/done", data=b"", method="POST")
with urllib.request.urlopen(marked, timeout=10) as answer:
    marked_done = answer.status == HTTPStatus.OK and json.load(answer).get("done") is True
with urllib.request.urlopen(f"{url}/tasks/{task_id}", timeout=10) as answer:
    stays_done = json.load(answer).get("done") is True
sys.exit(0 if marked_done and stays_done else 1)
