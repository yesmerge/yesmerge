# The fields of a recorded finding

When you record a round, write these fields of each finding in the triage file.

## `gate_failed`

`gate_failed` is the number of the first gate that the finding failed in *The 3-gate protocol* of
the `independent-review` skill. Write `1` for **Correct?**, `2` for **Worth it?** and `3` for
**Doesn't complicate?**. Write `none` for a finding that passed all three gates.

## `fix_disposition`

`fix_disposition` records what you did with the fix that the reviewer proposed.

| Value | When |
|---|---|
| `as-proposed` | you applied the fix as the reviewer wrote it |
| `adapted` | you kept the reviewer's approach and changed the details, such as a name |
| `replaced` | you applied a fix of your own, such as a fix in another function |
| `escalated` | the finding is escalated, as *Escalated findings* of the `independent-review` skill says |
| `none` | the finding failed a gate, so you applied no fix |

## `escalation_reason`

`escalation_reason` names the rule of *Escalated findings* of the `independent-review` skill that
escalated the finding. Write it on each escalated finding, and leave it out on every other finding.
When two rules hold, write the value of the first row that holds.

| Value | The rule |
|---|---|
| `tier` | the fix would change the PR's tier, or would add an item to the tier-human list |
| `cause` | the finding is on code and names the requirement or the design as its fix |
| `measure` | `yesmerge complexity fix` printed `escalate the finding` for the fix |

## `score`

- **What it measures**: `score` is a whole number from 1 to 10. It says how much the finding
  matters when its claim is true.
- **Every finding**: Give a score also to a finding that failed a gate.
- **The finding alone**: Decide `score` from the finding, whatever `fix_disposition` you wrote.
- **Own score**: For two findings on one defect, score each finding by its own text, as its
  reviewer filed it.

| Score | The finding names | Such as |
|---|---|---|
| **9–10** | data loss, an outage, a security hole, or a wrong result that nothing reports | a write that cannot be undone, a check that passes when it should fail |
| **7–8** | a real bug or a contract violation that tests would not have caught | a bug that no test catches but an error message shows, a rule of a document that contradicts another rule, an invariant that nothing enforces, a stored value that can disagree with its source, a name that says something other than what its value holds |
| **4–6** | code that works and is harder to work with than it needs to be | a function that does three things, a time without its unit, one decision in two places |
| **1–3** | a defect that costs little to leave and little to fix | import order, a stale reference, a wording nit |

- **7 versus 4**: Score 7 or higher when the defect produces a wrong result, and 4 to 6 when the
  result is only awkward.
- **8 or 9**: A wrong result scores 9 or higher when nothing, no test, no error and no log line,
  would have reported it.
- **End case**: Score an end-case finding from 4 to 6 when gate 2, Worth it?, found that its
  problem cannot occur now.
- **Deletion**: For a finding that asks to delete code, assume that the reviewer is wrong and that
  the code is still in use. Score the harm that the deletion would then do, such as 9 for the
  deletion of a check that still stops a bad write.
