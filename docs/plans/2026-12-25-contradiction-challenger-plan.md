# The challenger settles a contradiction between two PRs: plan

## Design spec

`docs/specs/2026-12-25-contradiction-challenger-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S11; sections 3.1, *The call*, 3.2, *The material*, 3.3, *The answers*, 3.4, *The acts*, 3.6, *Failure paths*, 3.7, *Lines for a reader*, and 3.8, *The instructions* | the signal `contradiction` and `--other` of `yesmerge challenge pr`; the stored answers with the key `contradiction:<n>`; the refusal of `yesmerge tier demote --trigger contradiction`; the three rows of the direction-check skill | nothing |
| T2 | S12 and S13; section 3.5, *The answers of the two PRs* | the read of the newest answer of one work item at one signal and key; the mirrored answer before the run; the demotion on item 9 after two answers that disagree | the stored answers and the key of T1 |

## Tasks

```yaml
name: contradiction-challenger
tasks:
  - id: T1
    title: Let the challenger settle a contradiction with a PR of another session
    start_after: []
    forecast: 125
    where: [src/yesmerge/models/challenges.py, src/yesmerge/domain/direction.py, src/yesmerge/domain/tiers.py, src/yesmerge/cli/challenge.py, src/yesmerge/cli/parser.py, src/yesmerge/cli/tier.py, src/yesmerge/prompts/challenger/signals/contradiction.md, tests/prompt_snapshots/challenger/signals/contradiction.md, tests/test_challenge.py, tests/test_direction.py, tests/test_tiers.py, tests/test_prompts.py, plugin/skills/direction-check/SKILL.md, src/yesmerge/standards/cycle-standards.md, docs/manual.md]
  - id: T2
    title: Keep the challenger's answers on both PRs of one contradiction in step
    start_after: [T1]
    forecast: 65
    where: [src/yesmerge/cli/challenge.py, src/yesmerge/store/challenges.py, tests/test_challenge.py]
```

## Task 1

1. Add `contradiction` to `PullRequestSignal` of `src/yesmerge/models/challenges.py`, and add the
   function `contradiction_key`, which gives `contradiction:<n>` for the other PR `n`.
2. In `src/yesmerge/domain/direction.py`:
   - Map `contradiction` to `challenge` in `TRIGGER_OF_SIGNAL`.
   - Add the answer texts of section 3.3 and their stored values, as the texts of the small-change
     check are mapped. Make `read_answer` and `answer_words` use them at the signal `contradiction`.
   - Make `challenged_signal` take the other PR, and refuse the cases of S2.
3. Make `answer_reason_words` of `src/yesmerge/domain/tiers.py` end the words of `ask the human`
   with the quote of item 9, as it quotes the item of the process documents.
4. In `src/yesmerge/cli/parser.py`, add `--other` to `yesmerge challenge pr`, and pass it in the
   field `other` of `PullRequestChallenge`. Allow `--reason` at the signal `contradiction` too, and
   say so in the help of both flags.
5. In `src/yesmerge/cli/challenge.py`:
   - Refuse the other PR of S3 before any run, with one GitHub read of the other PR.
   - Store the key `contradiction_key(other)` in the subject of the run.
   - Write `other.md` and `other.patch` into the material, as section 3.2 says.
   - Act on each answer as the table of section 3.4 says. Print the verdict under
     `the choice to take:` at `take the other choice`.
6. In `src/yesmerge/cli/tier.py`, make `yesmerge tier demote --trigger contradiction` refuse, and
   print the `yesmerge challenge pr` command of section 3.1 and the sentence on another repository.
   Make the kept note name `yesmerge challenge pr` as the recorder.
7. Write `src/yesmerge/prompts/challenger/signals/contradiction.md` from section 3.3, and its
   snapshot. Name `other.md` and `other.patch` in the paragraph.
8. Change the direction-check skill, the paragraph **Demotion.** of the cycle standard and
   `docs/manual.md` as section 3.8 says. Invoke the `writing-instructions` skill first.
9. Write a test for each requirement of S1 to S11, and one system test that runs
   `yesmerge challenge pr --signal contradiction` with a faked challenger run at each answer and at
   both values of the switch.
