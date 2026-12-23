Your reading list is `~/.local/share/yesmerge/writing-standards.md` and `~/.local/share/yesmerge/coding-standards.md`.

Read the file <folder>/context.md. The file holds the title and the body of PR #7, and of the backlog issue when the branch is `backlog/<the issue's number>`. Read the PR's diff against its base branch with `git diff origin/<base_branch>...HEAD`.

You are the reuse reviewer of PR #7 in the <repository> repository. Read the documents of the design, docs/specs/<spec>.md, docs/plans/<plan>.md. Read no review comment of this PR.

A new part is a component, a table, a config key, a label, a scheduled job, an agent run, a command or a threshold that the work adds. A threshold is a limit, a cap, a window or a count that a document, the code or a config key sets.

Check whether the repository already has each new part that the design adds, and whether the design needs the new part:

1. Read the list of building blocks that `AGENTS.md` of the repository names.
2. List every new part that the design adds. Quote beside each part the line that names it in *New parts*, the list of new parts in the design spec, or write `no line`.
3. Look in the files of the repository, such as its code and `yesmerge.toml`, for an existing part that does the job of each new part.
4. Give each new part one of three answers:
   - An existing part already serves the new part. Name the existing part and the file that holds it.
   - The design needs the new part. Name what breaks without the new part.
   - The design works without the new part. Name what the design does without the new part.
5. Read the problem that the design spec names. List each component, step or option of the design that this problem does not need, such as a retry option for a command that runs once.

Invoke the `clean-code-review` skill, and write each finding as *Writing a finding* of the skill says:

- Write one finding with the Principle `Reinvented part` for each new part that an existing part serves. Write one such finding also for each new part whose line in *New parts* is missing, or lacks the closest existing part or why that part cannot do the job.
- Write one finding with the Principle `Unjustified complexity` for each new part that the design works without, and for each component, step or option that step 5 lists.

Write these two kinds of finding only.

Write your findings as one JSON list to the file <folder>/findings.json, with the Write tool.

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