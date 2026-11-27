package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCancelledUpdateJobCannotRestartWithSameIdentity(t *testing.T) {
	root := t.TempDir()
	jobs := filepath.Join(root, ".agent", "updates", "jobs")
	if err := os.MkdirAll(jobs, 0755); err != nil {
		t.Fatal(err)
	}
	id := strings.Repeat("a", 32)
	path := filepath.Join(jobs, id+".json")
	if err := os.WriteFile(path, []byte(`{"status":"cancelled"}`), 0600); err != nil {
		t.Fatal(err)
	}
	if err := refuseCancelledUpdateJob(root, id); err == nil || !strings.Contains(err.Error(), "cancelled") {
		t.Fatalf("cancelled job must not restart: %v", err)
	}
	if err := refuseCancelledUpdateJob(root, strings.Repeat("b", 32)); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(`{"status":"running"}`), 0600); err != nil {
		t.Fatal(err)
	}
	if err := refuseCancelledUpdateJob(root, id); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(`not-json`), 0600); err != nil {
		t.Fatal(err)
	}
	if err := refuseCancelledUpdateJob(root, id); err == nil {
		t.Fatal("unknown state must refuse")
	}
}
