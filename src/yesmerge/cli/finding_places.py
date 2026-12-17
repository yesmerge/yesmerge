"""`yesmerge review fill-places`: fill the path and the line of each recorded finding that holds no
path, from the finding's comment on GitHub. The command acts on the findings of every project."""

from collections import Counter, defaultdict

from yesmerge.config import load_machine_config
from yesmerge.domain.finding_places import CommentAddress, comment_address, place_of_comment
from yesmerge.models.github import Comment, DiffComment
from yesmerge.models.reviews import FindingPlace
from yesmerge.origins import github
from yesmerge.store.connection import open_database
from yesmerge.store.reviews import findings_without_place, set_finding_places

#: The outcomes of the findings that the command reads, in the order of its last line.
FILLED = "filled"
NO_PLACE = "no place in the comment"
GONE = "comment gone"
NOT_A_COMMENT = "URL of no comment"
_OUTCOMES = (FILLED, NO_PLACE, GONE, NOT_A_COMMENT)

type _AddressedFinding = tuple[int, CommentAddress]


def fill_places() -> int:
    """Fill the place of each finding that holds a comment URL and no path, and print the count of
    each outcome. The command reads the comments of each PR once, and writes the places of each PR in
    one transaction. A run that stops keeps the places that it wrote, and a second run reads only the
    findings left."""
    timeout = load_machine_config().call_timeout_seconds
    outcomes: Counter[str] = Counter()
    by_pull_request: defaultdict[tuple[str, int], list[_AddressedFinding]] = defaultdict(list)
    with open_database() as connection:
        for finding in findings_without_place(connection):
            assert finding.comment_url is not None, "findings_without_place reads only findings with a comment URL"
            address = comment_address(finding.comment_url)
            if address is None:
                outcomes[NOT_A_COMMENT] += 1
            else:
                by_pull_request[address.repo, address.pr].append((finding.id, address))
        for (repo, pr), findings in by_pull_request.items():
            comments = _comments((repo, pr), {address.kind for _, address in findings}, timeout)
            places, pull_request_outcomes = _places(findings, comments)
            set_finding_places(connection, places)
            outcomes += pull_request_outcomes
            print(f"{repo}#{pr}: filled {len(places)} of {len(findings)} findings")
    print(", ".join(f"{outcome} {outcomes[outcome]}" for outcome in _OUTCOMES))
    return 0


def _comments(
    pull_request: tuple[str, int], kinds: set[str], timeout: float
) -> dict[tuple[str, int], Comment | DiffComment]:
    """The comments of the PR that `pull_request` names by its repository and its number, by kind and
    id, read only for the kinds that `kinds` names."""
    repo, pr = pull_request
    comments: dict[tuple[str, int], Comment | DiffComment] = {}
    if "diff" in kinds:
        comments |= {("diff", comment.id): comment for comment in github.diff_comments(repo, pr, timeout)}
    if "conversation" in kinds:
        comments |= {
            ("conversation", comment.id): comment for comment in github.conversation_comments(repo, pr, timeout)
        }
    return comments


def _places(
    findings: list[_AddressedFinding], comments: dict[tuple[str, int], Comment | DiffComment]
) -> tuple[list[FindingPlace], Counter[str]]:
    """The place of each finding whose comment `comments` holds and names a place, and the count of
    each outcome."""
    places: list[FindingPlace] = []
    outcomes: Counter[str] = Counter()
    for finding_id, address in findings:
        comment = comments.get((address.kind, address.comment_id))
        if comment is None:
            outcomes[GONE] += 1
            continue
        place = place_of_comment(comment)
        if place is None:
            outcomes[NO_PLACE] += 1
            continue
        path, line = place
        places.append(FindingPlace(finding_id=finding_id, path=path, line=line))
        outcomes[FILLED] += 1
    return places, outcomes
