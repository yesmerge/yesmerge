"""One reviewer run of a review round of the `independent-review` skill: the flags that refuse its launch, the
model that the round gives the reviewer run, and the comments that the findings file of a reviewer turns
into. The texts of the reviewer run's prompt are the sentence on the sandbox of a Codex run, the paragraph
that says where the run reads the PR, the round's review request, the paragraph that asks a reviewer of an
instruction document for the reader's walk and the checklist of the `clean-code-review` skill, and the
paragraph that says how the vendor's reviewer run hands in its findings.
The reuse reviewer is a third run of round 1, beside the two reviewer runs, that asks of each part a design
adds whether an existing part serves it."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Self, get_args

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from yesmerge.domain.approvals import Quote
from yesmerge.domain.human_list import EffectiveList
from yesmerge.domain.later_reviewer import named_later_reviewer
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, ModelRole
from yesmerge.domain.protected_paths import protected_paths_under, unmatched_item
from yesmerge.domain.vendors import VENDORS
from yesmerge.models import FrozenModel
from yesmerge.models.github import ChangedFile, Comment, Issue, PullRequest, author_and_time, writer
from yesmerge.models.reviews import Independence, RunRole, RunStatus, Tag, Vendor
from yesmerge.names import TOOL_NAME
from yesmerge.prompts import PACKAGE_PROMPTS, filled_prompt, filled_template

#: The provider identity of the Claude reviewer, which starts a posted comment unless the call names another tag.
CLAUDE_IDENTITY = VENDORS["claude"].identity
#: The tag that starts every comment of the reuse reviewer, so that a later session counts its
#: findings apart from the findings of the Claude reviewer run.
REUSE_TAG = "[Reuse]"
#: The folder below `yesmerge.prompts` that holds the texts of a reviewer's prompt.
_REVIEWER_PROMPTS = "reviewer"
#: The suffix of an instruction document. A protected path with another suffix, such as a hook's
#: configuration, is no instruction document.
_INSTRUCTION_DOCUMENT_SUFFIX = ".md"
#: The sentence that starts the prompt of every reviewer run, the reviewer's reading list. The reading list
#: takes the place of the reading list of the project's `AGENTS.md`.
REVIEWER_OPENING = filled_prompt("shared/reading_list.md").strip()
#: The installed coding standard, which every review reads before the project's own.
INSTALLED_CODING_STANDARDS = f"~/.local/share/{TOOL_NAME}/coding-standards.md"
#: The installed file of the `independent-review` skill that says what a round runs when a reviewer run fails.
VENDOR_OUTAGE_FILE = f"~/.local/share/{TOOL_NAME}/skills/independent-review/vendor-outage.md"
#: The start of the line that `yesmerge review launch` prints after a failed reviewer run, in this
#: release and in each earlier release, whose line went on with "the status and the record of".
VENDOR_OUTAGE_MARK = f"Read {VENDOR_OUTAGE_FILE} for the"
#: The start of the line that `yesmerge review launch` prints after a failed reviewer run.
VENDOR_OUTAGE_POINTER = f"{VENDOR_OUTAGE_MARK} record of"
#: The file beside the context file that holds the PR's diff for a run whose settings deny every command.
DIFF_FILE_NAME = "diff.patch"
#: The field of a reviewer's answer object that holds its findings, for a CLI whose answer schema
#: refuses a list at its root, such as `agy`.
FINDINGS_FIELD = "findings"
#: The JSON schema of such an answer: an object whose `FINDINGS_FIELD` holds one object per finding,
#: in the form of `ReviewerFinding` and of the prompt file `findings.md`.
FINDINGS_ANSWER_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "properties": {
        FINDINGS_FIELD: {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": ["string", "null"]},
                    "line": {"type": ["integer", "null"]},
                    "tag": {"type": "string", "enum": list(get_args(Tag))},
                    "principle": {"type": "string"},
                    "body": {"type": "string"},
                },
                "required": ["path", "line", "tag", "principle", "body"],
            },
        }
    },
    "required": [FINDINGS_FIELD],
}


class Arm(FrozenModel):
    """The vendor, the model and the effort of one reviewer run of a round. `effort` is None for the CLI's default effort.
    `session_id` is the id that the run starts with, and None for a CLI that names its own, such as Codex.
    `plugin_folder` is the folder of the YesMerge plugin that a Claude run loads for its session alone,
    and None for a run that loads the plugin by the settings of its folder."""

    vendor: Vendor
    model: str
    effort: str | None
    session_id: str | None
    plugin_folder: Path | None = None


class PriorReview(FrozenModel):
    """What the reviewer of a round after round 1 reads first: the file of its own prior findings and
    the replies to them, and the head of its prior review."""

    transcript: Path
    head: str


@dataclass(frozen=True, kw_only=True)
class LaunchRequest:
    """The reviewer run to launch: the `vendor`'s reviewer of PR `pr` in review `review_number`. A `vendor`
    of None launches every reviewer run of the round, as `yesmerge.cli.review_round` says. `files` names the files under
    review, and None names every file that the PR changes. `prior` is the reviewer run's prior review in a
    round after round 1, which the launch builds. `prompt` is a file whose text replaces the round's review
    request, or None. `spec_pr` marks a stage-B spec PR, whose round-1 Codex reviewer run uses the strong
    model. `reuse` launches the reuse reviewer, a Claude run of review 1 in files of its own, beside the
    two reviewer runs. `authorization` quotes the human's message that authorized a review after review 1,
    and is None when the round policy alone starts the review."""

    pr: int
    review_number: int
    vendor: Vendor | None
    files: str | None
    prior: PriorReview | None
    prompt: Path | None
    spec_pr: bool
    reuse: bool
    authorization: Quote | None = None


def launch_refusal(request: LaunchRequest) -> str | None:
    """Why the flags of `request` alone refuse the launch, or None when they allow it: a reuse reviewer
    outside review 1 of a spec PR, and the human's authorization of review 1, which needs none."""
    if request.reuse and (request.review_number != 1 or not request.spec_pr):
        return "the reuse reviewer runs in review 1 of a spec PR only"
    if request.authorization is not None and request.review_number == 1:
        return "--quote names the human's authorization of a review after review 1, and review 1 needs none"
    return None


class ReviewRequest(FrozenModel):
    """The values of the slots of a review request: PR `pr` of `repository` in review `review_number`,
    the files under review, the coding standards to review against, and the reviewer run's prior review in a
    round after round 1. A reviewer run without a prior review gets the round-1 request at every round."""

    pr: int
    repository: str
    review_number: int
    files: str
    coding_standards: str
    prior: PriorReview | None


class FindingFacts(FrozenModel):
    """What a reviewer says of one finding apart from its text. A finding on a line of the diff names
    the file and the line of the new side. A finding that no diff line can carry names neither. `tag`
    and `principle` are None when the reviewer left them out, such as a findings file of an older
    prompt."""

    path: str | None
    line: int | None = Field(ge=1)
    tag: Tag | None = None
    principle: str | None = None

    @model_validator(mode="after")
    def _names_a_path_and_a_line_together(self) -> Self:
        if (self.path is None) != (self.line is None):
            raise ValueError("a finding names both a path and a line, or neither")
        return self


class ReviewerFinding(FindingFacts):
    """One finding of a reviewer's findings file."""

    body: str = Field(min_length=1)


class PostedFinding(FindingFacts):
    """The comment that the launch posted for one finding, with the finding's facts."""

    comment_url: str


class ArmRun(FrozenModel):
    """What the launch of one reviewer run wrote down: the reviewer run, the head it reviewed, when it started and
    ended, its exit status, its session id, and the URLs of the comments that YesMerge posted for the
    reviewer. `posted_findings` holds the facts of the finding of each posted comment, and is empty in
    a launch file of an earlier YesMerge. `reviewer_session_id` is None for a Codex run that failed
    before it named one, and for a run whose agent CLI failed the start check.
    `timed_out` marks a run that YesMerge killed at the machine config's `headless_run_timeout_minutes`.
    `no_first_output` marks a run that YesMerge killed because its log was still empty at the
    first-output limit of its vendor, and is false in a launch file of an earlier YesMerge.
    `head_moved` marks a run after which the local head or the PR's head on GitHub was no longer
    `head_sha`. `skip_reason` says why the round's launch skipped the run, which then never started,
    and is None for a run that started. `status` is the status of the run's review record, which the
    launch writes when the launch ends, and `role` is the role of the run in its round.
    `earlier_statuses` holds the status of each earlier failed launch of the run, the oldest first. A
    launch file of an earlier YesMerge holds no `status` and no `role`, and a launch file of a run that
    still runs holds no `status`."""

    vendor: Vendor
    model: str
    effort: str | None
    head_sha: str
    review_started_at: AwareDatetime
    finished_at: AwareDatetime
    duration_s: float
    exit_status: int
    reviewer_session_id: str | None
    comment_urls: list[str]
    posted_findings: list[PostedFinding] = []
    timed_out: bool
    no_first_output: bool = False
    head_moved: bool
    skip_reason: str | None = None
    status: RunStatus | None = None
    role: RunRole | None = None
    earlier_statuses: list[RunStatus] = []


def launch_independence(run: ArmRun, round_runs: Iterable[ArmRun]) -> Independence:
    """The independence of `run` by the reviewer runs of its round, `round_runs`, which may hold `run`
    itself: `unknown` when another run at the head of `run` posted comments and ended before `run`
    started, so that `run` could have read those comments, and `clean` otherwise. A run that failed
    posted no comment."""
    ended_before = any(
        other.comment_urls and other.head_sha == run.head_sha and other.finished_at <= run.review_started_at
        for other in round_runs
    )
    return "unknown" if ended_before else "clean"


def arm_of_round(vendor: Vendor, review_number: int, *, spec_pr: bool, new_session_id: str) -> Arm:  # noqa: PLR0913
    """The reviewer run of `vendor` in review `review_number`. Round 1 runs the round-1 role of the vendor, or
    its spec role on a stage-B spec PR, at the effort of the role. A later round runs the later-round
    reviewer of `vendor`. The run starts with `new_session_id` when its CLI takes the id at the start."""
    rules = VENDORS[vendor]
    session_id = new_session_id if rules.session_id_at_start else None
    if review_number > 1:
        reviewer = named_later_reviewer(vendor)
        return Arm(vendor=vendor, model=reviewer.model, effort=reviewer.effort, session_id=session_id)
    # Round 2 runs only on an accepted finding of round 1 that scores `SERIOUS_SCORE` or more, or of any score on a
    # high-risk PR, as *Round policy* of the `independent-review` skill says. Decide that rule again in the change that
    # takes `claude-strong` out of round 1.
    role = round1_role(vendor, spec_pr=spec_pr)
    return Arm(vendor=vendor, model=MODEL_OF_ROLE[role], effort=EFFORT_OF_ROLE[role], session_id=session_id)


def round1_role(vendor: Vendor, *, spec_pr: bool) -> ModelRole:
    """The model role of the round-1 run of `vendor`: its spec role on a stage-B spec PR, and its round-1
    role on every other PR."""
    rules = VENDORS[vendor]
    return rules.spec_round1_role if spec_pr else rules.round1_role


def coding_standards(project_standards: Path | None) -> str:
    """The coding standards that a review reads: the installed one, and the project's own when
    `[review] coding_standards` names `project_standards`, a path of the repository, which the
    review names with forward slashes on every platform."""
    project = [] if project_standards is None else [project_standards.as_posix()]
    return " and ".join(f"`{path}`" for path in [INSTALLED_CODING_STANDARDS, *project])


def review_request_text(request: ReviewRequest, *, reuse: bool, template: Path | None) -> str:
    """The review request of a reviewer run with its slots filled: the file `template` when the launch
    names one, and the file that `_request_file` names otherwise. A template may name each shared text
    of the reviewer prompts. A template that names a slot without a value, or holds a `$` that names no
    slot, is refused."""
    folder = PACKAGE_PROMPTS / _REVIEWER_PROMPTS
    if template is None:
        template = folder / _request_file(request, reuse=reuse)
    values: dict[str, object] = request.model_dump(exclude={"prior"})
    if request.prior is not None:
        values |= {"transcript": request.prior.transcript, "prior_head": request.prior.head}
    return filled_template(template, folder, values).strip()


def _request_file(request: ReviewRequest, *, reuse: bool) -> str:
    """The file of the review request: the reuse prompt of the reuse reviewer, the round-1 prompt of a
    reviewer run without a prior review, and the later-round prompt of a reviewer run with a prior
    review, which checks the reviewer's earlier findings and reviews the lines that changed since the
    head of that prior review."""
    if reuse:
        return "reuse.md"
    return "round1.md" if request.prior is None else "later_round.md"


def posting_clause(vendor: Vendor, findings_file: Path) -> str:
    """The paragraph that a reviewer run's prompt ends with: how the reviewer run of `vendor` hands in its
    findings, a Claude run in the findings file `findings_file`, and the form of the findings."""
    delivery = filled_prompt(f"{_REVIEWER_PROMPTS}/{VENDORS[vendor].findings_paragraph}", findings_file=findings_file)
    return _reviewer_paragraph("findings.md", delivery=delivery.strip())


#: The heading of the PR comments in the context of a reviewer run that say that an own item of the
#: tier-human list does not match the PR. Each such comment lifts the gate's stop on the item's paths.
_UNMATCHED_HEADING = (
    "# Own items that the PR does not match, by the PR's comments\n\n"
    "Each comment below says that the words of an own item of the tier-human list do not match the PR. "
    "For an item with paths and words, such a comment lifts the gate's stop on the item's paths. "
    "A line after each comment gives the words and the paths of the item that the comment names. "
    "Check each reason against the item's words and the diff."
)


def unmatched_comment_with_item(comment: Comment, human_list: EffectiveList) -> str:
    """The PR comment `comment`, which says that an own item does not match the PR, with its writer and
    its time, and a line with the words and the paths of that item in `human_list`. The line says when
    the comment lifts no stop, because the list holds no such own item, or because the item lacks paths
    or words of its own."""
    number = unmatched_item(comment.body)
    if number is None:
        raise ValueError(f"the comment {comment.id} names no own item that does not match")
    quoted = f"Comment {author_and_time(comment)}:\n\n{comment.body}"
    item = human_list.item(number)
    if item is None or not item.own:
        return f"{quoted}\n\nThe tier-human list holds no own item {number}, so this comment lifts no stop."
    paths = ", ".join(f"`{path}`" for path in item.paths)
    if not item.paths:
        facts = f'the words "{item.words}" and no paths, so this comment lifts no stop'
    elif not item.has_words:
        facts = f"the paths {paths} and no words of its own, so this comment lifts no stop"
    else:
        facts = f'the words "{item.words}" and the paths {paths}'
    return f"{quoted}\n\nOwn item {number} of the tier-human list holds {facts}."


def pull_request_context(
    pull_request: PullRequest, issue: tuple[int, Issue] | None, unmatched_comments: Sequence[str]
) -> str:
    """The text that a reviewer run reads in place of `gh`: the PR's writer, title and body, the number,
    the writer, the title and the body of `issue`, the backlog issue of the PR's branch, when the branch
    has one, and each text of `unmatched_comments`, a PR comment which says that an own item does not
    match the PR, with its writer and with the words and the paths of that item."""
    texts = [f"# PR #{pull_request.number} by {writer(pull_request)}: {pull_request.title}\n\n{pull_request.body}"]
    if issue is not None:
        number, found = issue
        texts.append(f"# Issue #{number} by {writer(found)}: {found.title}\n\n{found.body}")
    if unmatched_comments:
        texts.append(f"{_UNMATCHED_HEADING}\n\n" + "\n\n".join(unmatched_comments))
    return "\n\n".join(texts) + "\n"


def instruction_document_clause(files: Sequence[ChangedFile], protected_prefixes: Sequence[str]) -> str:
    """The paragraph that asks a reviewer run for the reader's walk and the checklist of each Markdown file
    that the PR changes under `protected_prefixes`, the `ProjectConfig.process_document_paths` of the
    project, or an empty text when the PR changes none. Each vendor and each round gets the same paragraph."""
    documents = sorted(
        {
            path
            for file in files
            for path in protected_paths_under(file, protected_prefixes)
            if path.endswith(_INSTRUCTION_DOCUMENT_SUFFIX)
        }
    )
    if not documents:
        return ""
    return _reviewer_paragraph("instruction_documents.md", documents=", ".join(documents))


@dataclass(frozen=True, kw_only=True)
class PromptValues:
    """The values that the prompt of one reviewer run of `vendor` joins. `slots` fills the review request,
    which the file `template` replaces when the launch names one, and `reuse` asks for the reuse
    reviewer's request. `changed_files` are the files that the PR changes, and `protected_prefixes` the
    `ProjectConfig.process_document_paths` of the project. A Claude run hands its findings in `findings_file`. The run
    reads the PR in `context_file` and diffs against `base_branch`."""

    vendor: Vendor
    slots: ReviewRequest
    reuse: bool
    template: Path | None
    changed_files: Sequence[ChangedFile]
    protected_prefixes: Sequence[str]
    findings_file: Path
    context_file: Path
    base_branch: str


def context_clause(values: PromptValues) -> str:
    """The paragraph that tells the reviewer run of `values` where it reads the PR: the context file, and
    the diff against the base branch. The paragraph of a reviewer run also asks the run to trace the code
    before it reads the PR body, and to list the readings of the requirement. The reuse reviewer's
    paragraph only names the two places, because `reuse.md` limits the reuse reviewer to two kinds of
    finding."""
    name = "context_reuse.md" if values.reuse else "context.md"
    return _reviewer_paragraph(
        name, pr=values.slots.pr, context_file=values.context_file, base_branch=values.base_branch
    )


def reviewer_prompt(values: PromptValues) -> str:
    """The whole prompt of one reviewer run, in this order. The opening comes first. The sentence on the
    sandbox follows for a vendor whose table row names one, such as the sandbox of Codex. That sentence
    may name the diff file `DIFF_FILE_NAME` beside the context file. Then come the paragraph of
    `context_clause` and the review request. The paragraph of `instruction_document_clause` follows when
    the PR changes an instruction document, and the paragraph of `posting_clause` ends the prompt. The context stands outside the request, so that a request of `--prompt`
    keeps it. The reuse reviewer's prompt leaves the instruction paragraph out, because `reuse.md` limits
    the reuse reviewer to its own questions and the two reviewer runs of round 1 already check the
    instruction documents."""
    sandbox_paragraph = VENDORS[values.vendor].sandbox_paragraph
    diff_file = values.context_file.with_name(DIFF_FILE_NAME)
    sandbox = "" if sandbox_paragraph is None else _reviewer_paragraph(sandbox_paragraph, diff_file=diff_file)
    request = review_request_text(values.slots, reuse=values.reuse, template=values.template)
    prompt = f"{REVIEWER_OPENING}{sandbox}{context_clause(values)}\n\n{request}"
    if not values.reuse:
        prompt += instruction_document_clause(values.changed_files, values.protected_prefixes)
    return prompt + posting_clause(values.vendor, values.findings_file)


def _reviewer_paragraph(name: str, **values: object) -> str:
    """The reviewer prompt file `name` with its slots filled from `values`, as a paragraph that follows
    the text before it after one blank line."""
    return "\n\n" + filled_prompt(f"{_REVIEWER_PROMPTS}/{name}", **values).strip()


def comment_body(finding: ReviewerFinding, *, in_conversation: bool, tag: str = CLAUDE_IDENTITY) -> str:
    """The comment that posts a reviewer's finding. The comment starts with `tag`, the provider
    identity of a reviewer run or `REUSE_TAG` of the reuse reviewer, in place of a provider identity that the
    body starts with. A finding on a diff line that goes to the PR's conversation names its file and
    line."""
    text = without_identity(finding.body)
    if in_conversation and finding.path is not None:
        text = f"`{finding.path}:{finding.line}` {text}"
    return f"{tag} {text}"


def without_identity(body: str) -> str:
    """The body of a reviewer's finding without the provider identity of a vendor at its start, such as
    `[Codex]`, and without the blanks after it."""
    for rules in VENDORS.values():
        body = body.removeprefix(rules.identity)
    return body.lstrip()
