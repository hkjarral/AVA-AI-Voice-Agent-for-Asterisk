package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

func TestCLIUpdateHistoryReceipts(t *testing.T) {
	for _, item := range []struct {
		name, ref, expectedRef, status string
		result                         error
		skip                           bool
	}{
		{"success", "v8.0.3", "v8.0.3", "success", nil, false},
		{"skipped", "main", "main", "checks_skipped", nil, true},
		{"failure", "8.0.3", "v8.0.3", "failed", errors.New("secret error details"), true},
		{"private ref", "feature/private-customer", "", "success", nil, false},
	} {
		t.Run(item.name, func(t *testing.T) {
			root := t.TempDir()
			started := time.Now().Add(-time.Minute)
			from, to := strings.Repeat("a", 40), strings.Repeat("b", 40)
			for i := 0; i < 2; i++ {
				if err := writeCLIUpdateHistory(root, item.ref, from, to, started, item.result, item.skip); err != nil {
					t.Fatal(err)
				}
			}
			dir := filepath.Join(root, ".ava-update-history")
			files, err := os.ReadDir(dir)
			if err != nil || len(files) != 2 {
				t.Fatalf("receipts: %v %v", files, err)
			}
			for _, f := range files {
				if !regexp.MustCompile(`^cli-[0-9a-f]{32}\.json$`).MatchString(f.Name()) {
					t.Fatalf("name %s", f.Name())
				}
				path := filepath.Join(dir, f.Name())
				raw, err := os.ReadFile(path)
				if err != nil {
					t.Fatal(err)
				}
				var got cliUpdateHistory
				if err := json.Unmarshal(raw, &got); err != nil {
					t.Fatal(err)
				}
				if got.JobID+".json" != f.Name() || got.Status != item.status || got.Ref != item.expectedRef ||
					got.Origin != "cli" || got.Type != "update" || got.FromSHA != from || got.ToSHA != to ||
					!got.PrivateBackup || !got.StartedAt.Equal(started) || got.FinishedAt.Before(started) {
					t.Fatalf("unexpected receipt: %+v", got)
				}
				if strings.Contains(string(raw), "secret") || strings.Contains(string(raw), "private-customer") || strings.Contains(string(raw), root) {
					t.Fatalf("private data in history: %s", raw)
				}
				info, _ := os.Stat(path)
				if info.Mode().Perm() != 0644 {
					t.Fatalf("mode %v", info.Mode())
				}
			}
		})
	}
}

func TestCLIUpdateHistoryRejectsUnsafeDirectories(t *testing.T) {
	for _, component := range []string{".ava-update-history"} {
		t.Run(component, func(t *testing.T) {
			root, outside := t.TempDir(), t.TempDir()
			path := filepath.Join(root, component)
			if err := os.MkdirAll(filepath.Dir(path), 0755); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(outside, path); err != nil {
				t.Skip(err)
			}
			if err := writeCLIUpdateHistory(root, "main", strings.Repeat("a", 40), strings.Repeat("b", 40), time.Now(), nil, false); err == nil {
				t.Fatal("accepted symlink")
			}
			files, _ := os.ReadDir(outside)
			if len(files) != 0 {
				t.Fatal("wrote through symlink")
			}
		})
	}
}

func TestCLIUpdateHistoryRejectsUnboundedIdentity(t *testing.T) {
	root := t.TempDir()
	if err := writeCLIUpdateHistory(root, "main", "secret-path", strings.Repeat("b", 40), time.Now(), nil, false); err == nil {
		t.Fatal("accepted invalid identity")
	}
	if _, err := os.Stat(filepath.Join(root, ".ava-update-history")); !os.IsNotExist(err) {
		t.Fatal("created history before validating")
	}
}
