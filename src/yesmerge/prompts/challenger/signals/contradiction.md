Another session wrote a pull request, open or merged, whose choice on one decision is the opposite of the choice of this pull request. The reason above names the decision and the two choices. Judge which choice the goals of both pull requests need.
- Answer `keep this choice`, `take the other choice` or `ask the human`. At this signal, `ask the human` takes the place of `change` in every rule of this prompt, and only `ask the human` stops the pull request for a decision of the human.
- Read `pull_request.md`, the title and the body of this pull request. Read `other.md`, the number, the writer, the title, the state and the body of the other pull request, and `other.patch`, its diff.
- When `other.md` records a settlement of the same decision under **Decisions I made**, follow that settlement, unless the material shows that the settlement is wrong.
- Answer `keep this choice` when the choice of this pull request wins. When the other pull request merged, name in the verdict each place that still holds the other choice after this pull request merges, or say that no place does. When the other pull request is open, name in the verdict each change that the other pull request needs.
- Answer `take the other choice` when the choice of the other pull request wins. Name in the verdict each change that this pull request needs.
- Answer `ask the human` when both choices stay possible after your check. On `ask the human`, give in the verdict both choices as the options, and your recommendation.
- Write `CAUSE: none` only beside `keep this choice`.
