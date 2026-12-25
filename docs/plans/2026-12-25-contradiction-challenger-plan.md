# The challenger settles a contradiction between two PRs: plan

## Design spec

`docs/specs/2026-12-25-contradiction-challenger-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S9, S12 and S13; sections 3.1, *The call*, 3.2, *The material*, 3.3, *The answers*, 3.4, *The acts*, 3.5, *Failure paths*, and 3.6, *Lines for a reader*; the parts of section 3.7, *The instructions*, on the signal list and on `--reason` and `--other` of `docs/manual.md` | the signal `contradiction` and `--other` of `yesmerge challenge pr`; the three printed answers and the row that the command prints for each | nothing |
| T2 | S10 and S11; the rest of section 3.7, *The instructions* | the refusal of `yesmerge tier demote --trigger contradiction`; the rows of the `direction-check` skill; the paragraph of the cycle standard | the command, the printed answers and the printed rows of T1 |

## Tasks

```yaml
name: contradiction-challenger
tasks:
  - id: T1
    title: Let the challenger settle a contradiction with a PR of another session
    start_after: []
    forecast: 115
    where: [src/yesmerge/models/challenges.py, src/yesmerge/domain/direction.py, src/yesmerge/domain/tiers.py, src/yesmerge/cli/challenge.py, src/yesmerge/cli/direction_events.py, src/yesmerge/cli/parser.py, src/yesmerge/cli/tier.py, src/yesmerge/prompts/challenger/signals/contradiction.md, tests/prompt_snapshots/challenger/signals/contradiction.md, tests/test_challenge.py, tests/test_direction.py, tests/test_tiers.py, tests/test_prompts.py, docs/manual.md]
  - id: T2
    title: Send the agent to the challenger on a contradiction, in place of yesmerge tier demote
    start_after: [T1]
    forecast: 10
    where: [src/yesmerge/cli/tier.py, src/yesmerge/cli/parser.py, tests/test_tiers.py, tests/test_challenge.py, plugin/skills/direction-check/SKILL.md, src/yesmerge/standards/cycle-standards.md, docs/manual.md]
```

## Task 1

1. Add `contradiction` to `PullRequestSignal` of `src/yesmerge/models/challenges.py`.
2. In `src/yesmerge/domain/direction.py`:
   - Map `contradiction` to `challenge` in `TRIGGER_OF_SIGNAL`.
   - Add the answer texts of section 3.3, *The answers*, and their stored values, as
     `_ANSWER_OF_SMALL_CHANGE_TEXT` maps the texts of the small-change check. Make `read_answer` and
     `answer_words` use them at the signal `contradiction`.
   - Make `challenged_signal` take the other PR, and refuse the cases of S2.
3. Make `answer_reason_words` of `src/yesmerge/domain/tiers.py` end the words of `ask the human`
   with the quote of item 9, as it quotes the item of the process documents.
4. In `src/yesmerge/cli/parser.py`, add `--other` to `yesmerge challenge pr`, and pass it in the
   field `other` of `PullRequestChallenge`. Allow `--reason` at the signal `contradiction` too, and
   say so in the help of both flags.
5. Make `events_of_signal` of `src/yesmerge/cli/direction_events.py` return no event at the signal
   `contradiction`, as at `failed-fixes`.
6. In `src/yesmerge/cli/challenge.py`:
   - Refuse the other PR of S3 before any run, with one GitHub read of the other PR.
   - Make `_case` read no event at the signal `contradiction`, and make `pull_request_prompt` call
     the reason the decision and the two choices there.
   - Write `pull_request.md`, `other.md` and `other.patch` into the material, as section 3.2,
     *The material*, says. Test it on a branch `backlog/<n>`.
   - Act on each answer as the table of section 3.4, *The acts*, says. Print the verdict under
     `the choice to take:` at `take the other choice`.
   - Make `next_step` send the agent to the skill's row of each answer at the signal
     `contradiction`, also at `keep this choice`.
7. In `src/yesmerge/cli/tier.py`, make the kept note name no command.
8. Write `src/yesmerge/prompts/challenger/signals/contradiction.md` from section 3.3, *The answers*,
   and its snapshot. Name the three files of section 3.2, *The material*, in the paragraph, and give
   the sentence of S12.
9. In `docs/manual.md`, add `contradiction` to the list of the signals on one PR at the place of
   `PullRequestSignal`, and describe `--other` and `--reason` at the signal `contradiction`.
10. Write a test for each requirement of S1 to S9, S12 and S13, and one system test that runs
    `yesmerge challenge pr --signal contradiction` with a faked challenger run at each answer, at
    both values of the switch and at both tiers.
