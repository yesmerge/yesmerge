---
name: plain-writing
description: The writing standard of YesMerge, which governs every text the agent writes for the human.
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
