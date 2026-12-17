"""The text of a stored value as a command or the dashboard prints it: a line of a runner pass, a
stored UTC time in the machine's local time or clock, an age or a duration, a count of
tokens, and a cost."""

import sys
import time
from datetime import UTC, datetime, timedelta

from yesmerge.domain.pricing import Cost

LOCAL_TIME_FORMAT = "%Y-%m-%d %H:%M"
LOCAL_DAY_FORMAT = "%Y-%m-%d"
LOCAL_CLOCK_FORMAT = "%H:%M"
LOCAL_CLOCK_SECONDS_FORMAT = "%H:%M:%S"
#: The precision that `LOCAL_TIME_FORMAT` prints, and of a usage sample's window start and resets.
MINUTE = timedelta(minutes=1)
#: Each unit's size and the decimals it prints, the largest unit first.
_TOKEN_UNITS = ((1_000_000, "M", 1), (1_000, "k", 0))
#: The last character of a cut text.
_CUT_MARK = "…"
#: Each unit of a span's text and its size, the largest unit first.
_SPAN_UNITS = (("d", timedelta(days=1)), ("h", timedelta(hours=1)), ("min", MINUTE))


def cut_text(text: str, length: int) -> str:
    """The text cut at `length` characters, with `…` as the last one and no whitespace before it."""
    return text if len(text) <= length else f"{text[: length - 1].rstrip()}{_CUT_MARK}"


def pass_line(subject: str, text: str, details: str = "") -> None:
    """Print one line of a runner pass, starting with the local time, then the lines of `details`,
    indented. Flush the lines, so that the log of a pass that hangs holds every line before the hang."""
    print(f"{datetime.now(UTC).astimezone():%H:%M} {subject}: {text}")
    for line in details.splitlines():
        print(f"  {line}")
    sys.stdout.flush()


def took_text(started: float) -> str:
    """The seconds since `started`, a reading of `time.monotonic`, such as `took 3.2 s`."""
    return f"took {time.monotonic() - started:.1f} s"


def local_time(moment: datetime) -> str:
    return _local(moment).strftime(LOCAL_TIME_FORMAT)


def local_day(moment: datetime) -> str:
    return _local(moment).strftime(LOCAL_DAY_FORMAT)


def local_clock(moment: datetime, now: datetime) -> str:
    """The local time, with the date when the local day differs from that of `now`."""
    local = _local(moment)
    return local.strftime(LOCAL_CLOCK_FORMAT if local.date() == _local(now).date() else LOCAL_TIME_FORMAT)


def local_clock_seconds(moment: datetime) -> str:
    return _local(moment).strftime(LOCAL_CLOCK_SECONDS_FORMAT)


def span_text(span: timedelta, parts: int) -> str:
    """The span in whole minutes, as its `parts` largest units from the largest unit that is not zero,
    such as `15 d`, `7 h` or `12 min` for one part and `4 d 3 h`, `3 h 0 min` or `34 min` for two. A
    span under a minute, or below zero from clock skew, reads `0 min`."""
    rest = max(span, timedelta()) // MINUTE * MINUTE
    smallest = len(_SPAN_UNITS) - 1
    first = next((index for index, (_, size) in enumerate(_SPAN_UNITS) if rest >= size), smallest)
    words: list[str] = []
    for unit, size in _SPAN_UNITS[first : first + parts]:
        words.append(f"{rest // size} {unit}")
        rest %= size
    return " ".join(words)


def _local(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError(f"{moment} carries no time zone; the store keeps every time in UTC with its offset")
    return moment.astimezone()


def nearest_minute(moment: datetime) -> datetime:
    """`moment` rounded to the nearest minute. The usage endpoint moves a window's start and reset by up to a
    second."""
    return (moment + MINUTE / 2).replace(second=0, microsecond=0)


def next_whole_minute(moment: datetime) -> datetime:
    """`moment` rounded up to the minute, so that no moment of the minute `local_time` prints comes
    before `moment`."""
    floor = moment.replace(second=0, microsecond=0)
    return floor if floor == moment else floor + MINUTE


def tokens_text(count: int) -> str:
    """`52.2 M`, `434 k` or the count itself."""
    for size, unit, decimals in _TOKEN_UNITS:
        if count >= size:
            return f"{count / size:.{decimals}f} {unit}"
    return str(count)


def cost_text(cost: Cost | None) -> str:
    """The priced cost of stored usage, then the tokens of each model the price table has no price
    for. None stands for a work item that stored no usage."""
    if cost is None:
        return "no usage recorded"
    priced = [f"${cost.dollars:,.2f}"] if cost.dollars or not cost.unpriced_tokens else []
    unpriced = [f"{tokens_text(tokens)} {model}" for model, tokens in sorted(cost.unpriced_tokens.items())]
    return ", ".join([*priced, *unpriced])
