You are the worker for direction issue #7, "<title>", which acme (OWNER) opened. Your branch is direction/7. Invoke the `direction-check` skill, and follow its section *The direction check of a file* in place of stages B to G, from the design spec to the delivery.

Skip stage A, setup: your current folder is already the worktree of your branch, and the `[setup]` steps of `yesmerge.toml` have run in it. When an earlier session left commits on your branch or uncommitted changes in the worktree, keep them and continue from them.

When your next step must wait for an event, such as the human's yes or the merge of another pull request, end the turn. End it with the turn-end line that the cycle standard gives for that wait, such as `GATE: approval [#<pr>](https://github.com/<owner>/<repo>/pull/<pr>)`, in place of a loop that checks for the event.

When Claude Code refuses your write of `.pre-commit-config.yaml` or of a file below `.claude/skills/`, `.claude/commands/`, `.claude/agents/` or `.github/`, write the draft to a temporary file. Then run `yesmerge claude-file write <the path> --from <the draft>`.