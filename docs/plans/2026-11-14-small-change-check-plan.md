# The small-change check, with the answers small and not small: plan

## Design spec

`docs/specs/2026-11-14-small-change-check-design.md`. Section 5 of the design spec defines the term
of this plan.

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S16; sections 3.1 to 3.7 | the small-change check with the answers `small` and `not small`, its `list-item` demotion, and its rule in the paragraph **Demotion.** of the cycle standard | nothing |

## Tasks

```yaml
name: small-change-check
tasks:
  - id: T1
    title: Name the protected-change run the small-change check, with the answers small and not small
    start_after: []
    forecast: 35
```

## Task 1

1. Add `answer_words` and `run_name` to `src/devcycle/domain/direction.py`, as section 3.1, *The
   words of an answer and of the run*, says. Make every caller of S3 read them. Remove the copies of
   `_TEXT_OF_ANSWER` that the new functions replace.
2. Rewrite the prompt `src/devcycle/prompts/challenger/protected_change.md` as section 3.2, *The
   prompt and the reader*, says. Change `read_answer` to the new answer words, and update the
   prompt snapshots under `tests/prompt_snapshots/` that the prompt change alters.
3. Change `_act` and `_to_human` of `src/devcycle/cli/challenge.py` as section 3.3, *The
   demotion*, says. Print the next step of S11 and the approval line of section 3.3.
4. Change `_ANSWER_REASON`, `_the_diff_clears`, `cleared_demotions` and `tier_reason` of
   `src/devcycle/domain/tiers.py` as sections 3.3 and 3.4, *The promotion*, say. Read the `ITEM:`
   line of a stored report with `_answer_values` and `_list_item` of `direction.py`.
5. Write tests for S1, S2, S5 to S11. Cover an old row with the trigger `challenge` and a new row
   with the trigger `list-item`, each with `ITEM: 8`, with `ITEM: none` and without an `ITEM:` line. Cover the issue yes
   of section 3.5, *The approval*, in the tests of the gate's check `approval`.
6. Invoke the `writing-instructions` skill. Then change the cycle standard, the `direction-check`
   skill, the `writing-instructions` skill and the `messages-to-the-human` skill as section 3.6,
   *The instruction documents*, says.
7. Add the small-change check to the agent runs of `docs/architecture.md`, beside the challenger.
8. Run `git grep` for "Challenger" headers, `challenger answered`, and "the challenger" beside
   `protected-change`, in `src/`, `tests/` and `docs/architecture.md`. Fix each hit that the change
   makes false.
9. Run `uv run pytest tests/test_direction.py tests/test_challenge.py tests/test_tiers.py
   tests/test_gate_rules.py tests/test_standards.py` and the snapshot tests of the prompts. Use the
   test files that exist for the changed modules where a name above differs.
10. Open the PR at tier human on item 8, `Tier: human — list item 8: "the process documents"`,
    because the PR changes the cycle standard, what the human approves.
