"""The reader of the judge's report of `yesmerge challenge designs`: the text for the human, and the
ranked list that the part *Data* gives as data. Also the reader of the shadow run's report, whose
part *Data* gives its ranked list without the reports and the claims."""

import re
from collections.abc import Collection

from pydantic import BaseModel, ValidationError

from yesmerge.domain.direction import ReportRefusedError
from yesmerge.models import FrozenModel
from yesmerge.models.challenges import RankedList, ShadowEntry, ShadowList

#: The heading of the last part of the judge's report, which holds only the block of JSON.
DATA_HEADING = "## Data"
_DATA_HEADING = re.compile(r"^##[ \t]+Data[ \t]*$", re.MULTILINE)
_DATA_BLOCK = re.compile(r"\A\s*```json[ \t]*\n(?P<json>.*)\n```\s*\Z", re.DOTALL)


class JudgeReport(FrozenModel):
    """The judge's report without its part *Data*, and the ranked list of that part."""

    text: str
    ranked: RankedList


def read_judge_report(report: str, letters: Collection[str]) -> JudgeReport:
    """The judge's report, whose last part *Data* holds the ranked list as one block of JSON. The
    reports that the judge read bear `letters`. Refuse a report without the part, data that do not
    fit `RankedList`, ranks other than 1, 2, 3 and on in order, and a letter that no report bears.
    Refuse also claim counts that leave out a report or give one report twice, and a report with no
    text before the part."""
    text, ranked = _text_and_data(report, RankedList)
    _check_ranks([entry.rank for entry in ranked.entries])
    _check_letters(ranked, letters)
    return JudgeReport(text=text, ranked=ranked)


def read_shadow_report(report: str) -> ShadowEntry:
    """The first entry of the shadow run's ranked list, whose last part *Data* holds the list as one
    block of JSON. Refuse the report as `read_judge_report` does, without the letters and the claims."""
    _, ranked = _text_and_data(report, ShadowList)
    _check_ranks([entry.rank for entry in ranked.entries])
    return ranked.entries[0]


def _text_and_data[Data: BaseModel](report: str, data: type[Data]) -> tuple[str, Data]:
    """The text of `report` before its last part *Data*, and the block of JSON of that part as
    `data`. Refuse a report without the part, data that do not fit `data`, and a report with no text
    before the part."""
    headings = list(_DATA_HEADING.finditer(report))
    if not headings:
        raise ReportRefusedError(f"the report holds no part `{DATA_HEADING}`")
    block = _DATA_BLOCK.match(report[headings[-1].end() :])
    if block is None:
        raise ReportRefusedError(f"the part `{DATA_HEADING}` holds no single block of JSON")
    try:
        read = data.model_validate_json(block["json"])
    except ValidationError as error:
        first = error.errors()[0]
        place = ".".join(str(part) for part in first["loc"])
        raise ReportRefusedError(f"the data of the ranked list do not fit at `{place}`: {first['msg']}") from error
    text = report[: headings[-1].start()].strip()
    if not text:
        raise ReportRefusedError(f"the report holds only the part `{DATA_HEADING}`")
    return text, read


def _check_ranks(ranks: list[int]) -> None:
    if ranks != list(range(1, len(ranks) + 1)):
        raise ReportRefusedError(f"the ranks of the entries run {ranks}, not 1, 2, 3 and on in order")


def _check_letters(ranked: RankedList, letters: Collection[str]) -> None:
    for entry in ranked.entries:
        named = [report.letter for report in entry.reports]
        if len(set(named)) != len(named) or not set(named) <= set(letters):
            raise ReportRefusedError(
                f"entry {entry.rank} names the reports {named}, not distinct letters of {sorted(letters)}"
            )
    counted = sorted(counts.letter for counts in ranked.claims)
    if counted != sorted(letters):
        raise ReportRefusedError(f"the claim counts name the reports {counted}, not each of {sorted(letters)} once")
