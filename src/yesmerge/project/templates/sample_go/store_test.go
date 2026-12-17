package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// useDataFile points TASKLIST_FILE at a data file in a temporary folder, and returns its store.
func useDataFile(t *testing.T) Store {
	path := filepath.Join(t.TempDir(), "tasks.json")
	t.Setenv("TASKLIST_FILE", path)
	return Store{Path: path}
}

func runAll(t *testing.T, commands ...[]string) string {
	var out bytes.Buffer
	for _, args := range commands {
		if err := run(args, &out); err != nil {
			t.Fatalf("%v: %v", args, err)
		}
	}
	return out.String()
}

func TestAddListDone(t *testing.T) {
	useDataFile(t)
	out := runAll(t, []string{"add", "Buy milk", "--tag", "home"}, []string{"add", "Pay rent"}, []string{"done", "1"}, []string{"list"})
	want := "added 1\nadded 2\n[x] 1 Buy milk home\n[ ] 2 Pay rent \n"
	if !strings.HasPrefix(out, want) {
		t.Errorf("got %q, want the prefix %q", out, want)
	}
}

func TestAddTakesTheTagBeforeOrAfterTheTitle(t *testing.T) {
	store := useDataFile(t)
	runAll(t, []string{"add", "Buy milk", "--tag", "home"}, []string{"add", "--tag", "money", "Pay rent"}, []string{"add", "Call mum", "--tag=family"})
	tasks, err := store.Load()
	if err != nil {
		t.Fatal(err)
	}
	for i, want := range []string{"home", "money", "family"} {
		if tasks[i].Tag != want {
			t.Errorf("task %d: got the tag %q, want %q", tasks[i].ID, tasks[i].Tag, want)
		}
	}
}

func TestRunRefusesAWrongCommand(t *testing.T) {
	useDataFile(t)
	for _, args := range [][]string{{}, {"add"}, {"add", "a", "b"}, {"add", "--color", "red", "a"}, {"done"}, {"done", "one"}, {"done", "7"}, {"remove", "1"}} {
		if err := run(args, &bytes.Buffer{}); err == nil {
			t.Errorf("%v: got no error", args)
		}
	}
}

func TestOpenCountLine(t *testing.T) {
	for open, want := range map[int]string{0: "0 tasks open", 2: "2 tasks open"} {
		if got := OpenCountLine(make([]Task, open)); got != want {
			t.Errorf("%d open: got %q, want %q", open, got, want)
		}
	}
}

func TestSaveWritesVersion1AndLeavesNoNewFile(t *testing.T) {
	store := Store{Path: filepath.Join(t.TempDir(), "folder", "tasks.json")}
	if err := store.Save([]Task{{ID: 1, Title: "Buy milk"}}); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(store.Path)
	if err != nil {
		t.Fatal(err)
	}
	want := "[\n  {\n    \"id\": 1,\n    \"title\": \"Buy milk\",\n    \"tag\": \"\",\n    \"done\": false\n  }\n]\n"
	if string(data) != want {
		t.Errorf("got %q, want %q", data, want)
	}
	if _, err := os.Stat(store.Path + ".new"); !os.IsNotExist(err) {
		t.Errorf("the new file stays beside the data file: %v", err)
	}
}

func TestLoadRefusesAFileThatIsNoTaskList(t *testing.T) {
	store := useDataFile(t)
	if err := os.WriteFile(store.Path, []byte("{}"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Load(); err == nil {
		t.Error("got no error")
	}
}

func TestDataPathWithoutTasklistFile(t *testing.T) {
	t.Setenv("TASKLIST_FILE", "")
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	path, err := DataPath()
	if err != nil {
		t.Fatal(err)
	}
	if want := filepath.Join(home, ".tasklist", "tasks.json"); path != want {
		t.Errorf("got %q, want %q", path, want)
	}
}
