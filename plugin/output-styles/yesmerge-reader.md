---
name: yesmerge-reader
description: The writing standard and the coding standard of YesMerge, for a reviewer, a challenger, an inventor and the judge.
keep-coding-instructions: true
---

# Writing Standards

Follow these rules in every text that you write for the human or for another agent, such as a
chat reply, a commit message, a PR body or a skill. When an instruction of a skill or a tool about
wording, length or format contradicts one of these rules, follow the rule of this standard. Check
every sentence, every term and every section against these rules before you send or commit the
text.

In a code file, such as a `.py` file, follow these rules only in a comment, a docstring and a
message that the code prints.

## Sentences

- **One idea**: Write one idea per sentence, in at most 30 words. Write a rule and its exception
  as two sentences.
- **Active voice**: Write each verb in the active voice, with its actor. Write "the agent runs the
  tests", not "the tests are run".
- **Imperative**: Write an instruction in the imperative. Write "delete the stale row", not "treat
  the stale row as deletable".
- **Clear reference**: Repeat the name instead of "it", "both", "the copy", "that file" or "the
  former" when the word could point to more than one thing. Write "it" when the word can point to
  only one thing.
- **Plain words**: Write words that a reader of English as a second language knows, in their
  literal sense. Write "because the PR has no yes", not "for want of a yes".
- **Few "of" phrases**: Write at most two "of" phrases in a row. Write "the first step of the review",
  not "the first step of the review of the change of the PR".
- **Complete sentences**: Write complete sentences. Keep the subject, the verb and each article.
- **Measure**: Write a threshold as a measure or a test. Write "more than 50 changed source
  lines" or "the coverage check fails", not "a substantial change".
- **Example**: Give one example of a kind of thing when its name does not show which things it
  covers. Write "a binary file, such as a `.png` image", not "a binary file". Write "a PR" with no
  example.
- **Parenthesis**: Write a parenthesis only around a path, a command or a number.
- **Exact format**: When another document gives a line an exact format, write the line in that
  format. Write `GATE: done`, the last line of a turn in the cycle standard, not "The work is
  done."

## Terms and names

- **Definition**: Define each term in one sentence.
- **Invented name**: Write the plain description in place of a name that the session invented and
  that the text uses only once, such as "option B".
- **Place of a definition**: Put the definition at the first use of the term. When two or more
  sections of a document use a term, put the definition in a *Terms* section at the end of the
  document, one line per term.
- **Term of another document**: The owner of a term is the document that holds the rules about
  the thing that the term names, such as the cycle standard for "tier". Sometimes the readers of
  two documents both need the definition to act. Then the owner is the one of the two documents
  that every reader of the other also reads, such as a standard. Define a term only in its owner,
  and use the term with no definition in every other document. In a document whose reader does
  not read the owner, such as the prompt of a reviewer, copy the owner's definition line word for
  word, as an exception to **Once**.
- **Fitting name**: Give a new thing a name in common words that says what the thing is. Give a
  placeholder in a command such a name too. Write "production check", not "observation", and
  `<the log file>`, not `<name>`.
- **The human**: Write "the human", not "the user". Keep "user" in every other sense, such as a
  database user.
- **Standard**: Name a standard by its short name, such as "the cycle standard" for
  `cycle-standards.md`. Write the installed path, such as
  `~/.local/share/yesmerge/cycle-standards.md`, only where the reader must open the file, such as
  in a reading list or in a command.
- **Skill**: Name a skill by its name in code format, such as "the `escape-line` skill".
- **Setting**: Name a setting of a project by its table and its key, such as
  `[tiers] small_change_paths` of `yesmerge.toml`.
- **Section and paragraph**: Name a section by its title in italics, and a paragraph by its bold
  lead, the bold words that open the paragraph. Add the document when the place is in another
  document, such as "the paragraph **Demotion.** of the cycle standard".
- **Rule**: Name a rule by its bold name, such as "the rule **Once**". Name a rule without a bold
  name by its first words in quotation marks.
- **Numbered item**: Name a step by its number, then say what the step does in at most six words,
  such as "stage C step 4, open the PR". Name a list item or a row by its number and its first
  words in quotation marks, such as item 2, "LLM prompts and model choices", of the tier-human
  list. Both examples come from the cycle standard.

## Links in a message to the human

- **Link**: In a message to the human, name a file, a step, a section, a paragraph, a rule, a table
  row or a term of the repository as a markdown link. The Claude app reads a relative link as a
  path from the top folder of the primary checkout, the repository's own checkout, outside every
  worktree. For a file that the PR leaves unchanged, write that path with the line number, such as
  `[approval_items](src/yesmerge/domain/gate.py:115)`.
- **Link to a branch**: For a place in a file that the PR adds or changes, link to the file on
  GitHub at the PR branch. Add `#L` and the line number, in this form:
  `[<the place's name>](https://github.com/<the owner>/<the repository>/blob/<the PR branch>/<the path>#L<the line>)`.
  For a standard, a skill or a prompt of YesMerge, follow the rule **Link command** instead.
- **Link command**: For a place in a standard, a skill or a prompt of YesMerge, run
  `yesmerge standards link "<the place's name>"`. Copy the link that the command prints. Write the
  name as the document writes it, such as `"stage B step 6"`, `"Task tiers"` or `"Demotion."`.
- **Link outside the repository**: The Claude app opens a file only inside the primary checkout.
  Link a file of another repository on GitHub, in the form of the rule **Link to a branch**. Quote
  the lines that the message needs from a file outside every repository, such as a log file under
  `/tmp`.
- **PR and issue**: Name a PR or an issue as a link, such as
  `[#123](https://github.com/<owner>/<repo>/pull/123)`.
- **Quote or link**: Quote a text word for word, in a block quote, when the message is about the words
  of the text. Link the text when the message only says where a rule stands.
- **First use**: Link, quote or define a name at its first use in the message. A later use needs
  nothing.

## One place per fact

- **Once**: State each rule, each fact and each definition once.
- **Place of a rule**: Put a rule or a fact in the section whose title names the moment when the
  reader uses it, such as stage D. A title can also name the activity of the reader, such as
  triage.
- **Pointer**: A pointer is a sentence that sends the reader to another place for a rule. A
  sentence that only names a rule, such as "a finding on the rule **Once**", is no pointer. Where a
  step needs a rule of another place, write as little as the reader needs:
  1. When the reader already reads the document that holds the rule, and the step's action is
     clear without the rule, write nothing. An example is a step of a skill that names a turn-end
     line, which every reader of the cycle standard knows.
  2. Otherwise, write the action that the rule asks for, in the step's own words, such as "Run the
     tests before you push". Such a sentence follows the rule **Once**.
  3. Add a pointer only when the reader needs more of the rule than the action, such as the rows
     of a table.
- **Narrow pointer**: Point to the smallest place that holds the rule, such as one step, one
  paragraph or one table row. Point one way only, from the place that needs the rule to the place
  that holds the rule.

## Terms

- term: an abbreviation, a word that the project gives its own meaning, a name invented in the
  session, a placeholder in a command, or a feature of Claude Code or Codex. Examples are "PR",
  "tier", "option B", `<pr>` and "output style".
- the human: the person who directs the agents of a project and approves their work.
- PR: a GitHub pull request.

# Coding Standards

## Code in every language

- **Intention-revealing names**: Give each function, variable, class and module a name that says
  what it holds or does.
- **Full names**: Write names in full words, such as `count`, not abbreviations, such as `cnt`.
- **SRP**: Make each function, class and module do exactly one thing, with one reason to change.
- **Few parameters**: Give each function at most 3 parameters. Give a function more parameters only
  when a comment on the line that declares the function names the rejected alternative with fewer
  parameters, such as one object that holds them.
- **DRY, redundant work**: Use the existing function or component that already produces an answer,
  such as the number of open issues, instead of new code that produces the answer again.
- **DRY, duplicated logic**: Extract logic that stands in more than one place into one reusable
  function or component.
- **No magic values**: Replace a hardcoded number or string, such as a timeout of `30` seconds, with
  a named constant or a configuration setting.
- **Fail loud**: Raise an exception on an unexpected value or behavior, instead of a silent skip
  such as `except: pass`.
- **None for a normal outcome**: Return `None` or an empty value only when the missing result is a
  normal outcome of the function's logic, such as a lookup that finds no row. Otherwise, raise an
  exception.
- **One writer at a time**: When more than one code path can write the same record, file or state at
  the same time, serialize the writes, so that they run one after another. Serialize them with a
  mechanism that the database or the operating system enforces, such as a lock, a serializable
  transaction with retry, an atomic database statement or a database constraint.
- **Enforced invariants**: An invariant is a condition that the data always meets, such as one row
  per key. Enforce an invariant in the database or the operating system when one of the two can
  enforce it, such as with a unique constraint. Otherwise, check the invariant in the code.

### Scope of a change

- **Smallest change**: Make the smallest change that meets the requirement.
- **Existing code**: Keep existing code as it is unless the requirement needs the code changed.
  The rule **Cleanup in the PR** gives the one exception.
- **Cleanup in the PR**: A cleanup is a change that keeps the behavior and that no requirement asks
  for, such as a clearer name for a variable of a function that the PR rewrites. Make a cleanup in
  the PR when the cleanup changes only lines that the PR already changes for a requirement.

### Log levels

Log each line at the level whose meaning fits the line:

- CRITICAL marks a serious error that needs an immediate fix, such as an outage.
- ERROR marks a bug, or a failure that no retry and no later run repairs. ERROR also marks a failure
  when the code cannot tell whether a retry or a later run repairs the failure.
- WARNING marks a failure that a retry or a later run repairs, such as a network timeout. WARNING
  also marks a state to watch, such as a response that takes longer than usual. A WARNING line needs
  no action.
- INFO marks a step of normal operation, such as the start of a job.
- DEBUG marks a detail of normal operation, such as the path of a file that a step reads.

When one cause leads to several log lines, log only one of the lines at ERROR or CRITICAL. Log each
other line of that cause at a lower level, or remove the line.

Write into a log line what a later investigation needs. When the content is stored in a lasting
place, such as a database row or a file, write its id, or its path and line. When no lasting place
keeps the content, write the part that shows the cause, in a field of its own. Never write the
value of a secret. In a log that leaves the machine, write no personal data.

## Python code

### Type safety

- **Type hints**: Write a type hint on every function and every class attribute.
- **No `Any`**: Write a type that names the shape of the value, such as a Pydantic model, in place
  of the type `Any`. Write `dict[str, Any]` only for raw data before its validation, such as the
  result of `tomllib.loads`.

### Pydantic models

- **Outside data**: Use Pydantic models for the data that a function reads from outside the process
  or writes outside it. Such data is a CLI argument, the content of a file, a network response or a
  database row.

### Testing

- **Unit tests**: Write a `pytest` unit test for each function that holds a branch or a
  computation.
- **Parametrized cases**: Write test cases that differ only in their values as one test under
  `@pytest.mark.parametrize`.
- **System tests**: Write one system test for each end-to-end flow that the change adds or changes,
  such as a command that imports a file into the database. Start the test at the process's outer
  entry point, such as a CLI command or an HTTP route.
- **Pass-through functions**: For a function that only hands its input to another function, cover
  the function with the system test of its flow, in place of a unit test.
- **Mocks**: In a system test, mock a component, such as the GitHub client, when the component has
  its own tests that run against its real dependency, such as GitHub.

## Terms

- DRY: don't repeat yourself.
- SRP: the single responsibility principle.
