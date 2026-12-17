"""The runner's error log during one pass: which failures say that GitHub cannot be reached, that GitHub's
rate limit refused a gh command or that gh is not signed in, the one line that a pass logs for each of
these causes, and the one line that a pass logs for the failures of the session list."""

import pytest
from runner_error_lines import runner_error_fields

from yesmerge.cli.error_log import GITHUB_RATE_LIMITED, GITHUB_SIGNED_OUT, GITHUB_UNREACHABLE, PassErrors
from yesmerge.store.logs import LogLevel

#: The texts that a command printed when the command could not reach GitHub or lost the connection,
#: from the GitHub outage of 2026-10-08 and from two later failures, with a path and a query
#: shortened, and the DNS failure that Go's resolver prints for a Mac without the internet.
UNREACHABLE = [
    "`git -C /home/a/yesmerge fetch origin main` exited 128: ssh: connect to host github.com port 22: "
    "Undefined error: 0\nfatal: Could not read from remote repository.",
    "`git -C /home/a/yesmerge fetch origin main` did not finish within 30.0 s",
    "`git -C /home/a b/yesmerge fetch --quiet origin 0123abc` did not finish within 30.0 s",
    "`gh api --method GET --paginate --slurp -f per_page=100 repos/acme/widget/issues?state=open` exited 1: "
    'Get "https://api.github.com/repos/acme/widget/issues": net/http: TLS handshake timeout',
    "the sweep failed on acme/widget: `gh api graphql -f query=query { repository { name } }` exited 1: "
    "error connecting to api.github.com",
    "the sweep failed on the work item of backlog/643: `gh pr view 645 --repo acme/widget --json number,state` "
    'exited 1: Post "https://api.github.com/graphql": unexpected EOF',
    "`gh api repos/acme/widget/issues` exited 1: "
    'Get "https://api.github.com/repos/acme/widget/issues": dial tcp: lookup api.github.com: no such host',
    "the health monitor failed: `gh api --method GET --paginate --slurp -f per_page=100 "
    "repos/acme/widget/issues?state=all&labels=log-error` exited 1: "
    'Get "https://api.github.com/repos/acme/widget/issues": tls: failed to verify certificate: x509: '
    "certificate is valid for *.cataloniahotels.com, cataloniahotels.com, not api.github.com",
]
#: Failures of a command that reached GitHub, or of a command that does not talk to GitHub.
REACHED = [
    "`gh pr view 9` exited 1: HTTP 502",
    '`gh api graphql` exited 1: Post "https://api.github.com/graphql": tls: failed to verify certificate: '
    "x509: certificate signed by unknown authority",
    "`gh pr view 9 --jq .[` exited 1: failed to parse jq expression (line 1, column 3)\n    .[\n      ^  unexpected EOF",
    "`git -C /home/a/yesmerge rev-parse HEAD` did not finish within 1.0 s",
    "`git -C /home/a/yesmerge fetch origin main` exited 128: fatal: couldn't find remote ref main",
    "the health monitor failed: database is locked",
    "`gh api --method POST repos/acme/widget/labels` exited 1: HTTP 403: Resource not accessible by integration",
    "`git -C /home/a/yesmerge fetch origin main` exited 128: remote: Invalid username or token.\n"
    "fatal: unable to access 'https://github.com/acme/widget/': The requested URL returned error: HTTP 401",
]
#: Texts that gh prints when GitHub's primary or secondary rate limit refused the command, over REST
#: and over GraphQL. The second text comes from issue #2833, with the repository and the issue
#: shortened.
RATE_LIMITED = [
    "`gh api repos/acme/widget/issues` exited 1: gh: API rate limit exceeded for user ID 1. (HTTP 403)",
    "`gh api --method POST repos/acme/widget/issues/7/comments -f body=Started automatically: worker on branch "
    "backlog/7. --jq .html_url` exited 1: gh: You have exceeded a secondary rate limit and have been temporarily "
    "blocked from content creation. Please retry your request again later. For more on scraping GitHub and how it "
    "may affect your rights, please review our Terms of Service "
    "(https://docs.github.com/en/site-policy/github-terms/github-terms-of-service) (HTTP 403)",
    "`gh api repos/acme/widget/issues` exited 1: HTTP 403: API rate limit exceeded for user ID 1. "
    "(https://api.github.com/repos/acme/widget/issues)",
    "`gh api --method POST repos/acme/widget/issues` exited 1: HTTP 403: You have exceeded a secondary rate "
    "limit and have been temporarily blocked from content creation.",
    "`gh api graphql` exited 1: HTTP 429: You have exceeded a secondary rate limit.",
    "the sweep failed on acme/widget: `gh api graphql` exited 1: GraphQL: API rate limit exceeded for user ID 1.",
]
#: Texts that gh prints when it holds no sign-in, or when GitHub refused an expired one.
SIGNED_OUT = [
    "`gh api graphql` exited 4: To get started with GitHub CLI, please run:  gh auth login\n"
    "Alternatively, populate the GH_TOKEN environment variable with a GitHub API authentication token.",
    "`gh pr view 9` exited 1: HTTP 401: Bad credentials (https://api.github.com/graphql)\n"
    "Try authenticating with:  gh auth login",
]


@pytest.mark.parametrize(
    ("error", "message", "level"),
    [
        *[(error, GITHUB_UNREACHABLE, "WARNING") for error in UNREACHABLE],
        *[(error, GITHUB_RATE_LIMITED, "WARNING") for error in RATE_LIMITED],
        *[(error, GITHUB_SIGNED_OUT, "CRITICAL") for error in SIGNED_OUT],
    ],
)
def test_a_github_cause_logs_its_fixed_message_at_its_level_with_no_project_and_with_the_command(
    error: str, message: str, level: LogLevel
) -> None:
    errors = PassErrors()
    errors.log("acme/widget", error)
    [line] = runner_error_fields()
    assert (line["project"], line["error"], line["level"]) == (None, message, level)
    assert f"`{line['command']}` {line['command_error']}" in error
    assert errors.signed_out == (message == GITHUB_SIGNED_OUT)


def test_a_pass_logs_one_line_per_github_cause() -> None:
    errors = PassErrors()
    for error in [*SIGNED_OUT, *RATE_LIMITED, *UNREACHABLE, *SIGNED_OUT]:
        errors.log("acme/widget", error)
    assert [(line["error"], line["level"]) for line in runner_error_fields()] == [
        (GITHUB_SIGNED_OUT, "CRITICAL"),
        (GITHUB_RATE_LIMITED, "WARNING"),
        (GITHUB_UNREACHABLE, "WARNING"),
    ]


@pytest.mark.parametrize("error", REACHED)
def test_any_other_failure_logs_its_own_text(error: str) -> None:
    PassErrors().log("acme/widget", error)
    assert runner_error_fields() == [{"project": "acme/widget", "error": error, "level": "ERROR"}]


def test_a_pass_logs_one_line_for_every_failure_that_cannot_reach_github_and_each_other_failure() -> None:
    errors = PassErrors()
    for error in [*UNREACHABLE, REACHED[0]]:
        errors.log("acme/widget", error)
    assert [line["error"] for line in runner_error_fields()] == [GITHUB_UNREACHABLE, REACHED[0]]
    PassErrors().log("acme/widget", UNREACHABLE[0])
    assert [line["error"] for line in runner_error_fields()] == [GITHUB_UNREACHABLE, REACHED[0], GITHUB_UNREACHABLE]


def test_a_pass_logs_only_the_first_failure_of_the_session_list_at_error() -> None:
    errors = PassErrors()
    session_list_timeout_error = "`claude agents --json` did not finish within 30.0 s"
    for project, error in [
        (None, f"the sweep failed: {session_list_timeout_error}"),
        ("acme/widget", session_list_timeout_error),
        ("acme/widget", REACHED[0]),
    ]:
        errors.log(project, error)
    assert runner_error_fields() == [
        {"project": None, "error": f"the sweep failed: {session_list_timeout_error}", "level": "ERROR"},
        {"project": "acme/widget", "error": REACHED[0], "level": "ERROR"},
    ]
