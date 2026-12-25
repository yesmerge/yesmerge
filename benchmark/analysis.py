"""The paired analysis of section 3.8 of the design spec: for each claim of section 3.1, the
difference of each block, their mean, a bootstrap interval over the blocks and the two-sided p value
of the sign-flip test. A claim holds when the mean is positive and the p value is at most
`SIGNIFICANCE`. The analysis applies no correction over the claims."""

import itertools
import random
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from benchmark.measures import Measures

SIGNIFICANCE = 0.05
#: The share of the bootstrap's resampled means that the interval holds.
CONFIDENCE = 0.95
BOOTSTRAP_RESAMPLES = 10_000
#: The seed of the bootstrap, so that two reports of the same records print the same interval.
BOOTSTRAP_SEED = 409
#: The arm of YesMerge, which every claim compares with another arm.
YESMERGE = "yesmerge"
BARE = "bare"

#: The measures of the trajectories of one block, by their arm.
Block = Mapping[str, Measures]


def avoided_defects(other: Measures, yesmerge: Measures) -> float:
    return sum(other.defects) - sum(yesmerge.defects)


def extra_price(bare: Measures, yesmerge: Measures) -> float:
    return yesmerge.list_price - bare.list_price


def later_gain(bare: Measures, yesmerge: Measures) -> float:
    """The avoided defects over the second half of the roadmap minus those over the first half."""
    half = len(bare.defects) // 2
    first = sum(bare.defects[:half]) - sum(yesmerge.defects[:half])
    second = sum(bare.defects[half:]) - sum(yesmerge.defects[half:])
    return second - first


@dataclass(frozen=True)
class Claim:
    """One claim of section 3.1: `difference` gives the number of one block from the trajectory of
    `other` and that of `yesmerge`, and a positive number supports the claim."""

    name: str
    statement: str
    other: str
    difference: Callable[[Measures, Measures], float]


#: The primary claim, on the avoided defects, and the claim on the extra list price, whose ratio is
#: the price of a gain.
AVOIDED_CLAIM, PRICE_CLAIM = "H1", "H2"
CLAIMS = (
    Claim(AVOIDED_CLAIM, "avoided defects, bare minus yesmerge", BARE, avoided_defects),
    Claim(PRICE_CLAIM, "extra list price, yesmerge minus bare", BARE, extra_price),
    Claim("H3", "avoided defects, bare-review minus yesmerge", "bare-review", avoided_defects),
    Claim("H4", "avoided defects of bare, second half of the roadmap minus first half", BARE, later_gain),
    Claim("H5", "avoided defects, skills minus yesmerge", "skills", avoided_defects),
)


@dataclass(frozen=True)
class Result:
    """The analysis of one claim: the difference of each block of `blocks`, in their order.
    `interval` is None when a resample makes the statistic unbounded."""

    claim: Claim
    blocks: tuple[int, ...]
    differences: tuple[float, ...]
    mean: float
    interval: tuple[float, float] | None
    p_value: float

    @property
    def holds(self) -> bool:
        return self.mean > 0 and self.p_value <= SIGNIFICANCE


def analysed(claim: Claim, blocks: Sequence[Block]) -> Result | None:
    """The analysis of `claim` over the blocks of `blocks` that hold both of its arms, or None when
    no block holds both."""
    paired = [block for block in blocks if {claim.other, YESMERGE} <= block.keys()]
    if not paired:
        return None
    found = tuple(claim.difference(block[claim.other], block[YESMERGE]) for block in paired)
    return Result(
        claim=claim,
        blocks=tuple(block[YESMERGE].block for block in paired),
        differences=found,
        mean=statistics.fmean(found),
        interval=bootstrap_interval(len(found), lambda picks: statistics.fmean(found[pick] for pick in picks)),
        p_value=sign_flip_p(found),
    )


def sign_flip_p(found: Sequence[float]) -> float:
    """The two-sided p value of the exact sign-flip test: the share of the sign patterns whose mean
    is at least as far from zero as the measured mean."""
    measured = abs(sum(found))
    patterns = list(itertools.product((1, -1), repeat=len(found)))
    extreme = sum(
        1 for signs in patterns if abs(sum(sign * value for sign, value in zip(signs, found, strict=True))) >= measured
    )
    return extreme / len(patterns)


def bootstrap_interval(count: int, statistic: Callable[[Sequence[int]], float | None]) -> tuple[float, float] | None:
    """The percentile interval of `statistic` over resamples of `count` blocks. `statistic` takes the
    indexes of one resample. The interval is None when `statistic` gives None for a resample."""
    generator = random.Random(BOOTSTRAP_SEED)
    values: list[float] = []
    for _ in range(BOOTSTRAP_RESAMPLES):
        value = statistic(generator.choices(range(count), k=count))
        if value is None:
            return None
        values.append(value)
    values.sort()
    tail = (1 - CONFIDENCE) / 2
    return values[int(tail * (len(values) - 1))], values[int((1 - tail) * (len(values) - 1))]


def price_of_gain(avoided: Result, extra: Result) -> tuple[float, tuple[float, float] | None]:
    """The list-price dollars per avoided production defect, and its interval: the mean of the H2
    differences over the mean of the H1 differences. Both results hold the same blocks."""

    def ratio(picks: Sequence[int]) -> float | None:
        denominator = statistics.fmean(avoided.differences[pick] for pick in picks)
        return None if denominator <= 0 else statistics.fmean(extra.differences[pick] for pick in picks) / denominator

    return extra.mean / avoided.mean, bootstrap_interval(len(avoided.differences), ratio)
