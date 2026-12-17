The path is `$path`.

## The counts

These lines give what YesMerge counted in the checkout and on GitHub, such as the issues that name the path and the pull requests that changed the path.

$counts

## The material

The folder `$material` holds what YesMerge fetched for you:
- `issues.md`: the issues that name the path.
- `commits.md`: the commits that changed the path in the time that *The counts* covers, each with its message and its changed files.
- `pull_requests/`: one file for each pull request that changed the path, with its review comments.
- `earlier_reports.md`: the earlier reports on the path and on those pull requests. Each report came from a challenger. The challenger is an agent run that judges whether the pull request or the file on which a signal fired should keep its design or change it.
- `evidence/`: a copy of each file that the setting `[direction] evidence` of `yesmerge.toml` names. Such a file shows the project in real use, such as a log.

The current folder is a checkout of the repository. Read the code, the specs and the plans there. When you can run `git`, read the older history of the path there too.
