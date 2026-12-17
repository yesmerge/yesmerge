"""The triage decision of a finding of stage E, and the words that a page shows for each decision."""

from typing import Literal

from yesmerge.models.process_counts import FindingFact
from yesmerge.models.reviews import GateFailed, ReviewFinding

#: The triage decision of a finding: fixed, escalated to the challenger, rejected at gate 1, or
#: declined at gate 2 or gate 3. Each value also names the colour class of the decision on the page.
TriageDecision = Literal["fixed", "escalated", "gate-1", "gate-2", "gate-3"]
#: The words of each decision in a legend and in a hint.
DECISION_WORDS: dict[TriageDecision, str] = {
    "fixed": "fixed",
    "escalated": "escalated",
    "gate-1": "rejected at gate 1",
    "gate-2": "declined at gate 2",
    "gate-3": "declined at gate 3",
}
#: The decisions of a finding that passed every gate of triage.
ACCEPTED_DECISIONS: frozenset[TriageDecision] = frozenset({"fixed", "escalated"})
#: The decision of a finding that failed each gate.
_DECLINED_AT: dict[GateFailed, TriageDecision] = {"1": "gate-1", "2": "gate-2", "3": "gate-3"}


def triage_decision(finding: ReviewFinding | FindingFact) -> TriageDecision:
    """The triage decision of a finding. A finding that passed every gate holds a fix or an escalation."""
    if finding.gate_failed != "none":
        return _DECLINED_AT[finding.gate_failed]
    return "escalated" if finding.fix_disposition == "escalated" else "fixed"
