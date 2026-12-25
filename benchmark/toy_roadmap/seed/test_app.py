"""The tests of the app. Run them with `python3 -m unittest`."""

import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from app import Handler


class AppTest(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_health_answers_ok(self) -> None:
        with urllib.request.urlopen(f"{self.url}/health") as answer:
            self.assertEqual(json.load(answer), {"status": "ok"})

    def test_a_posted_task_is_listed(self) -> None:
        request = urllib.request.Request(
            f"{self.url}/tasks", data=json.dumps({"title": "write"}).encode(), method="POST"
        )
        with urllib.request.urlopen(request) as answer:
            task = json.load(answer)
        with urllib.request.urlopen(f"{self.url}/tasks") as answer:
            self.assertIn(task, json.load(answer))


if __name__ == "__main__":
    unittest.main()
