"""Each threshold rule of a document that the code applies with a constant names the number of that
constant, `SERIOUS_SCORE`, `HUMAN_SCORE` or `HIGH_RISK_FEATURE_DELTA`. The signal list of `docs/manual.md` names the signals of the
`Signal` type. `test_the_skill_names_each_signal_in_its_part_and_in_order` of `tests/test_direction.py`
ties the signals of the `direction-check` skill to the same type. `RUBRIC.md` keeps the text of its
score scale."""

import re
from pathlib import Path
from typing import get_args

import pytest

from yesmerge.cli.standards import PACKAGE_SKILLS
from yesmerge.domain.complexity import HIGH_RISK_FEATURE_DELTA
from yesmerge.domain.direction import HUMAN_SCORE
from yesmerge.models.challenges import FileSignal, PullRequestSignal
from yesmerge.models.reviews import SERIOUS_SCORE
from yesmerge.prompts import PACKAGE_PROMPTS

DIRECTION_CHECK = PACKAGE_SKILLS / "direction-check" / "SKILL.md"
INDEPENDENT_REVIEW = PACKAGE_SKILLS / "independent-review" / "SKILL.md"
RUBRIC = PACKAGE_SKILLS / "independent-review" / "RUBRIC.md"
ESCALATION_PROMPT = PACKAGE_PROMPTS / "challenger" / "signals" / "escalation.md"
MANUAL = Path(__file__).parents[1] / "docs" / "manual.md"


def one_line(document: Path) -> str:
    """The text of the document with each run of whitespace as one space, so that a rule matches
    across its line breaks."""
    return " ".join(document.read_text(encoding="utf-8").split())


@pytest.mark.parametrize(
    ("document", "rule", "score"),
    [
        # The signal `second-review`, which `second_review_findings` reads.
        (
            DIRECTION_CHECK,
            r"round 2 of stage E holds a finding with the reply \*\*fixed\*\* and a score of (\d+) or more",
            SERIOUS_SCORE,
        ),
        # Round 2 of *Round policy*, which `yesmerge review launch` refuses without such a finding.
        (
            INDEPENDENT_REVIEW,
            r"Run round 2 when round 1 holds an accepted finding that scores (\d+) or",
            SERIOUS_SCORE,
        ),
        # The high-risk PR of *Round policy*, which `is_high_risk` reads.
        (
            INDEPENDENT_REVIEW,
            r"because its feature added (\d+) or more to the cognitive complexity",
            HIGH_RISK_FEATURE_DELTA,
        ),
        (MANUAL, r"raised the source cognitive complexity by (\d+) or more", HIGH_RISK_FEATURE_DELTA),
        # The boundary of a serious finding, which every serious count of the code reads.
        (RUBRIC, r"\| \*\*(\d+)–\d+\*\* \| a real bug or a contract violation", SERIOUS_SCORE),
        # The answer "keep, leave the fix out" that `stored_answer` sends to the human.
        (MANUAL, r"`keep, leave the fix out` on a finding that scores (\d+) or 10", HUMAN_SCORE),
        (
            DIRECTION_CHECK,
            r"`keep, leave the fix out`, on a finding that scores (\d+) or 10, ask the human",
            HUMAN_SCORE,
        ),
        (ESCALATION_PROMPT, r"On a finding that scores (\d+) or 10, this answer stops", HUMAN_SCORE),
    ],
)
def test_each_score_rule_of_a_document_names_the_score_of_its_constant(document: Path, rule: str, score: int) -> None:
    found = re.search(rule, one_line(document))
    assert found is not None, (document.name, rule)
    assert int(found.group(1)) == score


SCORE_SCALE_CHANGE_RULE = "Change these lines only in a PR whose issue asks for a change of the score scale."


@pytest.mark.parametrize(
    "scale_text",
    [
        "| **7–8** | a real bug or a contract violation that tests would not have caught | a bug that no test"
        " catches but an error message shows, a rule of a document that contradicts another rule, an invariant"
        " that nothing enforces, a stored value that can disagree with its source, a name that says something"
        " other than what its value holds |",
        "| **4–6** | code that works and is harder to work with than it needs to be | a function that does three"
        " things, a time without its unit, one decision in two places |",
        "- **7 versus 4**: Score 7 or higher when the defect produces a wrong result, and 4 to 6 when the result"
        " is only awkward.",
        "- **8 or 9**: A wrong result scores 9 or higher when nothing, no test, no error and no log line, would"
        " have reported it.",
        "- **End case**: Score an end-case finding from 4 to 6 when gate 2, Worth it?, found that its problem"
        " cannot occur now.",
    ],
)
def test_the_rubric_keeps_the_text_of_the_score_scale(scale_text: str) -> None:
    assert scale_text in one_line(RUBRIC), SCORE_SCALE_CHANGE_RULE


def test_the_signal_list_of_the_manual_names_each_signal_of_the_type_in_order() -> None:
    found = re.search(r"signals fire on one PR: (.+?)\. \w+ signals fire on one file: (.+?)\.", one_line(MANUAL))
    assert found is not None
    on_a_pull_request, on_a_file = (re.findall(r"`([a-z-]+)`", names) for names in found.groups())
    assert (on_a_pull_request, on_a_file) == (list(get_args(PullRequestSignal)), list(get_args(FileSignal)))
