"""The bounds of the local day."""

from datetime import UTC, datetime

import pytest
from platform_marks import only_on_posix

from yesmerge.domain.clock import local_day_start


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize(
    ("moment", "midnight"),
    [
        (datetime(2026, 9, 26, 20, 59, tzinfo=UTC), datetime(2026, 9, 25, 21, 0, tzinfo=UTC)),
        (datetime(2026, 9, 26, 21, 0, tzinfo=UTC), datetime(2026, 9, 26, 21, 0, tzinfo=UTC)),
        (datetime(2026, 10, 25, 12, 0, tzinfo=UTC), datetime(2026, 10, 24, 21, 0, tzinfo=UTC)),
        # The C runtime of Windows reads from `TZ` only a fixed offset or the summer time of the US, so
        # the end of summer time in Jerusalem exists only on POSIX.
        pytest.param(
            datetime(2026, 10, 25, 23, 0, tzinfo=UTC), datetime(2026, 10, 25, 22, 0, tzinfo=UTC), marks=only_on_posix
        ),
    ],
    ids=["before-local-midnight", "at-local-midnight", "the-day-summer-time-ends", "the-day-after"],
)
def test_the_local_day_starts_at_local_midnight(moment: datetime, midnight: datetime) -> None:
    assert local_day_start(moment) == midnight
