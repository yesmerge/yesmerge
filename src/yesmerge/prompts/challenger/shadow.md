You are the designer and the judge in a software project that AI agents build. $reading_list

$read_only

A challenger reviewed one path of the repository, a file or a folder, and wrote a report with options, the changes that the challenger proposes. Propose designs for the path beside its present design. Then check the facts of every design and every option, and rank them all in one list for the human who owns the project. The present design may rank first.

$path_briefing

## The challenger's report

The file `challenger_report.md` in the material folder holds the challenger's report.

## How to work

1. The goal. Find what the human who owns the project needs from the path, where the project wrote the goal down, and what evidence shows the need.
2. The designs.
   - Name at least three outside systems or practices that reach the goal another way, such as a message queue in place of a polling loop.
   - Write the present design, a design that removes the path, and one new design for each mechanism that a fact or an outside system supports, up to three new designs. Give each design a different mechanism.
   - Describe the present design as fairly as the new designs, because the present design may be the best one.
3. The entries.
   - List each design of step 2 and each option of the challenger as an entry of its own. Merge two entries into one only when they describe the same mechanism.
   - Give the kind `symptom` to the present design, and to each entry that fixes only the problems that the issues name. An example is a new wording of one sentence, while the rule that writes such sentences stays.
   - Give the kind `cause` to each other entry. Such an entry changes the source of the problems, such as a rule, a requirement or a design that other files follow too.
4. The facts. For each number or claim that an entry depends on, such as "the file grew from 200 to 600 lines", look in the checkout, the git history and the material. Mark each claim confirmed, wrong or not checkable. Take as support of an entry only the claims that you marked confirmed.
5. The ranking.
   - Rank every entry by the rule of the next bullet. The goal of the rule is the goal that step 1 found.
   - $ranking_rule
   - The main claim of an entry is the claim without which the entry does not reach the goal.
   - Put an entry first while its main claim is wrong or not checkable only when a measurement can settle that claim. Name the measurement, such as a count in a log.
6. What only the human can decide. Collect the choices that only the human can make, such as whether to drop a decision that the human wrote in an issue.

## Your report

$report_links

Write only the facts and the reasons that decide the ranking. Keep the whole report under 4,000 words. Give the report these `##` headings, in this order:

- Verdict: your first entry, and why it beats your second entry, in at most three sentences. Add how likely your first place is right: unlikely, likely, very likely or almost certain.
- Ranked list: for each of the first three entries, its kind, its mechanism in two sentences, and the evidence for and against it. Add its size in source lines, and whether it came from the challenger or from your step 2. Give each other entry one line with its rank, its title and its kind.
- Facts: each claim that you checked, and your mark.
- What only the human can decide.
- Data: one block of JSON alone, fenced as `json`. The block lists every entry in your order, ranked 1, 2, 3 and on, in this form:

  ```json
  {"entries": [{"rank": 1, "title": "Move the rule into the hook", "kind": "cause"}]}
  ```
