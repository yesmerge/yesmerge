# Approval by quote: a refusal of the guard passes on the human's recent words

## Problem

The guard refuses each command that writes production data. Before this change only `devcycle grant`
lifted a refusal, for one exact command, for one run. The human approves work in batches, such as
"i approve to run #872" for an issue whose second command needs about 5 runs, or "go with
recommendations 1 and 3". Each run and each command then needed a new message of the human.

## Decision

The human chose, on 2026-10-14, one general rule over a rule per kind of action:

- A message of the human approves any action it covers, of any kind, for 8 hours from the moment
  the human said it.
- The agent judges what the message covers. Every use of the message is logged where the human sees
  it.
- The guard still stops every dangerous call once. The agent repeats the call only after it confirms
  the refusal with the human's message.

## Design

**A refusal draws a code, as a warning does.** The guard writes a row of `guard_confirmations` for a
refused command call, with `refused = 1`, and prints its code:

```
REFUSED (owner-role): ...
  If the human approved this call in the last 8 hours: devcycle confirm <code> --quote "<the human's message>" --reason "<which words of the message cover this call>", then repeat the call unchanged.
```

**The agent confirms with the human's message.** `devcycle confirm <code> --quote <words> --reason
<why>` checks the quote as `devcycle approve` checks it: the human typed the words in an interactive
session in a checkout of the project. The command also refuses words said more than 8 hours ago, and
words said before the newest stop of the project. The row stores the words, the time they were said
and their session. A refusal's code without `--quote` is refused. A warning's code takes `--quote`
too, but needs none.

**The repeat runs once.** The same call of the same session, inside the confirmation window of 10
minutes, uses the row and runs. A confirmation of a warning never lifts a refusal, because the use
reads only rows of the same kind. The next run of the same command draws a new code, and the agent
confirms again with the same quote.

**The human can stop every approval.** `devcycle approval stop --quote <words>` records the human's
stop for the project. A quote said before the newest stop no longer confirms a refusal, and a
refusal confirmed with such a quote no longer lets its repeat run.

**Every use is visible.** The History tab of the dashboard shows the human's words beside the
agent's reason, for each confirmation by quote.

**What goes away.** `devcycle grant`, the `grants` table, the grant route of a refusal and the rule
that words recorded as a PR's yes cannot also approve a command. Migration 0015 drops the table.
Every refusal draws a code, the refusal of a command and the refusal of a file-writing tool call
such as a Write or an Edit alike. The human chose on 2026-10-14 that no refusal is beyond the
human's approval, also a write of devcycle's own records and settings.

**Unchanged.** `devcycle approve` records the yes of PRs and still binds to each PR's head commit.
`devcycle deliver` stays the route of a merge and of the migration that a PR carries.

## Limits accepted

devcycle proves that the words are the human's own and recent. devcycle cannot prove that the words
cover the call. The agent's `--reason` names the words that cover the call, and the History tab shows
both to the human.

## Size forecast

- Source lines: about +60 net. The grant code goes, about 120 lines, and the confirmation by quote,
  the stop and the use of a confirmed refusal come, about 180 lines.
- Modules: the guard hook, the confirmation store, the approval store, `devcycle confirm`, the
  approval commands, the guard's verdicts and the dashboard's confirmation list.
- Tables: `grants` goes, `approval_stops` comes, and `guard_confirmations` gains four columns.
- Services: none.
- New concepts: the approval of a refused command by the human's recent message, and the stop.

## Terms

- guard: the hook `devcycle hook guard`, which judges each command of a session before it runs.
- refusal: the guard's verdict that stops a call every time until a confirmation by quote lifts it.
- warning: the guard's verdict that stops a call until the session confirms it with a reason.
- code: the four characters that a warning or a refusal prints, which `devcycle confirm` names.
- confirmation window: the 10 minutes after a warning or a refusal in which the session confirms its code, and the 10 minutes after the confirmation in which the confirmed repeat runs.
