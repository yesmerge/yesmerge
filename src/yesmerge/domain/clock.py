"""The bounds of the local day: a day's count starts at local midnight, in the time zone of the
machine."""

from datetime import date, datetime, time, timedelta


def local_day_start(moment: datetime) -> datetime:
    """The local midnight that starts the day of `moment`."""
    return local_midnight(moment.astimezone().date())


def next_local_day_start(moment: datetime) -> datetime:
    """The local midnight that ends the day of `moment`."""
    return local_midnight(moment.astimezone().date() + timedelta(days=1))


def local_midnight(day: date) -> datetime:
    """The local midnight that starts `day`."""
    return datetime.combine(day, time()).astimezone()
