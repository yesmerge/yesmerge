"""The cost of stored usage, priced from the table of `yesmerge.domain.model_prices`,
and the exchange rates from dollars to week-percent."""

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import pairwise

from yesmerge.domain.model_prices import MODEL_PRICES
from yesmerge.models import FrozenModel
from yesmerge.models.usage import Sample, TokenCounts, UsageAttribution, UsageByModel

#: The price table gives each price per this many tokens.
TOKENS_PER_PRICE = 1_000_000
FABLE_MODEL_PREFIX = "claude-fable"
#: The Fable models draw on their own pool, which is this share of the weekly limit.
FABLE_POOL_SHARE = 0.5
#: A row's rates read the samples and the dollars of this span, which ends at the end of the row's UTC hour.
RATE_WINDOW = timedelta(hours=24)
HOUR = timedelta(hours=1)
#: The usage endpoint moves the start of a week by up to a second between samples, so two samples whose
#: week starts lie less than this apart belong to one week.
WEEK_START_TOLERANCE = timedelta(hours=1)


class Cost(FrozenModel):
    """The price of the usage of the models the price table prices, and the tokens of every other
    model, which have no price."""

    dollars: float
    unpriced_tokens: dict[str, int]


class Rates(FrozenModel):
    """The week-percent of one dollar of list price, of the Fable models and of every other model."""

    fable: float | None
    general: float | None


def cost_of(usage: UsageByModel) -> Cost:
    dollars = 0.0
    unpriced_tokens: dict[str, int] = {}
    for model, counts in usage.items():
        priced = dollars_of(model, counts)
        if priced is None:
            unpriced_tokens[model] = counts.total
        else:
            dollars += priced
    return Cost(dollars=dollars, unpriced_tokens=unpriced_tokens)


def summed_usage(usages: Iterable[UsageByModel]) -> UsageByModel:
    """The token counts of the usages, added up by model."""
    total: UsageByModel = {}
    for usage in usages:
        for model, counts in usage.items():
            total[model] = total.get(model, TokenCounts()) + counts
    return total


def dollars_of(model: str, counts: TokenCounts) -> float | None:
    """The list price of `counts` of `model`, or None when the price table has no price for `model`."""
    if (price := MODEL_PRICES.get(model)) is None:
        return None
    priced = (
        counts.input * price.input
        + counts.output * price.output
        + counts.cache_write * price.cache_write
        + counts.cache_read * price.cache_read
    )
    return priced / TOKENS_PER_PRICE


def is_fable(model: str) -> bool:
    return model.startswith(FABLE_MODEL_PREFIX)


def hour_of(moment: datetime) -> datetime:
    """The start of the UTC hour that holds `moment`."""
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


class ExchangeRates:
    """The two rates of each UTC hour, computed when read from every stored Claude sample, the oldest
    first, and from the tokens of the attribution rows of each UTC hour, by the hour's start."""

    def __init__(self, samples: Sequence[Sample], usage_by_hour: Mapping[datetime, UsageByModel]) -> None:
        self._samples, self._sample_times = samples, [sample.at for sample in samples]
        #: The dollars of each hour, of the Fable models and of every other model, by the hour and `is_fable`.
        self._dollars: defaultdict[tuple[datetime, bool], float] = defaultdict(float)
        for hour, usage in usage_by_hour.items():
            for model, counts in usage.items():
                self._dollars[hour, is_fable(model)] += dollars_of(model, counts) or 0.0
        self._rates: dict[datetime, Rates] = {}

    def week_percent(self, row: UsageAttribution) -> float | None:
        """The row's dollars times its model's rate at its hour. None without a price or a rate."""
        dollars = dollars_of(row.model, row.counts)
        rates = self.rates_of_hour(hour_of(row.at))
        rate = rates.fable if is_fable(row.model) else rates.general
        return None if dollars is None or rate is None else dollars * rate

    def rates_of_hour(self, hour: datetime) -> Rates:
        """The rates of the window that ends at the end of `hour`."""
        if hour not in self._rates:
            self._rates[hour] = self._window_rates(hour + HOUR)
        return self._rates[hour]

    def _window_rates(self, end: datetime) -> Rates:
        start = end - RATE_WINDOW
        if not self._samples or self._samples[0].at > start:
            return Rates(fable=None, general=None)
        window = self._samples[bisect_left(self._sample_times, start) : bisect_right(self._sample_times, end)]
        week = _increase(window, lambda sample: sample.seven_day_percent)
        fable = FABLE_POOL_SHARE * _increase(window, lambda sample: sample.fable_percent or 0.0)
        hours = _hours(start, end)
        return Rates(
            fable=_rate(fable, sum(self._dollars.get((hour, True), 0.0) for hour in hours)),
            general=_rate(week - fable, sum(self._dollars.get((hour, False), 0.0) for hour in hours)),
        )


def _increase(window: Sequence[Sample], percent: Callable[[Sample], float]) -> float:
    """The newest percentage of the window minus its oldest. A weekly reset inside the window starts
    the percentage again at 0, so the newest percentage of each week before the newest week adds too."""
    if not window:
        return 0.0
    last_of_earlier_weeks = [
        earlier
        for earlier, later in pairwise(window)
        if later.window_started_at - earlier.window_started_at >= WEEK_START_TOLERANCE
    ]
    return sum(map(percent, last_of_earlier_weeks)) + percent(window[-1]) - percent(window[0])


def _rate(increase: float, dollars: float) -> float | None:
    return increase / dollars if increase > 0 and dollars > 0 else None


def _hours(start: datetime, end: datetime) -> list[datetime]:
    """The start of each hour from `start` up to `end`."""
    return [start + count * HOUR for count in range(math.ceil((end - start) / HOUR))]
