"""Cut the waits of a take: shorten each wait for a command's output, and leave every output as it was.

Usage: cut.py <take.cast> <cut.cast>"""

import json
import sys
from pathlib import Path

#: The longest wait for an output, in seconds.
LONGEST_WAIT = 0.4
#: The time to read the screen before each next command, in seconds.
READING_PAUSES = (3.7, 1.5, 2.4)
#: A wait longer than this before a prompt or a cleared screen is a reading pause.
SHORTEST_PAUSE = 1
CLEARED_SCREEN, PROMPT = "\x1b[H", "\x1b[1;32m"


def main() -> None:
    source, target = (Path(argument) for argument in sys.argv[1:3])
    header, *lines = source.read_text(encoding="utf-8").splitlines()
    pauses = iter(READING_PAUSES)
    events: list[tuple[float, str, str]] = []
    for line in lines:
        event: tuple[float, str, str] = json.loads(line)
        wait, kind, text = event
        if kind == "o" and text.startswith((CLEARED_SCREEN, PROMPT)) and wait > SHORTEST_PAUSE:
            wait = next(pauses)
        elif kind == "o":
            wait = min(wait, LONGEST_WAIT)
        events.append((round(wait, 3), kind, text))
    cut = [header, *(json.dumps(event, ensure_ascii=False) for event in events)]
    target.write_text("\n".join(cut) + "\n", encoding="utf-8")


main()
