The folder `$material` holds what YesMerge fetched for you:
- `requirement.md`: what the pull request must do. On a branch such as `backlog/12`, the file holds backlog issue 12, then its parent issue, the parent's parent and so on up to the top issue. On any other branch, the file holds the title and the body of the pull request.
- `diff.patch`: the diff of the pull request.
- `review.md`: the review comments on the diff and the comments of the conversation, oldest first.
