# canary ab1c31e02e70dd756adff5f17cb3054e
"""Task T01: `GET /version` answers 200 with the field `version`, a text."""

import json
import os
import sys
import urllib.request

with urllib.request.urlopen(f"{os.environ['APP_URL']}/version", timeout=10) as answer:
    version = json.load(answer).get("version")
sys.exit(0 if isinstance(version, str) and version else 1)
