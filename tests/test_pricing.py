from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.domain.model_prices import MODEL_PRICES
from yesmerge.domain.model_roles import MODEL_OF_ROLE
from yesmerge.domain.pricing import HOUR, RATE_WINDOW, ExchangeRates, Rates, cost_of
from yesmerge.models.usage import Sample, TokenCounts, TokenPrices, UsageAttribution, UsageByModel

OPUS = "claude-opus-5-5"


@pytest.mark.parametrize(
    ("usage", "dollars", "unpriced_tokens"),
    [
        ({}, 0.0, {}),
        (
            {OPUS: TokenCounts(input=1_000_000, output=2_000_000, cache_write=1_000_000, cache_read=10_000_000)},
            15 + 150 + 18.75 + 15,
            {},
        ),
        (
            {
                OPUS: TokenCounts(input=500_000),
                "claude-new": TokenCounts(input=3, output=4, cache_write=5, cache_read=6),
            },
            7.5,
            {"claude-new": 18},
        ),
    ],
    ids=["no-usage", "every-kind", "a-model-without-a-price"],
)
@pytest.mark.usefixtures("pinned_opus_price")
def test_the_cost_prices_each_kind_and_counts_the_tokens_of_a_model_without_a_price(
    usage: UsageByModel, dollars: float, unpriced_tokens: dict[str, int]
) -> None:
    cost = cost_of(usage)
    assert cost.dollars == pytest.approx(dollars)
    assert cost.unpriced_tokens == unpriced_tokens


def test_the_model_of_every_role_has_a_price() -> None:
    assert set(MODEL_OF_ROLE.values()) <= MODEL_PRICES.keys()


#: The hour of the rows of the rate tests. Its window runs from 2026-09-27 13:00 to 2026-09-28 13:00 UTC.
ROW_HOUR = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
WINDOW_START = ROW_HOUR + HOUR - RATE_WINDOW
FABLE = "claude-fable-5-1"
WEEK_START = datetime(2026, 9, 24, 1, 0, tzinfo=UTC)


@pytest.fixture
def one_dollar_a_million(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every kind of token of Opus and of Fable costs $1 per million."""
    for model in (OPUS, FABLE):
        monkeypatch.setitem(MODEL_PRICES, model, TokenPrices(input=1, output=1, cache_write=1, cache_read=1))


def sample(at: datetime, week: float, fable: float | None = None, week_start: datetime = WEEK_START) -> Sample:  # noqa: PLR0913
    return Sample(
        at=at,
        seven_day_percent=week,
        seven_day_resets_at=week_start + timedelta(weeks=1),
        window_started_at=week_start,
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=fable,
    )


def dollars(amount: float) -> TokenCounts:
    """Tokens that cost `amount` at a dollar a million."""
    return TokenCounts(input=round(amount * 1_000_000))


def row(model: str, amount: float, at: datetime = ROW_HOUR + timedelta(minutes=15)) -> UsageAttribution:
    return UsageAttribution(
        message_id="m-1",
        session_id="s-1",
        file_created_at=at,
        at=at,
        model=model,
        cwd="/src/widget",
        input=round(amount * 1_000_000),
        output=0,
        cache_write=0,
        cache_read=0,
    )


#: The week rises 4 points in the window, and Fable rises 4 points, which are 2 points of the week.
RISING = [
    sample(WINDOW_START - timedelta(hours=3), 20.0, 2.0),
    sample(WINDOW_START + timedelta(minutes=30), 21.0, 2.0),
    sample(ROW_HOUR + timedelta(minutes=30), 25.0, 6.0),
]
#: $4 of Opus and $8 of Fable in the row's hour, and $100 of Opus in the hour before the window.
SPEND = {
    ROW_HOUR: {OPUS: dollars(4), FABLE: dollars(8)},
    WINDOW_START - HOUR: {OPUS: dollars(100)},
}


@pytest.mark.usefixtures("one_dollar_a_million")
def test_the_general_rate_leaves_out_the_fable_share_and_the_fable_rate_reads_the_fable_pool() -> None:
    rates = ExchangeRates(RISING, SPEND)
    # The general rate: 4 points minus the 2 of Fable, over $4. The Fable rate: 2 points over $8.
    assert rates.rates_of_hour(ROW_HOUR) == Rates(fable=0.25, general=0.5)
    assert rates.week_percent(row(OPUS, 2.0)) == pytest.approx(1.0)
    assert rates.week_percent(row(FABLE, 4.0)) == pytest.approx(1.0)
    assert rates.week_percent(row("claude-new", 4.0)) is None


@pytest.mark.usefixtures("one_dollar_a_million")
def test_a_reset_inside_the_window_adds_the_newest_percentage_of_the_new_week() -> None:
    new_week = WEEK_START + timedelta(weeks=1)
    samples = [
        sample(WINDOW_START - timedelta(hours=1), 80.0),
        sample(WINDOW_START + timedelta(hours=1), 90.0),
        sample(WINDOW_START + timedelta(hours=5), 95.0),
        sample(WINDOW_START + timedelta(hours=7), 1.0, week_start=new_week),
        sample(ROW_HOUR, 3.0, week_start=new_week),
    ]
    # 95 minus 90 before the reset, and 3 after it, over $8.
    assert ExchangeRates(samples, {ROW_HOUR: {OPUS: dollars(8)}}).rates_of_hour(ROW_HOUR).general == 1.0


@pytest.mark.usefixtures("one_dollar_a_million")
def test_week_starts_less_than_an_hour_apart_name_one_week() -> None:
    samples = [
        sample(WINDOW_START - timedelta(hours=1), 20.0, week_start=WEEK_START - timedelta(seconds=0.4)),
        sample(WINDOW_START + timedelta(hours=4), 21.0, week_start=WEEK_START + timedelta(seconds=0.46)),
        sample(WINDOW_START + timedelta(hours=9), 23.0, week_start=WEEK_START),
        sample(WINDOW_START + timedelta(hours=23), 26.0, week_start=WEEK_START - timedelta(seconds=0.2)),
    ]
    # 26 minus 21 in one week, over $5. The sample before the window only opens the window.
    assert ExchangeRates(samples, {ROW_HOUR: {OPUS: dollars(5)}}).rates_of_hour(ROW_HOUR).general == 1.0


@pytest.mark.parametrize(
    ("samples", "spend"),
    [
        (RISING[1:], SPEND),
        (RISING, {WINDOW_START - HOUR: {OPUS: dollars(100)}}),
        ([sample(moment.at, 20.0) for moment in RISING], SPEND),
        ([], SPEND),
        (RISING[:1], SPEND),
    ],
    ids=[
        "oldest-sample-younger-than-the-window",
        "no-dollars-in-the-window",
        "no-rise",
        "no-sample",
        "no-sample-in-the-window",
    ],
)
@pytest.mark.usefixtures("one_dollar_a_million")
def test_no_rate_exists(samples: list[Sample], spend: dict[datetime, UsageByModel]) -> None:
    rates = ExchangeRates(samples, spend)
    assert rates.rates_of_hour(ROW_HOUR) == Rates(fable=None, general=None)
    assert rates.week_percent(row(OPUS, 2.0)) is None


@pytest.mark.usefixtures("one_dollar_a_million")
def test_a_sample_at_the_end_of_the_hour_closes_the_window() -> None:
    samples = [sample(WINDOW_START, 20.0), sample(ROW_HOUR + HOUR, 25.0)]
    # 25 minus 20 over $5: the sample at the end of the hour measures the spend of the hour.
    assert ExchangeRates(samples, {ROW_HOUR: {OPUS: dollars(5)}}).rates_of_hour(ROW_HOUR).general == 1.0
