<delivery>

- Write one object per finding, and `[]` when you found nothing.
- `path` is the file of the finding.
- `line` is the line's number in the PR's version of the file.
- `body` is the finding's tag, **must-fix** or **nit**, and its three parts, **Principle**, **Problem** and **Fix**.
- `tag` is the tag of `body` without its asterisks: `must-fix` or `nit`.
- `principle` is the name of the Principle of `body` without asterisks, such as `Once`.
- Set both `path` and `line` to `null` for a finding that has no line in the PR's files, such as a finding on a deleted file. YesMerge then posts the finding as a comment on the PR, on no file.

```json
[{"path": "src/app/orders.py", "line": 42, "tag": "must-fix", "principle": "Fail loud", "body": "**must-fix** **Principle**: ... **Problem**: ... **Fix**: ..."}]
```
