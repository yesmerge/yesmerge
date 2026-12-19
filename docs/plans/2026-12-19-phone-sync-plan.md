# Sync the tasks that wait for the human to the phone: plan

## Design spec

`docs/specs/2026-12-19-phone-sync-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S8; all of section 3, *Design* | the sync of the skill `needs-me` | the JSON of `yesmerge inbox --all --json`, `yesmerge inbox open`, the session and sidebar tools of the Claude desktop app |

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
   section names of section 3.2, *The title and the section*. Write what each failure of section 3.5,
   *Failures*, asks of the session.
2. Start the section with the check of S7: without the tool `set_remote_control`, say what the sync
   needs, and stop. Then tell the human that the app asks in one box per task.
3. Add to the description of the skill the words that start the sync, such as "sync my tasks to my
   phone".
4. Describe the sync in the paragraph of `docs/manual.md` that describes `/yesmerge:needs-me`: the
   words that start the sync, the boxes, the titles, the sections and the memory. Name the sync in the sentence
   of `docs/architecture.md` that names the skill.
5. File the first sync with `yesmerge backlog file --label human-action --after <the PR> --parent 22`,
   because only the human can press the boxes. Ask in the issue for one sync at the computer, with
   the phone beside the human, and for three observations:
   - whether the app connected each session, or refused a session that had no process
   - whether the phone shows the new titles
   - whether a second sync took off a session whose task the human answered in between
