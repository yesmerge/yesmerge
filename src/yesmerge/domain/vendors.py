"""The decisions of YesMerge per reviewer vendor, one row per vendor: the provider identity of its
comments, the agent CLI of its runs, the model roles of its reviewer runs, the parts of its reviewer prompt, how its CLI names
a session and reaches the network, the run that substitutes its failed run of round 2, and what its
failed run of round 1 leaves to the round, and the model role of its inventor. A new vendor adds a value of `Vendor`, one row here, and
one row in `VENDOR_ORIGINS` of `yesmerge.cli.vendor_origins`."""

from dataclasses import dataclass

from yesmerge.domain.model_roles import ModelRole
from yesmerge.models.reviews import Vendor


@dataclass(frozen=True, kw_only=True)
class VendorRules:
    """The decisions for the reviewer runs of one vendor.

    `program` is the vendor's agent CLI on the PATH, which runs each of its reviewer runs.
    `round1_role` is the model role of a round-1 run, and `spec_round1_role` the role on a stage-B spec
    PR. `later_role` and `later_effort` give the model and the effort of a later round's run, and a
    `later_effort` of None keeps the effort of the role.
    `sandbox_paragraph` names the reviewer prompt file on the run's sandbox, None for a run without
    one, and `findings_paragraph` the file that says how the run hands in its findings.
    `session_id_at_start` marks a CLI that starts with the session id that YesMerge gives it. A CLI
    without it names its own id in its log. `fetches_the_base` marks a run that cannot fetch the base
    branch itself, so that the launch fetches the branch for the run's diff. `log_names_denied_calls`
    marks a log that names each call the reviewer's settings file denied. `usage_limit_line` is the
    start of the last line of the log, before a token count, when the vendor's CLI stopped at the usage limit of the
    subscription, or None when YesMerge knows no such line. `commands_denied` marks a run
    whose settings deny every command and every file write, in place of a sandbox. The launch gives
    such a run the PR's diff as a file, and drops its findings when the checkout changed during the run.
    `substitute` is the vendor whose run substitutes a failed run of round 2. `round1_required` marks the run that round 1 cannot
    go without: its failed launch gets a second launch after an error, and its last failed launch ends
    in a decision brief. `inventor_role` is the model role of the vendor's inventor of
    `yesmerge challenge designs`."""

    identity: str
    program: str
    round1_role: ModelRole
    spec_round1_role: ModelRole
    later_role: ModelRole
    later_effort: str | None
    sandbox_paragraph: str | None
    findings_paragraph: str
    session_id_at_start: bool
    fetches_the_base: bool
    log_names_denied_calls: bool
    usage_limit_line: str | None
    commands_denied: bool
    substitute: Vendor
    round1_required: bool
    inventor_role: ModelRole


#: The effort of a Claude reviewer of a later round. A round-1 reviewer runs at the effort of its role.
LATER_ROUND_CLAUDE_EFFORT = "xhigh"

VENDORS: dict[Vendor, VendorRules] = {
    "claude": VendorRules(
        identity="[Claude]",
        program="claude",
        round1_role="claude-strong",
        spec_round1_role="claude-strong",
        later_role="claude-strong",
        later_effort=LATER_ROUND_CLAUDE_EFFORT,
        sandbox_paragraph=None,
        findings_paragraph="findings_writing_claude.md",
        session_id_at_start=True,
        fetches_the_base=False,
        log_names_denied_calls=True,
        usage_limit_line=None,
        commands_denied=False,
        substitute="codex",
        round1_required=True,
        inventor_role="claude-strongest",
    ),
    "codex": VendorRules(
        identity="[Codex]",
        program="codex",
        round1_role="codex-fast",
        spec_round1_role="codex-strong",
        later_role="codex-strong",
        later_effort=None,
        sandbox_paragraph="sandbox_codex.md",
        findings_paragraph="findings_writing_codex.md",
        session_id_at_start=False,
        fetches_the_base=True,
        log_names_denied_calls=False,
        usage_limit_line="ERROR: You’ve hit your usage limit",
        commands_denied=False,
        substitute="claude",
        round1_required=False,
        inventor_role="codex-strong",
    ),
    "gemini": VendorRules(
        identity="[Gemini]",
        program="agy",
        round1_role="gemini-fast",
        spec_round1_role="gemini-strong",
        # A later round runs the fast role too. A run of the strong role takes more than three times the points of a
        # run of the fast role from the same week of "Gemini Models", by the comment above `MODEL_OF_ROLE`. The
        # benchmark of 2026-11-15 found that this week cannot hold a run on every head even of Gemini 4 Hydrogen, the
        # model of the fast role until 2026-12-20.
        later_role="gemini-fast",
        later_effort=None,
        sandbox_paragraph="sandbox_gemini.md",
        findings_paragraph="findings_writing_gemini.md",
        session_id_at_start=False,
        fetches_the_base=True,
        log_names_denied_calls=False,
        usage_limit_line=None,
        commands_denied=True,
        substitute="claude",
        round1_required=False,
        inventor_role="gemini-strong",
    ),
}

#: The vendor of the reuse reviewer, the third run of round 1 on a spec PR.
REUSE_VENDOR: Vendor = "claude"
