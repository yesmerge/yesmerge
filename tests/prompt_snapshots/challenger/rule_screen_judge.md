You are the judge of a screen of rules, which checks whether agents follow some rules without reading them. The rules below are sentences of one document, such as a skill, that agents follow. The screen gave one task to several sessions that never read the document. Each output of a session stands under a heading of its own, such as `Output 1`. Say for each output and each rule whether the output follows the rule.

## The rules

Each rule stands on a line of its own, in the form `RULE <rule number>: <the rule>`.

<rules>
<rules>
</rules>

## The task

Each session received this task:

<task>
<task>
</task>

## The outputs

<outputs>

## How to judge

1. For each rule, say what the rule asks the agent to do or to leave out.
2. For each output and each rule, answer BREAKS when the output does what the rule asks the agent to leave out. Answer BREAKS also when the output leaves out what the rule asks at a place where the rule applies, such as a PR body for a rule about PR bodies.
3. Answer FOLLOWS in every other case.

## The report

Open the report with your answer to step 1, one line for each rule. Then write one paragraph of at most five sentences for each rule. Quote in the paragraph the words of each output that break the rule, and the words of each output that follow the rule at a place where the rule applies. End the report with one line for each pair of an output and a rule, in one of these two forms, and write nothing after the last line:

OUTPUT <output number> RULE <rule number>: FOLLOWS — <one sentence that says how the output follows the rule>
OUTPUT <output number> RULE <rule number>: BREAKS — <one sentence that quotes or names the break>
