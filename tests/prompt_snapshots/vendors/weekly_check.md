Check the AI vendors that <repo> uses for the changes since <since>, and file one backlog issue for the work that each change asks for. Follow the steps of this issue in place of the development cycle. The check only files issues: change no file, and open no PR.<moved_issue>

## The vendors and their pins

1. Find the vendors that the project uses now, from the SDK imports, the model ids and the CLI calls in the project's code and config. Examples are `anthropic` or `claude` for Anthropic, `openai` or `codex` for OpenAI, and `google.genai` or `gemini` for Google.
2. A pin is a value that the project fixes in its code or config: a model id, an effort level, a price or a CLI version. The setting `[vendors] pin_files` of `yesmerge.toml` names the files that hold pins: <pin_files>. Search for the pins of each vendor, first in those files, then in the rest of the repository.
3. Note each pin of each vendor and the file that holds the pin. Step 5, file the issues, uses this note.

## The changes

4. Read the model, changelog, deprecation and pricing pages of each vendor for these changes since <since>:
   - the retirement date of a pinned model
   - the successor of a pinned model
   - a CLI release that a successor needs, or that changes a flag that the project uses
   - a change in a subscription limit, such as the usage limit of a Claude Code plan
   - a change in the price of a pinned model
   - a new model, a new effort level, a change in an API that the project calls, or a new feature that replaces project code, such as a cache

## The issues

A task is the work in the project that one change of *The changes* asks for, such as the edit of a pinned model id.

Give each task one of two kinds:

- decision: a task that asks the human a blocking decision of the cycle standard. A decision issue waits for the human's answer, and no worker starts on it. A decision issue starts with the question in one plain sentence, then the recommendation. Write after them the background, the facts with their links and the options.
- clear: every other task. A measurement or an investigation that an agent can run is clear. For a choice between two fixes of one problem, pick one fix, and name the other fix in the issue.

An edit of a model id is clear when the vendor names the successor model.

5. File a backlog issue for each task with `yesmerge backlog file`. Add `--label <human_action_label>` for a decision. Add `--label <urgent_label>` for a task that the retirement date of a pinned model asks for. Say in an issue that its PR stops for the human only when the PR matches an item that `yesmerge doctor --project .` prints at `human`. Write in the issue of a clear task:
   - the exact edit
   - each step of the edit in its order, such as a CLI upgrade before the edit of the model id
   - for an edit of a model id:
     - the price of the new id added to the project's prices, with the price of the old id kept
     - that the worker of the issue posts on its PR one output of the old model and one of the new model, on the same prompt
   - the command of the project's own measurement of how well a model does its job, such as an eval run, when the project's `CLAUDE.md` or `AGENTS.md` names one

## The close

6. Write a comment of at most 10 lines that names each vendor checked and each issue filed, with its number and its kind.
7. When you filed one or more issues, post the comment with `yesmerge attention notify <notice_key> --text "<the comment>"`.
8. Close this issue with `gh issue close <this issue's number> --repo <issue_repo> --comment "<the comment>"`.
9. Close YesMerge's record of your work with `yesmerge work close backlog/<this issue's number> --outcome resolved`.
10. End the turn with `GATE: done`.
