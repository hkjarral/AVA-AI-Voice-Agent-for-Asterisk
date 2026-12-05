package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestAcquireUpdateLockRemovesFileOnRelease(t *testing.T) {
	root := t.TempDir()
	lockPath := filepath.Join(root, ".agent", "updates", "update.lock")
	release, err := acquireUpdateLock(root)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(lockPath); err != nil {
		t.Fatalf("lock not written while held: %v", err)
	}
	if other, err := acquireUpdateLock(root); err == nil {
		other()
		t.Fatal("second acquisition succeeded while the lock was held")
	}
	release()
	if _, err := os.Stat(lockPath); !os.IsNotExist(err) {
		t.Fatalf("update.lock left behind after release: %v", err)
	}
	again, err := acquireUpdateLock(root)
	if err != nil {
		t.Fatalf("reacquire after release: %v", err)
	}
	again()
	if _, err := os.Stat(lockPath); !os.IsNotExist(err) {
		t.Fatalf("update.lock left behind after second release: %v", err)
	}
}

func TestUpdateReleasesLockAfterCompletionAndFailure(t *testing.T) {
	root, _, target := initRecoveryUpdateRepo(t)
	lockPath := filepath.Join(root, ".agent", "updates", "update.lock")
	withDockerActionState(t, "ai_engine\n", map[string]bool{})
	normalRun := runDockerCommandForUpdate
	runDockerCommandForUpdate = func(name string, args ...string) (string, error) {
		if strings.Join(args, " ") == "compose build ai_engine" {
			return "", errors.New("synthetic build failure")
		}
		return normalRun(name, args...)
	}
	updateBackupID = "failed-attempt"
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "synthetic build failure") {
		t.Fatalf("expected build failure, got %v", err)
	}
	if _, err := os.Stat(lockPath); !os.IsNotExist(err) {
		t.Fatalf("update.lock left behind after a failed update: %v", err)
	}

	runDockerCommandForUpdate = normalRun
	updateBackupID = "retry"
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
	if head, _ := gitRevParse("HEAD"); head != target {
		t.Fatalf("fixture did not advance Git: %s", head)
	}
	if _, err := os.Stat(lockPath); !os.IsNotExist(err) {
		t.Fatalf("update.lock left behind after a completed update: %v", err)
	}
}
