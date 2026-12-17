"""The pure parts of `yesmerge challenge rule`: the document without the rules, the blind order of the
outputs that the judge reads, the judge's answer lines, and the answer lines of the screen's judge."""

import random
import re
from collections.abc import Sequence
from typing import Literal

from yesmerge.domain.direction import ReportRefusedError
from yesmerge.domain.instruction_text import CELL_LINE_BREAK
from yesmerge.models import FrozenModel, YesMergeError

#: What a line that held the rule holds when only a list marker and blanks are left of it.
_EMPTY_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d+\.)?[ \t]*\n?")
#: The end of the rule: its closing mark when the call left the mark out, a sentence end, a table
#: cell end or a `CELL_LINE_BREAK`, and the blanks after the rule, which the removal takes with the rule.
_RULE_END = rf"[.!?]?(?=\s|\||{CELL_LINE_BREAK}|$)[ \t]*"
#: One answer line of the judge: the pair's number, the output that follows the rule more or SAME,
#: and the reason.
_ANSWER_LINE = re.compile(r"^PAIR (\d+): (A|B|SAME) (?:—|-|–) (\S.*?)\s*$", re.MULTILINE)
#: One answer line of the screen's judge: the output's number, the rule's number, whether the output
#: follows the rule, and the reason.
_SCREEN_LINE = re.compile(r"^OUTPUT (\d+) RULE (\d+): (FOLLOWS|BREAKS) (?:—|-|–) (\S.*?)\s*$", re.MULTILINE)

type Output = Literal["A", "B"]
#: What the rule did in one pair: the session with the rule followed it better or worse than the
#: session without the rule, or the two followed it the same.
type Effect = Literal["better", "worse", "same"]
_OUTPUT_OF_ANSWER: dict[str, Output | None] = {"A": "A", "B": "B", "SAME": None}


class BlindPair(FrozenModel):
    """One pair as the judge reads it: its number, and whether output A is the output of the session
    that read the rule."""

    number: int
    rule_in_a: bool


class PairAnswer(FrozenModel):
    """The judge's answer on one pair: the output that follows the rule more, or None when the two
    outputs follow it the same, and why."""

    number: int
    follows_more: Output | None
    reason: str


class ScreenAnswer(FrozenModel):
    """The screen's judge's answer on one output and one rule: whether the output follows the rule,
    and why."""

    output: int
    rule: int
    follows: bool
    reason: str


def without_rule(document: str, rule: str) -> str:
    """`document` with `rule` removed. Any blanks and line breaks may stand between the words of the
    rule, since a document wraps its lines. The rule ends where a sentence, a table cell or an item of
    a table cell before its `<br>` ends, and takes its closing mark along when the call left the mark
    out. A line that holds only a list marker after the removal is removed too. The list marker of a
    cell item stays. A rule that the document holds never, or more than once, is refused."""
    words = rule.split()
    if not words:
        raise YesMergeError("the rule is empty")
    pattern = re.compile(r"\s+".join(re.escape(word) for word in words) + _RULE_END)
    matches = list(pattern.finditer(document))
    if len(matches) != 1:
        raise YesMergeError(
            f"the document holds the rule {len(matches)} times; name a sentence that it holds once: {rule}"
        )
    found = matches[0]
    line_start = document.rfind("\n", 0, found.start()) + 1
    line_end = document.find("\n", found.end())
    line_end = len(document) if line_end == -1 else line_end + 1
    left = document[line_start : found.start()] + document[found.end() : line_end]
    if _EMPTY_ITEM.fullmatch(left):
        left = ""
    return document[:line_start] + left + document[line_end:]


def without_rules(document: str, rules: Sequence[str]) -> str:
    """`document` with each of `rules` removed, one after the other, as `without_rule` says."""
    for rule in rules:
        document = without_rule(document, rule)
    return document


def blind_pairs(numbers: Sequence[int], chance: random.Random) -> list[BlindPair]:
    """The pairs of `numbers`, each with its outputs in an order that `chance` picks."""
    return [BlindPair(number=number, rule_in_a=chance.choice((True, False))) for number in numbers]


def read_answers(report: str, numbers: Sequence[int]) -> list[PairAnswer]:
    """The judge's answer lines, one for each pair of `numbers`, in the order of the pairs. A report
    that misses a pair, answers a pair twice or names a pair that the judge did not read is refused."""
    answers = [
        PairAnswer(number=int(number), follows_more=_OUTPUT_OF_ANSWER[answer], reason=reason)
        for number, answer, reason in _ANSWER_LINE.findall(report)
    ]
    answered = sorted(answer.number for answer in answers)
    if answered != sorted(numbers):
        raise ReportRefusedError(
            f"the judge's report answers the pairs {answered or 'none'}, and not each of the pairs {list(numbers)} once"
        )
    return sorted(answers, key=lambda answer: answer.number)


def read_screen_answers(report: str, outputs: int, rules: int) -> list[ScreenAnswer]:
    """The screen's judge's answer lines, one for each output 1 to `outputs` and each rule 1 to
    `rules`, ordered by rule and then by output. A report that misses a line, answers a line twice or
    names an output or a rule that does not exist is refused."""
    answers = [
        ScreenAnswer(output=int(output), rule=int(rule), follows=answer == "FOLLOWS", reason=reason)
        for output, rule, answer, reason in _SCREEN_LINE.findall(report)
    ]
    answered = sorted((answer.rule, answer.output) for answer in answers)
    expected = [(rule, output) for rule in range(1, rules + 1) for output in range(1, outputs + 1)]
    if answered != expected:
        raise ReportRefusedError(
            f"the judge's report holds {len(answers)} answer lines, and not one line for each of the "
            f"outputs 1 to {outputs} and each of the rules 1 to {rules}"
        )
    return sorted(answers, key=lambda answer: (answer.rule, answer.output))


def output_with_rule(pair: BlindPair) -> Output:
    """The output of the pair that the session with the rule wrote."""
    return "A" if pair.rule_in_a else "B"


def effect(answer: PairAnswer, pair: BlindPair) -> Effect:
    """What the rule did in the pair that `answer` judges."""
    if answer.follows_more is None:
        return "same"
    return "better" if answer.follows_more == output_with_rule(pair) else "worse"


def result_line(effects: Sequence[Effect], rules: int) -> str:
    """The line that the approval request quotes: in how many pairs the `rules` rules changed the
    output, and in which direction."""
    better, worse = effects.count("better"), effects.count("worse")
    followed = "the rule followed it" if rules == 1 else "the rules followed them"
    return (
        f"changed the output in {better + worse} of {len(effects)} pairs: "
        f"the session with {followed} better in {better} and worse in {worse}"
    )


def base_line(effects: Sequence[Effect], base: str) -> str:
    """The result line of a test against the base commit `base`: in how many pairs the document as it
    stands changed the output, and in which direction."""
    better, worse = effects.count("better"), effects.count("worse")
    return (
        f"changed the output in {better + worse} of {len(effects)} pairs: the session with the document as it "
        f"stands followed the rules better than at {base} in {better} and worse in {worse}"
    )


def is_regression(effects: Sequence[Effect]) -> bool:
    """Whether more pairs followed the rules worse than better."""
    return effects.count("worse") > effects.count("better")


def screen_line(answers: Sequence[ScreenAnswer]) -> str:
    """The result of the screen for the answers on one rule: in how many outputs a session without the
    document broke the rule."""
    return f"broken by plain Claude Code in {broken_outputs(answers)} of {len(answers)}"


def broken_outputs(answers: Sequence[ScreenAnswer]) -> int:
    """In how many of the answers on one rule a session without the document broke the rule."""
    return sum(not answer.follows for answer in answers)
