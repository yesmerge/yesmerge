# When a reviewer run fails

`yesmerge review launch` launches a failed reviewer run again, and waits for free memory after a
run that memory pressure ended. In round 2, it launches a run of the substitute vendor in place of a
failed run: Codex for Claude, and Claude for Codex and for Gemini. After the last failed launch of
a run, the launch writes the status of each launch into the launch files. It then prints the step
that is left for you.

For each reviewer run whose last launch failed, the run of the reuse reviewer included:

1. Write the triage file of the run with `"findings": []`.
   - **Stopped run**: Write `"status": "timeout"` when you stopped the run yourself.
   - **Rejected token**: Write `"status": "auth"` when the log of the run names a rejected token,
     such as a `401`.
   - **Denied call**: Write the `independence_note` that *A denied call* gives when the log of the
     run says that a call `has been denied`.
2. Take the step that the launch printed.

## A denied call

When `claude.log` says that a call `has been denied`, the settings file of the Claude reviewer
refused a command or a folder that the reviewer needed.

- **Note**: Start the `independence_note` of the reviewer run with `permission:` and what the
  settings file refused.
- **Issue**: File a backlog issue that adds the command or the folder to the settings file that
  `yesmerge review reviewer-settings` prints.
- **After the merge**: Launch the run of this vendor again only after the issue's PR merged, with
  `yesmerge review launch --pr <pr> --review-number <k> --vendor <its vendor>`. For the reuse
  reviewer, write `--reuse --spec-pr` in place of `--vendor <its vendor>`.
