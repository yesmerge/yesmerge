Check the AI vendors that <repo> uses for the changes since <since>, file one backlog issue for the work that each change asks for, and write the report of the week. Follow the steps of this issue in place of the development cycle. Write only the report file of step 6, and open no PR.<moved_issue>

## The vendors and their pins

1. Find the vendors that the project uses now, from the SDK imports, the model ids and the CLI calls in the project's code and config. Examples are `anthropic` or `claude` for Anthropic, `openai` or `codex` for OpenAI, and `google.genai` or `gemini` for Google.
2. A pin is a value that the project fixes in its code or config: a model id, an effort level, a price or a CLI version. The setting `[vendors] pin_files` of `yesmerge.toml` names the files that hold pins: <pin_files>. Search for the pins of each vendor, first in those files, then in the rest of the repository.
3. Note each pin of each vendor and the file that holds the pin. Step 5, file the issues, uses this note.

## The changes

4. Read the model, changelog, deprecation and pricing pages of each vendor, and its prompting, migration and best-practice guides, for these changes since <since>:
   - the retirement date of a pinned model
   - the successor of a pinned model
   - a CLI release that a successor needs, or that changes a flag that the project uses
   - a change in a subscription limit, such as the usage limit of a Claude Code plan
   - a change in the price of a pinned model
   - a new model, a new effort level, a change in an API that the project calls, or a new feature that would improve the project, such as a cache
   - a new recommendation or best practice that fits how the project uses the vendor

   A guide does not say when its advice changed. So count as a change also each place where the project differs from what a page or a guide says today, such as a wrong price of a pinned model or a prompt that goes against the vendor's advice.

## The issues

A task is the work in the project that one change of *The changes* asks for, such as the edit of a pinned model id.

Give each task one of two kinds:

- decision: a task that asks the human a blocking decision of the cycle standard. A decision issue waits for the human's answer, and no worker starts on it. A decision issue starts with the question in one plain sentence, then the recommendation. Write after them the background, the facts with their links and the options.
- clear: every other task. A measurement or an investigation that an agent can run is clear. For a choice between two fixes of one problem, pick one fix, and name the other fix in the issue.

An edit of a model id is clear when the vendor names the successor model.

A new feature, a recommendation or a best practice asks for a task only when you can name the specific place in the project to change, such as one prompt file. Write every other one only into the report.

Read the newest earlier report in the folder of `<report_file>`, when one exists, and search the issues of <repo>, open and closed. A change that an earlier report or an issue already names asks for no new task.

5. File a backlog issue for each task with `yesmerge backlog file`, without asking the human first. Add `--label <human_action_label>` for a decision. Add `--label <urgent_label>` for a task that the retirement date of a pinned model asks for. Name a stop of the PR for the human only in an issue whose PR matches an item that `yesmerge doctor --project .` prints at `human`. Write in the issue of a clear task:
   - the exact edit
   - each step of the edit in its order, such as a CLI upgrade before the edit of the model id
   - for an edit of a model id:
     - the price of the new id added to the project's prices, with the price of the old id kept
     - that the worker of the issue posts on its PR one output of the old model and one of the new model, on the same prompt
   - the command of the project's own measurement of how well a model does its job, such as an eval run, when the project's `CLAUDE.md` or `AGENTS.md` names one

## The report

6. Write the report to `<report_file>` every week, also when nothing changed. Create its folder first. Put these parts in the report, in this order, and write "none this week" in a part that has nothing to report:
   1. The line `**Needs you:** yes, <short reason>` or the line `**Needs you:** no`, in exactly this format, because a program reads the line. Write yes when the report recommends any change to the project, or needs the human in another way. Write no when nothing relevant changed.
   2. What needs the human, each with its one action.
   3. What changed at each vendor since <since>, with a link to the vendor's page. Name also each vendor without a change.
   4. The new features, the recommendations and the best practices that fit the project, each with what the project would gain.
   5. The issues filed, each with its number, its title and its kind.
   6. What you considered and left out, each with the reason, such as a change that an earlier report names.

## The close

7. Write a comment of at most 10 lines. Say in its first line whether the report needs the human, and why. Then name each vendor checked, each issue filed with its number and its kind, and the report file `<report_file>`.
8. Send the comment every week, also when nothing changed, with `yesmerge attention notify <notice_key> --text "<the comment>" --link https://github.com/<issue_repo>/issues/<this issue's number>`. The human reads a week without this notice as a failed check.
9. Close this issue with `gh issue close <this issue's number> --repo <issue_repo> --comment "<the comment>"`.
10. Close YesMerge's record of your work with `yesmerge work close backlog/<this issue's number> --outcome resolved`.
11. End the turn with `GATE: done`.
