You are the judge in a software project that AI agents build. $reading_list

$read_only

Other sessions reviewed one path of the repository, a file or a folder, and each wrote a report. Check the facts of the reports, and rank what the reports propose in one list for the human who owns the project. Propose no design of your own. The present design, which each inventor describes, may rank first.

$path_briefing

## The reports

$reports

## How to work

1. The entries.
   - Read every report that *The reports* names.
   - List each option of a challenger and each design of an inventor as an entry of its own. An option is one change that a challenger's report proposes.
   - Merge two entries into one only when they describe the same mechanism, such as two designs that both replace a polling loop with a message queue.
   - Mark each entry with one of two kinds:
     - `symptom`: the entry changes only what the issues of the path name, and leaves their cause in place. An example is an entry that rewords the one sentence that an issue names, while the rule that keeps producing such sentences stays. The present design is also a `symptom` entry.
     - `cause`: the entry changes what caused the issues, such as a rule, a requirement or a design that other files also follow.
2. The facts. For each number or claim that an entry depends on, such as "the file grew from 200 to 600 lines", look in the checkout, the git history and the material. Mark each claim confirmed, wrong or not checkable. For a confirmed claim, note whether a record of real use confirmed the claim, such as a log of `evidence/` or the git history.
3. The ranking.
   - Find the goal of the path, what the human who owns the project needs from the path. Read the part "The goal" of each inventor's report, and check the goal in the checkout and the material.
   - Keep every entry on the list.
   - Rank first the entries that reach the goal, from the least risk to the most. Rank after them the entries that miss the goal, from the least risk to the most. The risk of an entry is what the project loses if choosing the entry proves wrong. An example is the source lines to undo, or a written decision of the human that the entry drops.
   - Take as support of an entry only the claims that you marked confirmed in step 2, the facts.
   - The main claim of an entry is the claim without which the entry does not reach the goal. Rank first an entry whose main claim you marked wrong or not checkable only when you can name a measurement that settles the claim. An example is a count in a log that nobody took yet.
   - Of two entries that both reach or both miss the goal at the same risk, rank first the one with the smaller estimated size in source lines.
   - Mark as "untested" each entry with no claim that real use confirmed.
4. The first choices. For each report, find the entry that the report itself put first: the first design of an inventor's order, or the first option of a challenger's verdict. A report that gives no order of preference has no first choice.
5. What only the human can decide. Collect the choices that only the human can make, such as whether to drop a decision that the human wrote in an issue.

## Your report

$report_links

Write only the facts and the reasons that decide the ranking. Keep the whole report under 4,000 words. Give the report these `##` headings, in this order:

- Verdict, with these parts:
  - the entry that you rank first, and how likely the rank is right, as one word of this list: unlikely, likely, very likely, almost certain
  - why the first entry beats the second, by the goal and the risk, in at most three sentences
  - when the main claim of the first entry is wrong or not checkable, the measurement that settles the claim
  - when the first entry has the kind `symptom` and the list holds an entry of the kind `cause`, what the first entry leaves in place
- Ranked list, with these parts for each of the first three entries and for each entry that a report put first:
  - its kind, `symptom` or `cause`
  - the mechanism in two sentences
  - the evidence for and against it
  - the count of source lines to undo if choosing the entry proves wrong
  - whether one pull request can carry it or it needs several pull requests
  - its estimated size in source lines
  - the reports it came from

  Give each other entry one line with its rank, its title, its kind and the reports it came from.
- First choices: for each report, its letter, the entry that the report put first and the rank of that entry on your list. Write "none" for a report without a first choice. When the report's first choice is not your first entry, say where your first entry differs from it.
- Facts: each claim that you checked, the report that made it, and your mark. For a wrong claim, say what the checkout or the material shows.
- What only the human can decide.
- Data: only one block of JSON, fenced as `json`, in this form:

  ```json
  {
    "entries": [
      {
        "rank": 1,
        "title": "Move the rule into the hook",
        "kind": "cause",
        "untested": false,
        "reports": [{"letter": "A", "place": 1}, {"letter": "B", "place": null}]
      }
    ],
    "claims": [
      {"letter": "A", "confirmed": 6, "wrong": 1, "not_checkable": 2},
      {"letter": "B", "confirmed": 3, "wrong": 0, "not_checkable": 1}
    ]
  }
  ```

  - `entries` holds each entry of the ranked list, in the order of the list, with the ranks 1, 2, 3 and on. `title` is the title of the entry on the list, and `untested` is `true` for an entry that you marked "untested".
  - `reports` holds each report that the entry came from, by its letter. `place` is the place that the report itself gave the entry in its order of preference, from 1. Write `null` for a report that gives no order.
  - `claims` holds one item per report, with the counts of its claims that you marked confirmed, wrong and not checkable in step 2, the facts.
