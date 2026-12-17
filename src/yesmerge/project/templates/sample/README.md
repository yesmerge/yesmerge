# tasklist

A small task list on SQLite, and the sample project of YesMerge. `yesmerge sample create` wrote
this repository, and `yesmerge sample issues` files its two backlog issues:

- a small fix, which merges alone with its evidence
- a schema migration, which waits for your yes

```bash
uv run tasklist add "Buy milk" --tag home
uv run tasklist list
uv run tasklist done 1
```

## The building blocks

- `src/tasklist/store.py`: the SQLite file `tasks.db`, its migrations, and the reads and writes of
  the tasks
- `src/tasklist/cli.py`: the command `tasklist`
- `tests/test_tasklist.py`: the tests of both files
- `yesmerge.toml`: the setup step, the checks and the delivery of the development cycle
