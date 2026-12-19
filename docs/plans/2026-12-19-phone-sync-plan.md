# Sync the tasks that wait for the human to the phone: plan

## Design spec

`docs/specs/2026-12-19-phone-sync-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S9; all of section 3, *Design* | the sync of the skill `needs-me` | the JSON of `yesmerge inbox --all --json`, `yesmerge inbox open`, the session and sidebar tools of the Claude desktop app |

## Tasks

```yaml
name: phone-sync
parent: 22
tasks:
  - id: T1
    title: Sync the waiting tasks to the phone in the skill needs-me
    start_after: []
    forecast: 0
    where: [plugin/skills/needs-me/SKILL.md, docs/manual.md, docs/architecture.md]
```

## Task 1

1. Add a section *Sync the tasks to the phone* to `plugin/skills/needs-me/SKILL.md`, after *Open the
   session of a task*. Write the steps of section 3.4, *The steps of the sync*, with the title and the
   section names of section 3.2, *The title and the section*, the lookup of section 3.3, *The app's
   session of a task*, and the lock of section 3.6, *One sync at a time*. Write what each failure of
   section 3.5, *Failures*, asks of the session.
2. Start the section with the check of S7: without the tool `set_remote_control`, say what the sync
   needs, and stop. Then tell the human that the app asks in one box per new connection.
3. Add to the description of the skill the words that start the sync, such as "sync my tasks to my
   phone".
4. Describe the sync in the paragraph of `docs/manual.md` that describes `/yesmerge:needs-me`: the
   words that start the sync, the boxes, the titles, the sections and the memory. Name the sync in
   the sentence of `docs/architecture.md` that names the skill.
5. File the first sync as a backlog issue under the parent #22, with the label `human-action`, because
   only the human can press the boxes. Write the command in the section "After the merge" of the PR
   body, so that it runs before `yesmerge complete`, which can close #22. Ask in the issue for these
   steps, at the computer and with the phone beside the human:
   1. Say "sync my tasks to my phone". Note whether the app connected each session, or refused a
      session that had no process.
   2. Read on the phone whether it shows the new titles.
   3. Answer one synced task, wait until its session ends its turn, and sync again. Note whether the
      sync took that session off the phone.
