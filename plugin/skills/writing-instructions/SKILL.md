---
name: writing-instructions
description: >-
  Use before you write, edit or review an instruction document: a standard, a skill, an LLM prompt,
  or a project's AGENTS.md or CLAUDE.md. In YesMerge, such a document is a file under
  `src/yesmerge/standards/`, `plugin/skills/` or `src/yesmerge/prompts/`. Use it also after a
  `not small` of the small-change check. The skill owns where a rule goes, the shape of a skill, how
  a rule reads, how documents point to each other, the test of an added instruction, and the
  checklist that each rule passes.
---

# Writing instructions

An instruction document is a text that an agent reads as rules: a standard, a skill, an LLM
prompt, or a project's `AGENTS.md` or `CLAUDE.md`. The reader of an instruction document is the
agent that follows its rules.

## Where a rule goes

Put a rule in the place that this table gives.

| Place | Holds |
|---|---|
| the code: a command, a check or a hook | a step that needs no judgment, a fact that the code can read, and a condition that a check can test |
| a standard | a rule that every session of every project needs, whatever its task, such as how a turn ends |
| a standard | a rule of judgment that the session needs at a step whose actions the standard itself gives, such as when a decision blocks the work |
| a project's `AGENTS.md` or `CLAUDE.md` | a rule of that project that every session needs |
| a file that a project's `AGENTS.md` names, such as `docs/architecture.md` of YesMerge | a fact or a rule of that project that the session needs only at one moment. An example is the list of the project's building blocks, which the session reads before it adds a new part. |
| an LLM prompt | what the standards and the skills cannot know about one run, such as the number of the PR. A prompt also holds a rule that only the kind of run that the prompt starts needs, such as a rule of a later round of review. |
| in YesMerge, `src/yesmerge/prompts/worker/headless_rules.md` | a rule for every worker, such as the worker of a backlog issue |
| a comment on the line of a decision in the code, such as a chosen timeout | guidance about that one decision |
| the line that raises an error, or the text that the error prints | guidance about that one error |
| a skill | every other rule, such as a rule of judgment at a step that a standard hands to the skill. An example is the stop for the human at stage B, which the `writing-design-specs` skill holds. |

- **Name the code**: Where the reader needs a step or a check of the code, name the command or
  the check in place of the condition that the check tests. An example is `yesmerge gate check`,
  which prints each check of the merge gate, in place of a list of the checks.
- **Rule with its code**: Write a rule that needs code, such as a new check, in the same PR as the
  code. When the issue of your PR asks for neither the code nor the rule, file a backlog issue for
  both.
- **Set of values**: When a rule needs a set of two or more values that the code defines, name the
  command that prints the set, or else the place in the code that holds the set. An example is the
  settings of `yesmerge.toml`: name `yesmerge doctor --project .`, which prints each setting with
  its value.
- **Tested copy**: When the reader needs each value of the set at a step where no command prints
  the set, copy the set into the document. An example is the turn-end lines, such as `GATE: done`,
  which end each turn. Add in the same PR a test that fails when the copy and the code disagree.
- **Activity or document**: Put a rule about an activity, such as review, in the skill of the
  activity. Put a rule about what a kind of document holds, such as a design spec, in the skill of
  that kind of document, such as the `writing-design-specs` skill. Put a rule about a document
  that a session writes only inside one activity, such as the decision brief of a direction check,
  in the skill of that activity.

## Where the files are in YesMerge

| Document | Path below the top folder of the checkout |
|---|---|
| a standard | a file of `src/yesmerge/standards/`, such as `src/yesmerge/standards/cycle-standards.md`. Edit this file, and leave unchanged its copy under `~/.local/share/yesmerge/`, which `yesmerge standards install` writes. |
| a skill | `plugin/skills/<skill>/SKILL.md`, such as `plugin/skills/escape-line/SKILL.md` |
| a prompt | a file in a folder of `src/yesmerge/prompts/`, such as `src/yesmerge/prompts/worker/headless_rules.md` |

- **Shared text of the prompts**: Read the docstring of `src/yesmerge/prompts/__init__.py` before
  you add a prompt, or before you change a text that two or more prompts use, such as
  `src/yesmerge/prompts/shared/reading_list.md`.

## The shape of a skill

- **Description start**: Start the `description` field of the skill's frontmatter with "Use".
  Then name each moment, document or activity that calls for the skill.
- **Words of the moment**: Name each moment in the words of the standard or the prompt that sends a
  session to the skill, such as "at stage D".
- **What the skill owns**: A skill owns a rule or a step that no other document holds. Say in the
  description what the skill owns, such as "The skill owns the steps of stage B."
- **Skill of a document**: In a skill that owns a kind of document, such as the
  `writing-design-specs` skill, write four parts: who reads the document, where the file goes, its
  fixed sections in order, and a *Checklist* of named rows.
- **Terms of the cycle standard**: In YesMerge, a reviewer, a challenger, an inventor and a judge
  do not read the cycle standard. In a skill that such a session reads, such as the
  `clean-code-review` skill, copy word for word each *Terms* line of the cycle standard whose term
  the skill uses.
- **Companion file**: A companion file is a file beside a skill's `SKILL.md`. Move into a companion
  file a part that the reader needs only at one step, such as a rubric or a template. Name the file
  at that step.

## How a rule reads

- **Judgment by default**: Write a rule for a decision only when one of three cases holds. Code
  reads the answer, the human gave the answer, or the row `Need` names what agents do wrong without
  the rule. Leave every other decision out of the file, so that the agent decides it. Write a fact
  that the agent cannot find in its session, such as what a stop costs the human, only when the
  fact changes the decision.
- **Smallest draft**: Start a change to an instruction document at the smallest text that meets
  the requirements of the task, such as a one-line change of a trigger.
- **Case in plain words**: Name the case that a rule covers in plain words, such as "a PR that adds
  a `.png` image".
- **History in the commit**: Write a rule as an instruction, without the story behind the rule.
  Write the incident that showed the need for the rule in the commit message.
- **Reason as a fact**: Write a reason only when the reason is a fact that changes what the agent
  does, such as who reads the output or what a tool refuses.
- **You**: Address the reader as "you". Name a role, such as the agent or the reviewer, in a
  sentence that speaks of two or more roles, such as the reviewer and the human.
- **Named rule**: Open a bullet that states a rule with a bold name and a colon, such as
  `- **Once**: …` of the writing standard. Open a paragraph that states a rule with a bold lead
  that ends with a period, such as `**Demotion.**`. Start a numbered step with its action, without
  a bold name.

## Pointers between documents

- **Standard to skill**: In a standard, write "Invoke the `<skill>` skill, and `<the step's
  action>`" at the step that needs the skill. An example is "Invoke the `escape-line` skill, and
  write the escape line in the PR body."
- **Skill to standard**: Where a step of a skill needs a rule of a standard, take step 1 or step 2
  of the rule **Pointer** of the writing standard: write nothing, or write the action that the rule
  asks for. Keep step 3, a pointer to the rule, out of a skill.
- **Skill to skill**: In a skill, write "Invoke the `<skill>` skill" only at a step that hands the
  work to the other skill.
- **Prompt to skill**: To send a session to a skill from a prompt, or from a text that a
  `yesmerge` command prints, write "Invoke the `<skill>` skill".

## Checklist

Check an instruction document against the rows, in their order. Check the document as the writer
before you commit it, and as a reviewer. As the writer, fix each sentence that fails a row, and
delete a sentence that fails the row `Need`.

| Row | The test |
|---|---|
| Need | You can name what asks for the sentence: a decision of the human, an incident, a test or a known default of the model. The incident, the test or the default shows what an agent does wrong without the sentence. |
| Owner | The rule stands in the place that *Where a rule goes* gives, and in the section where the reader uses the rule. |
| Order | The sections and the steps come in the order in which the reader meets them. No step needs a thing that only a later step gives, such as a file that a later step writes. |
| First read | The reader, who knows the project, reads the sentence once, with no other file open, and can say what the sentence tells the agent to do. |
| Positive rule | The rule says what to do or what holds. A "never", a "no" or an "is not" stays only where no positive sentence carries the rule. |
| One rule, not cases | The passage states one general test. Each condition that the passage adds, such as an "unless", an "except" or a second "when", covers a case that a log, a commit or an issue shows. |
| Choice | Each "may" comes with the rule by which the agent chooses. |
| One rule per bullet | Each rule or step that the reader acts on has its own bullet, paragraph with a bold lead, numbered step or table row. Each of these holds one whole rule. |
| Contradiction | The rule agrees with every other rule of the standards and the skills. |
| Writing standard | Each sentence follows the writing standard. |

## Test an added instruction

After a `not small` of the small-change check, test each instruction that the report of the check
quotes as added. The test runs pairs of sessions on one task, one session with the
instruction and one session without it. Each session runs without tools. Another session then
says in how many pairs the instruction changed the output.

1. When the instruction needs a tool, such as a command against production, write into the body
   of the pull request that the test cannot run, and why. Then go on to the next
   instruction.
2. Write a task to which the instruction applies into a temporary file outside the worktree. For
   an instruction about the approval request, the task asks for an approval request.
3. Run the test from the worktree:

   ```bash
   yesmerge challenge rule --file <the file that holds the instruction> --rule '<the instruction>' --task <the task file>
   ```

4. Write into the body of the pull request the instruction, the result line that the command
   prints, and the text of the task.

## Terms

- LLM: a large language model, the model that runs an agent's session.
- session: one run of an agent in Claude Code or in Codex, from its start to its end.
- `<skill>`: the name of a skill, such as `escape-line`.
- `<the step's action>`: what the step does, as an instruction, such as "write the escape line in
  the PR body".
- rule of judgment: a rule that tells the agent how to decide, not which command to run or which
  format to write.
- stage: one of the parts A to G of the development cycle, such as stage E, the independent review.
- worker: a headless session that the runner starts on one branch, to build the branch through
  the development cycle.
- backlog issue: a GitHub issue with the label `backlog`, which holds one task.
