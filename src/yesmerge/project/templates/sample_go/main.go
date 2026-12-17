// Command tasklist keeps a small task list in a JSON file.
package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
)

const usage = "usage: tasklist add <title> [--tag <tag>] | list | done <id>"

func main() {
	if err := run(os.Args[1:], os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "tasklist:", err)
		os.Exit(1)
	}
}

func run(args []string, out io.Writer) error {
	if len(args) == 0 {
		return errors.New(usage)
	}
	path, err := DataPath()
	if err != nil {
		return err
	}
	store := Store{Path: path}
	switch args[0] {
	case "add":
		return add(store, args[1:], out)
	case "list":
		return list(store, out)
	case "done":
		if len(args) != 2 {
			return errors.New(usage)
		}
		id, err := strconv.Atoi(args[1])
		if err != nil {
			return err
		}
		return store.MarkDone(id)
	default:
		return fmt.Errorf("unknown command %q; %s", args[0], usage)
	}
}

// add takes --tag before or after the title, because the flag package stops at the first word that is no flag.
func add(store Store, args []string, out io.Writer) error {
	var title, tag string
	for i := 0; i < len(args); i++ {
		switch {
		case args[i] == "--tag" && i+1 < len(args):
			i++
			tag = args[i]
		case strings.HasPrefix(args[i], "--tag="):
			tag = strings.TrimPrefix(args[i], "--tag=")
		case title == "" && !strings.HasPrefix(args[i], "-"):
			title = args[i]
		default:
			return errors.New(usage)
		}
	}
	if title == "" {
		return errors.New(usage)
	}
	task, err := store.Add(title, tag)
	if err != nil {
		return err
	}
	fmt.Fprintf(out, "added %d\n", task.ID)
	return nil
}

func list(store Store, out io.Writer) error {
	tasks, err := store.Load()
	if err != nil {
		return err
	}
	for _, task := range tasks {
		mark := " "
		if task.Done {
			mark = "x"
		}
		fmt.Fprintf(out, "[%s] %d %s %s\n", mark, task.ID, task.Title, task.Tag)
	}
	fmt.Fprintln(out, OpenCountLine(tasks))
	return nil
}

// OpenCountLine is the last line of `tasklist list`.
func OpenCountLine(tasks []Task) string {
	open := 0
	for _, task := range tasks {
		if !task.Done {
			open++
		}
	}
	return fmt.Sprintf("%d tasks open", open)
}
