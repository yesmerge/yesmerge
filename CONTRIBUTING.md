# Contributing to YesMerge

## Where to write

The section *Contact and license* of `README.md` says where to write a bug, a feature request, a
question, a security hole and every other matter.

## What the tool includes

The maintainer decides what YesMerge includes. Open an issue before you write a large change, such
as a new command or a new setting, so that you learn whether the change fits before you build it.
A small fix, such as a typo or a failing test, needs no issue first.

## What lives where

This repository, `yesmerge/yesmerge`, holds what a stranger needs to run, to trust or to change
YesMerge, such as the code, the standards, the tests and the manual.

The maintainer keeps one private repository for three kinds of things:

- the held-back add-ons `insights` and `weekly-report`
- the dated records that name another project, a machine or a person
- the issues that describe only one machine, such as a failure of the maintainer's own setup

The values of one machine or one person live on that machine, in no repository. An example is the
address of the ntfy topic that gets a person's notices.

Three rules decide a new case:

1. **The mechanism is public, and the value is private.** A request that changes the tool for a
   preference becomes a public issue for a setting and its default. The value of the preference
   stays on the machine of the person who wants it.
2. **The maintainer takes the path of every user.** The maintainer reaches each of the
   maintainer's own preferences by a setting or a command that every user has.
3. **A standard holds only a rule that is right for every user.** A rule for one project goes into
   that project's own files, such as its `AGENTS.md`.

## Sign off each commit

YesMerge asks for no contributor agreement. Instead, end each commit message with a sign-off line:

```text
Signed-off-by: Your Name <you@example.com>
```

`git commit -s` adds the line. With the line, you certify the Developer Certificate of Origin 1.1,
<https://developercertificate.org>: you wrote the change, or you have the right to give it under
the project's license. Section 5 of the Apache License, Version 2.0, puts your change under that
license. A PR with a commit that lacks the line waits until each commit has one.

## How a PR reaches the repository

The maintainer builds YesMerge in a private working copy. An export copies each change of the
working copy into this repository. When the maintainer accepts your PR, the maintainer applies the
change in the working copy, and the export then brings the change here. GitHub shows your PR as
closed, not as merged.

## Build and test

The section *Work on the tool* of `docs/manual.md` gives the commands that set up a clone and run the
tests. Run `uv run pytest` and `uv run pre-commit run --all-files` before you open a PR.

## Conduct

CODE_OF_CONDUCT.md holds the rules of conduct for every space of the project.
