package main

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"time"
)

// CLI history is an informational receipt. It never admits a job or rollback.
type cliUpdateHistory struct {
	JobID         string    `json:"job_id"`
	Origin        string    `json:"origin"`
	Type          string    `json:"type"`
	Status        string    `json:"status"`
	StartedAt     time.Time `json:"started_at"`
	FinishedAt    time.Time `json:"finished_at"`
	Ref           string    `json:"ref,omitempty"`
	FromSHA       string    `json:"from_sha"`
	ToSHA         string    `json:"to_sha"`
	PrivateBackup bool      `json:"private_backup"`
}

var historySHA = regexp.MustCompile(`^[0-9a-f]{40}$|^[0-9a-f]{64}$`)

func writeCLIUpdateHistory(root, ref, from, to string, started time.Time, result error, skipped bool) error {
	if !historySHA.MatchString(from) || !historySHA.MatchString(to) {
		return errors.New("invalid update history identity")
	}
	token := make([]byte, 16)
	if _, err := rand.Read(token); err != nil {
		return err
	}
	record := cliUpdateHistory{
		JobID: "cli-" + hex.EncodeToString(token), Origin: "cli", Type: "update",
		Status: "success", StartedAt: started.UTC(), FinishedAt: time.Now().UTC(),
		FromSHA: from, ToSHA: to, PrivateBackup: true,
	}
	if result != nil {
		record.Status = "failed"
	} else if skipped {
		record.Status = "checks_skipped"
	}
	if ref == "main" {
		record.Ref = ref
	} else if tag, ok := normalizeSemverTagRef(ref); ok {
		record.Ref = tag
	}
	data, err := json.Marshal(record)
	if err != nil {
		return err
	}
	// Keep this non-secret projection outside the private .agent tree.
	// A first update under umask 077 must not lock Admin out of its history.
	dir := filepath.Join(root, ".ava-update-history")
	createErr := os.Mkdir(dir, 0755)
	if createErr != nil && !os.IsExist(createErr) {
		return createErr
	}
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() {
		return errors.New("update history directory is not a real directory")
	}
	if createErr == nil {
		// Only change a directory created here. Never relax operator permissions.
		directory, err := os.Open(dir)
		if err != nil {
			return err
		}
		defer directory.Close()
		opened, err := directory.Stat()
		if err != nil || !os.SameFile(info, opened) {
			return errors.New("update history directory changed")
		}
		if err := directory.Chmod(0755); err != nil {
			return err
		}
	}
	temporary, err := os.CreateTemp(dir, ".cli-history-")
	if err != nil {
		return err
	}
	defer os.Remove(temporary.Name())
	defer temporary.Close()
	if _, err = temporary.Write(append(data, '\n')); err != nil {
		return err
	}
	if err = temporary.Chmod(0644); err != nil {
		return err
	}
	if err = temporary.Sync(); err != nil {
		return err
	}
	if err = temporary.Close(); err != nil {
		return err
	}
	// Link publishes the complete file atomically and never overwrites a record.
	return os.Link(temporary.Name(), filepath.Join(dir, record.JobID+".json"))
}
