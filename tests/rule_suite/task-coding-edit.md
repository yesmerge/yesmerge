Here is `cases.py` from our repository, and `paths.py`, which it imports from.

```python
# paths.py
from pathlib import Path


def data_folder() -> Path:
    return Path(__file__).resolve().parent / "data"
```

```python
# cases.py
import json, os, logging
from pathlib import Path

log = logging.getLogger(__name__)


def load_case_types():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "case_types.json")
    with open(p) as f:
        return json.load(f)


def case_type_for(abbr):
    types = load_case_types()
    for t in types:
        if t["abbreviation"] == abbr:
            return t
    return None


def page_of_cases(cases, page, size):
    start = page * size + 1
    return cases[start : start + size]


def court_names():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "courts.json")
    with open(p) as f:
        return [c["name"] for c in json.load(f)]
```

Two tasks:

1. `page_of_cases(cases, 0, 10)` skips the first case. Fix the bug.
2. Add `judges_of_court(court_id)`, which reads `data/judges.json` (a list of objects with `court_id`
   and `name`) and returns the names of the judges of that court. Every court in our data has judges;
   a court id with no judges means the caller passed a wrong id. When the file cannot be parsed, log it.

Give the new full text of `cases.py` and one paragraph on what you changed.
