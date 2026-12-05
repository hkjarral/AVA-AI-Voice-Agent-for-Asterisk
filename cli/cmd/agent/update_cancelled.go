package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
)

// Called only while holding the unchanged shared updater lock. A cancelled Web
// identity is terminal even when a previous runner or CLI command is restarted.
func refuseCancelledUpdateJob(repoRoot, jobID string) error {
	if jobID == "" {
		return nil
	}
	if !regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`).MatchString(jobID) {
		return fmt.Errorf("cannot verify update job identity")
	}
	data, err := os.ReadFile(filepath.Join(repoRoot, ".agent", "updates", "jobs", jobID+".json"))
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("cannot verify update job state: %w", err)
	}
	var state struct {
		Status string `json:"status"`
	}
	if err := json.Unmarshal(data, &state); err != nil || state.Status == "" {
		return fmt.Errorf("cannot verify update job state")
	}
	if state.Status == "cancelled" {
		return fmt.Errorf("this update job was cancelled. 1. Open System → Updates → Recent Runs and review it. 2. Select the earlier update that saved your backup to review rollback, or preview a new update")
	}
	return nil
}
