//go:build linux || darwin

package main

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestCLIUpdateHistoryRestrictiveUmask(t *testing.T) {
	root := t.TempDir()
	private := filepath.Join(root, ".agent", "update-backups")
	if err := os.MkdirAll(private, 0700); err != nil {
		t.Fatal(err)
	}
	mask := syscall.Umask(0077)
	defer syscall.Umask(mask)
	if err := writeCLIUpdateHistory(root, "main", strings.Repeat("a", 40), strings.Repeat("b", 40), time.Now(), nil, false); err != nil {
		t.Fatal(err)
	}
	for path, mode := range map[string]os.FileMode{filepath.Dir(private): 0700, private: 0700, filepath.Join(root, ".ava-update-history"): 0755} {
		info, err := os.Stat(path)
		if err != nil || info.Mode().Perm() != mode {
			t.Fatalf("%s should have mode %o, got %v (%v)", path, mode, info, err)
		}
	}
}
