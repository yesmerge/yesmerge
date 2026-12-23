"""The reader of the judge's report: the text for the human, and the ranked list of the part Data. Also
the reader of the shadow run's report: the first entry of its ranked list."""

import json

import pytest

from yesmerge.domain.direction import ReportRefusedError
from yesmerge.domain.ranked_list import read_judge_report, read_shadow_report
from yesmerge.models.challenges import ClaimCounts, EntryReport, RankedEntry, RankedList, ShadowEntry

ENTRY = {
    "rank": 1,
    "title": "Keep the design",
    "kind": "symptom",
    "untested": False,
    "reports": [{"letter": "A", "place": 1}],
}
CLAIMS = [{"letter": "A", "confirmed": 2, "wrong": 1, "not_checkable": 0}]


def report_with(data: object, text: str = "## Verdict\n\nKeep.") -> str:
    """The text, then the part Data with `data` as one block of JSON."""
    return f"{text}\n\n## Data\n\n```json\n{json.dumps(data, indent=2)}\n```\n"


def test_the_reader_splits_the_text_from_the_ranked_list() -> None:
    second = ENTRY | {"rank": 2, "kind": "cause", "untested": True, "reports": [{"letter": "A", "place": None}]}
    read = read_judge_report(report_with({"entries": [ENTRY, second], "claims": CLAIMS}), "A")
    assert read.text == "## Verdict\n\nKeep."
    assert read.ranked == RankedList(
        entries=[
            RankedEntry(
                rank=1,
                title="Keep the design",
                kind="symptom",
                untested=False,
                reports=[EntryReport(letter="A", place=1)],
            ),
            RankedEntry(
                rank=2,
                title="Keep the design",
                kind="cause",
                untested=True,
                reports=[EntryReport(letter="A", place=None)],
            ),
        ],
        claims=[ClaimCounts(letter="A", confirmed=2, wrong=1, not_checkable=0)],
    )


def test_the_reader_takes_the_last_part_data() -> None:
    text = "## Data\n\nAn earlier heading of the same name."
    read = read_judge_report(report_with({"entries": [ENTRY], "claims": CLAIMS}, text), "A")
    assert read.text == text


@pytest.mark.parametrize(
    ("report", "refusal"),
    [
        ("## Verdict\n\nKeep.", "the report holds no part `## Data`"),
        ("## Verdict\n\n## Data\n\nKeep the design first.", "the part `## Data` holds no single block of JSON"),
        (report_with({"entries": [ENTRY], "claims": CLAIMS}) + "\nOne more line.", "holds no single block of JSON"),
        (report_with({"entries": [], "claims": CLAIMS}), "do not fit at `entries`"),
        (report_with({"entries": [ENTRY | {"kind": "effect"}], "claims": CLAIMS}), "do not fit at `entries.0.kind`"),
        (
            report_with({"entries": [ENTRY | {"reports": [{"letter": "A", "place": 0}]}], "claims": CLAIMS}),
            "`entries.0.reports.0.place`",
        ),
        (
            report_with({"entries": [ENTRY | {"rank": 2}], "claims": CLAIMS}),
            "the ranks of the entries run [2], not 1, 2, 3",
        ),
        (report_with({"entries": [ENTRY, ENTRY], "claims": CLAIMS}), "the ranks of the entries run [1, 1]"),
        (
            report_with({"entries": [ENTRY | {"reports": [{"letter": "B", "place": 1}]}], "claims": CLAIMS}),
            "entry 1 names the reports ['B']",
        ),
        (
            report_with({"entries": [ENTRY | {"reports": [{"letter": "A", "place": 1}] * 2}], "claims": CLAIMS}),
            "entry 1 names the reports ['A', 'A'], not distinct letters",
        ),
        (report_with({"entries": [ENTRY], "claims": CLAIMS * 2}), "the claim counts name the reports ['A', 'A']"),
        (report_with({"entries": [ENTRY], "claims": []}), "the claim counts name the reports [], not each of ['A']"),
        (report_with({"entries": [ENTRY], "claims": CLAIMS}, text=""), "the report holds only the part `## Data`"),
    ],
    ids=[
        "no-part",
        "no-block",
        "text-after-the-block",
        "no-entry",
        "unknown-kind",
        "place-0",
        "rank-2-first",
        "rank-twice",
        "unknown-letter",
        "letter-twice",
        "counts-twice",
        "counts-missing",
        "no-text",
    ],
)
def test_the_reader_refuses_data_that_do_not_fit(report: str, refusal: str) -> None:
    with pytest.raises(ReportRefusedError) as refused:
        read_judge_report(report, "A")
    assert refusal in str(refused.value)


SHADOW_ENTRY = {"rank": 1, "title": "Move the rule into the hook", "kind": "cause"}


def test_the_shadow_reader_gives_the_first_entry_of_the_list() -> None:
    second = {"rank": 2, "title": "Keep the design", "kind": "symptom"}
    first = read_shadow_report(report_with({"entries": [SHADOW_ENTRY, second]}))
    assert first == ShadowEntry(rank=1, title="Move the rule into the hook", kind="cause")


@pytest.mark.parametrize(
    ("report", "refusal"),
    [
        ("## Verdict\n\nChange.", "the report holds no part `## Data`"),
        (report_with({"entries": []}), "do not fit at `entries`"),
        (report_with({"entries": [SHADOW_ENTRY | {"title": ""}]}), "do not fit at `entries.0.title`"),
        (report_with({"entries": [SHADOW_ENTRY | {"rank": 2}]}), "the ranks of the entries run [2], not 1, 2, 3"),
        (report_with({"entries": [SHADOW_ENTRY]}, text=""), "the report holds only the part `## Data`"),
    ],
    ids=["no-part", "no-entry", "empty-title", "rank-2-first", "no-text"],
)
def test_the_shadow_reader_refuses_data_that_do_not_fit(report: str, refusal: str) -> None:
    with pytest.raises(ReportRefusedError) as refused:
        read_shadow_report(report)
    assert refusal in str(refused.value)
