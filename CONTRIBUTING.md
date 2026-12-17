# Contributing to YesMerge

## Where to write

The section *Contact and license* of `README.md` says where to write a bug, a feature request, a
question, a security hole and every other matter.

## What the tool includes

The maintainer decides what YesMerge includes. Open an issue before you write a large change, such
as a new command or a new setting, so that you learn whether the change fits before you build it.
A small fix, such as a typo or a failing test, needs no issue first.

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
