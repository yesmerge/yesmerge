# Changelog

This file lists the changes of each release of YesMerge on PyPI, the newest release first. Each
release has one section, with the heading `## [<version>] - <date>`, such as
`## [0.2.0] - 2027-02-01`.

YesMerge stays at version 0.x while its commands, its settings and its files still change. A
release that raises the middle number, such as 0.2.0, can change a command, a setting of
`yesmerge.toml` or a file that YesMerge writes. Its section names each such change under
**Changed**, with the step that a user takes.

Before a release, move the lines of *Unreleased* into a new section of the release's version. The
release workflow skips a tag whose version has no section here. Otherwise it publishes the section
as the notes of the GitHub release.

## [Unreleased]

## [0.1187.1] - 2026-12-20

### Added

- The first public release. Install YesMerge with `uv tool install yesmerge`.
