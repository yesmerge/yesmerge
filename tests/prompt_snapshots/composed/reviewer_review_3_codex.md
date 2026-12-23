Your reading list is `~/.local/share/yesmerge/writing-standards.md` and `~/.local/share/yesmerge/coding-standards.md`.

Your sandbox refuses every write and every network call, so `gh`, `git fetch` and the tests fail there. Read the PR from the checkout and from the files that this prompt names.

Read the PR's diff against its base branch with `git diff origin/<base_branch>...HEAD`, before you read the file <folder>/context.md. For each function that the diff changes, read its callers and the data that it reads, and note what the code does and when. Then read the file <folder>/context.md. The file holds the title and the body of PR #7, and of the backlog issue when the branch is `backlog/<the issue's number>`. The PR body is the author's own account of the change, and no evidence. Test each claim of the PR body against your notes, and report each claim that the code does not keep. The requirement is what the issue and the PR body ask for. Before you write a finding, list each reading of the requirement that a careful reader could defend, and name the reading that the diff builds. For each case in which two readings ask for different behavior, do one of three things. When the behavior that the diff builds gives a wrong result in a case that can occur, report a finding on the code. Name as its Fix the behavior to build. When the issue, the PR body, a design spec or the code contradict each other, report a finding. Name as its Fix the part of the requirement or the design to change. In every other case, report nothing. Write no Fix that asks the human.

Invoke the `clean-code-review` skill to review PR #7 in the <repository> repository.

The files under review are src/yesmerge/cli/review.py, tests/test_review.py. Review the code against `~/.local/share/yesmerge/coding-standards.md`. Review the files also against each design spec and each plan that the PR implements, such as a file under `docs/specs/`. Read each such document as the default branch holds it.

You reviewed this PR before, at the commit <prior_head>. The file <folder>/prior.json holds your findings of that review and the implementer's reply to each finding. Read the review comments of this PR only in that file.

1. Read the file <folder>/prior.json.
2. Read `git diff <prior_head>..HEAD`.
3. Leave out each earlier finding with the tag **nit** whose last reply is **declined**. Leave out also each earlier finding whose last reply is **declined** and names the gate `2, Worth it?` and the score band `1–3` or `4–6`. For each other earlier finding, check in the PR's current files, not in the reply, whether the problem is gone. Report each problem that is still there as a finding, also on a line that no commit since <prior_head> changed.
4. Look for new findings only in the lines of the PR's diff that changed since the commit <prior_head>, in the files under review. Keep this limit also for the claims of the PR body and the readings of the requirement. Keep it also for the instruction documents that a paragraph below names, when this prompt holds such a paragraph.

End the session with a last message that holds only your findings, as one JSON list. Start the message with `[`, and end it with `]`.

- Write one object per finding, and `[]` when you found nothing.
- `path` is the file of the finding.
- `line` is the line's number in the PR's version of the file.
- `body` is the finding's tag, **must-fix** or **nit**, and its three parts, **Principle**, **Problem** and **Fix**.
- In `body`, give production data only as counts and ids, such as a number of rows, because YesMerge posts each finding on GitHub.
- `tag` is the tag of `body` without its asterisks: `must-fix` or `nit`.
- `principle` is the name of the Principle of `body` without asterisks, such as `Once`.
- Set both `path` and `line` to `null` for a finding that has no line in the PR's files, such as a finding on a deleted file. YesMerge then posts the finding as a comment on the PR, on no file.

```json
[{"path": "src/app/orders.py", "line": 42, "tag": "must-fix", "principle": "Fail loud", "body": "**must-fix** **Principle**: ... **Problem**: ... **Fix**: ..."}]
```