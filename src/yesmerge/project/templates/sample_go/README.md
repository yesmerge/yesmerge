# tasklist

A small task list in Go, and the Go sample project of YesMerge. `yesmerge sample create --language go`
wrote this repository, and `yesmerge sample issues` files its four backlog issues:

- a small fix, which merges alone with its evidence
- a new version of the data file, whose migration waits for your yes
- a change that waits for the merge of the small fix
- a logo, a binary file that waits for your yes

```bash
go run . add "Buy milk" --tag home
go run . list
go run . done 1
```

The task list keeps its tasks in the file that `TASKLIST_FILE` names, or in
`~/.tasklist/tasks.json` without it.

## The building blocks

- `store.go`: the data file, version 1, a JSON array of tasks, and the reads and writes of the tasks
- `main.go`: the command `tasklist`
- `store_test.go`: the tests of both files
- `yesmerge.toml`: the setup step, the checks and the delivery of the development cycle
