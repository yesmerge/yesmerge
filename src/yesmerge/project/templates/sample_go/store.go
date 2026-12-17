package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
)

// Task is one entry of the task list.
type Task struct {
	ID    int    `json:"id"`
	Title string `json:"title"`
	Tag   string `json:"tag"`
	Done  bool   `json:"done"`
}

// DataPath is the path of the data file: TASKLIST_FILE, or ~/.tasklist/tasks.json without it.
func DataPath() (string, error) {
	if path := os.Getenv("TASKLIST_FILE"); path != "" {
		return path, nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".tasklist", "tasks.json"), nil
}

// Store keeps the tasks in the data file, version 1: a JSON array of tasks.
type Store struct {
	Path string
}

// Load reads every task of the data file. A missing file holds no task.
func (s Store) Load() ([]Task, error) {
	data, err := os.ReadFile(s.Path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var tasks []Task
	if err := json.Unmarshal(data, &tasks); err != nil {
		return nil, fmt.Errorf("read %s: %w", s.Path, err)
	}
	return tasks, nil
}

// Save writes every task to a new file beside the data file, then replaces the data file by a rename.
func (s Store) Save(tasks []Task) error {
	data, err := json.MarshalIndent(tasks, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(s.Path), 0o755); err != nil {
		return err
	}
	next := s.Path + ".new"
	if err := os.WriteFile(next, append(data, '\n'), 0o644); err != nil {
		return err
	}
	return os.Rename(next, s.Path)
}

// Add appends a new open task and returns it.
func (s Store) Add(title, tag string) (Task, error) {
	tasks, err := s.Load()
	if err != nil {
		return Task{}, err
	}
	id := 1
	for _, task := range tasks {
		if task.ID >= id {
			id = task.ID + 1
		}
	}
	task := Task{ID: id, Title: title, Tag: tag}
	return task, s.Save(append(tasks, task))
}

// MarkDone marks the task with the id as done.
func (s Store) MarkDone(id int) error {
	tasks, err := s.Load()
	if err != nil {
		return err
	}
	for i := range tasks {
		if tasks[i].ID == id {
			tasks[i].Done = true
			return s.Save(tasks)
		}
	}
	return fmt.Errorf("no task %d", id)
}
