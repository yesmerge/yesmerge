The event names one escalated finding: a review finding that the implementer accepts as true and sends to you. When the fix is already in a commit, the implementer's reply on the finding in `review.md` names the commit. Then judge the pull request without the changes of that commit.
- Say in the verdict whether the finding is real, and what its fix costs in source lines.
- Answer `keep, apply the fix` when the pull request fails its requirement without the fix, and the fix fits inside this pull request. Say why in the verdict.
- Answer `keep, leave the fix out` when the pull request meets its requirement without the fix. Say why in the verdict, and name the risk that the pull request keeps. The implementer then files a backlog issue for the fix. On a finding that scores 9 or 10, this answer stops the pull request for the human, who decides whether it merges without the fix.
- Answer `change` when no fix inside this pull request removes the problem that the finding names.
