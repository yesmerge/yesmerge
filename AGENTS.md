When you run in Codex or in the Antigravity CLI, and your task holds no sentence "Your reading
list is", do no work on the project and read no file. Tell the human that YesMerge runs the
development cycle only in Claude Code, and stop.

Before any task, read each file of your reading list.

When the task that starts your session says "Your reading list is", that sentence names your
reading list. For example, the prompt of a reviewer holds such a sentence. Otherwise your
reading list is the three standards of YesMerge:

- `~/.local/share/yesmerge/cycle-standards.md`
- `~/.local/share/yesmerge/writing-standards.md`
- `~/.local/share/yesmerge/coding-standards.md`

Skip a file when your system prompt already holds the file's first heading, such as
`# Writing Standards`. An output style is a file whose text Claude Code adds to the system prompt
of a session. Your system prompt holds the heading when an output style holds the file.
`.claude/settings.json` of this project names the output style `yesmerge:yesmerge-standards`,
which holds the three standards.

When a file of your reading list is missing, stop and ask the human to run
`yesmerge standards install`.

The list of this project's building blocks is `docs/architecture.md`.

**Platforms.** Write a small difference between macOS, Linux and Windows, such as a path, as one
check inside one function. Write a mechanism that differs, such as the group of a child process, as
one module per platform behind one interface, such as `src/yesmerge/origins/child_processes.py`.
`tests/test_platform_checks.py` lists the files that may ask for the platform.

A PR that repairs a broken setup, a security problem or lost data releases at once: follow the
section *An urgent release* of `docs/releasing.md`.
