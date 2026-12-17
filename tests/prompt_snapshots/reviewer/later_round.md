Invoke the `clean-code-review` skill to review PR #<pr> in the <repository> repository.

The files under review are <files>. Review the code against <coding_standards>. Review the files also against each design spec and each plan that the PR implements, such as a file under `docs/specs/`. Read each such document as the default branch holds it.

You reviewed this PR before, at the commit <prior_head>. The file <transcript> holds your findings of that review and the implementer's reply to each finding. Read the review comments of this PR only in that file.

1. Read the file <transcript>.
2. Read `git diff <prior_head>..HEAD`.
3. Leave out each earlier finding with the tag **nit** whose last reply is **declined**. Leave out also each earlier finding whose last reply is **declined** and names the gate `2, Worth it?` and the score band `1–3` or `4–6`. For each other earlier finding, check in the PR's current files, not in the reply, whether the problem is gone. Report each problem that is still there as a finding, also on a line that no commit since <prior_head> changed.
4. Look for new findings only in the lines of the PR's diff that changed since the commit <prior_head>, in the files under review. Keep this limit also for the claims of the PR body and the readings of the requirement. Keep it also for the instruction documents that a paragraph below names, when this prompt holds such a paragraph.
