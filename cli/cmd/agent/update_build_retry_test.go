package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func retryFixture(t *testing.T) (string, *buildRetryBinding) {
	root, _, target := initRecoveryUpdateRepo(t)
	runLocalGit(t, "reset", "--hard", target)
	jobs := filepath.Join(root, ".agent", "updates", "jobs")
	os.MkdirAll(jobs, 0700)
	ctx := recoveryContext(root, strings.Repeat("a", 40), target)
	ctx.servicesToRebuild["ai_engine"] = true
	if err := savePendingDockerActions(ctx); err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(pendingDockerPath(root))
	b := &buildRetryBinding{SourceJobID: strings.Repeat("1", 32), TargetSHA: target, CheckoutSHA: target, PendingSHA256: retryDigest(raw), ServicesRebuild: []string{"ai_engine"}, ServicesRestart: []string{}}
	evidence, _ := json.Marshal(b)
	var fields map[string]interface{}
	json.Unmarshal(evidence, &fields)
	delete(fields, "source_job_id")
	job := map[string]interface{}{"job_id": b.SourceJobID, "type": "update", "status": "failed", "started_at": "2026-01-01T00:00:00Z", "ref": "main", "build_failure": fields, "plan": map[string]string{"new_sha": target}}
	data, _ := json.Marshal(job)
	os.WriteFile(filepath.Join(jobs, b.SourceJobID+".json"), data, 0600)
	return root, b
}
func TestBuildRetryExactFence(t *testing.T) {
	root, b := retryFixture(t)
	if err := validateBuildRetry(root, b, b.TargetSHA, "main", ""); err != nil {
		t.Fatal(err)
	}
}
func TestBuildRetryChangedJournalRefusesBeforeBackup(t *testing.T) {
	root, b := retryFixture(t)
	os.WriteFile(pendingDockerPath(root), []byte("{}"), 0600)
	if err := validateBuildRetry(root, b, b.TargetSHA, "main", ""); err == nil {
		t.Fatal("changed journal accepted")
	}
}
func TestBuildRetryNewerJobRefuses(t *testing.T) {
	root, b := retryFixture(t)
	os.WriteFile(filepath.Join(root, ".agent/updates/jobs", strings.Repeat("2", 32)+".json"), []byte(`{"started_at":"2026-01-01T00:00:01Z"}`), 0600)
	if err := validateBuildRetry(root, b, b.TargetSHA, "main", ""); err == nil {
		t.Fatal("superseded failure accepted")
	}
}

func configureRetryRun(t *testing.T, b *buildRetryBinding) {
	raw, _ := json.Marshal(b)
	t.Setenv("AAVA_UPDATE_RETRY_BINDING", string(raw))
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
	t.Setenv("AAVA_UPDATE_JOB_ID", "")
	oldCheckout := updateCheckout
	t.Cleanup(func() { updateCheckout = oldCheckout })
	updateCheckout = false
	updateLocalChanges = "abort"
	updateBackupID = "retry-backup"
}
func TestBuildRetryActualRunBuildsOnceWithoutMovingCheckout(t *testing.T) {
	root, b := retryFixture(t)
	configureRetryRun(t, b)
	currentID := strings.Repeat("3", 32)
	t.Setenv("AAVA_UPDATE_JOB_ID", currentID)
	updateBackupID = currentID
	current, _ := json.Marshal(map[string]interface{}{"job_id": currentID, "status": "starting", "started_at": "2026-01-01T00:01:00Z", "retry": b})
	os.WriteFile(filepath.Join(root, ".agent/updates/jobs", currentID+".json"), current, 0600)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{"ai_engine": true})
	os.MkdirAll(filepath.Join(root, "scripts"), 0700)
	os.WriteFile(filepath.Join(root, "scripts", "optional-bot.sh"), []byte("#!/bin/sh\ntouch bot-was-started\n"), 0700)
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(root, "bot-was-started")); !os.IsNotExist(err) {
		t.Fatal("retry ran an unreviewed optional component")
	}
	if head, _ := gitRevParse("HEAD"); head != b.TargetSHA {
		t.Fatal("retry moved HEAD")
	}
	if anchor, err := gitRevParse("refs/heads/aava-pre-update-" + currentID); err != nil || anchor != b.CheckoutSHA {
		t.Fatal("missing exact locked retry anchor")
	}
	count := 0
	for _, cmd := range *commands {
		if cmd == "docker compose build ai_engine" {
			count++
		}
	}
	if count != 1 {
		t.Fatalf("expected one build: %#v", *commands)
	}
	if _, err := os.Stat(pendingDockerPath(root)); !os.IsNotExist(err) {
		t.Fatal("completed journal retained")
	}
	if err := runUpdate(); err == nil {
		t.Fatal("completed retry was redispatched")
	}
}
func TestBuildRetryMovedRefRefusesBeforeBackupsOrBuild(t *testing.T) {
	root, b := retryFixture(t)
	configureRetryRun(t, b)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	old := resolveBuildRetryTarget
	t.Cleanup(func() { resolveBuildRetryTarget = old })
	resolveBuildRetryTarget = func(string, string) (string, error) { return strings.Repeat("c", 40), nil }
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "ref moved") {
		t.Fatalf("wanted moved-ref refusal: %v", err)
	}
	if _, err := os.Stat(filepath.Join(root, ".agent/update-backups")); !os.IsNotExist(err) {
		t.Fatal("created backup before moved-ref refusal")
	}
	if len(*commands) != 0 {
		t.Fatal("ran Docker after moved-ref refusal")
	}
}
func TestBuildRetryRechecksJournalUnderActualRuntimeLock(t *testing.T) {
	root, b := retryFixture(t)
	configureRetryRun(t, b)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	old := resolveBuildRetryTarget
	t.Cleanup(func() { resolveBuildRetryTarget = old })
	calls := 0
	resolveBuildRetryTarget = func(string, string) (string, error) {
		calls++
		if calls == 1 {
			os.WriteFile(pendingDockerPath(root), []byte("{}"), 0600)
		}
		return b.TargetSHA, nil
	}
	if err := runUpdate(); err == nil {
		t.Fatal("changed journal passed locked fence")
	}
	if _, err := os.Stat(filepath.Join(root, ".agent/update-backups")); !os.IsNotExist(err) {
		t.Fatal("backup created before locked refusal")
	}
	if len(*commands) != 0 {
		t.Fatal("ran Docker after locked refusal")
	}
}

func TestBuildRetryWrongCheckoutBeforeAnyBackup(t *testing.T) {
	root, b := retryFixture(t)
	configureRetryRun(t, b)
	withDockerActionState(t, "ai_engine\n", map[string]bool{})
	runLocalGit(t, "checkout", "-b", "another-branch")
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "branch changed") {
		t.Fatalf("wanted wrong checkout refusal: %v", err)
	}
	if _, err := os.Stat(filepath.Join(root, ".agent/update-backups")); !os.IsNotExist(err) {
		t.Fatal("backup created before checkout refusal")
	}
}
func TestBuildRetryOwnReservationCannotBeAbsentOrRebound(t *testing.T) {
	root, b := retryFixture(t)
	id := strings.Repeat("3", 32)
	if err := validateBuildRetry(root, b, b.TargetSHA, "main", id); err == nil {
		t.Fatal("missing reservation accepted")
	}
	raw, _ := json.Marshal(map[string]interface{}{"job_id": id, "status": "starting", "started_at": "2026-01-01T00:01:00Z", "retry": map[string]string{"target_sha": strings.Repeat("c", 40)}})
	os.WriteFile(filepath.Join(root, ".agent/updates/jobs", id+".json"), raw, 0600)
	if err := validateBuildRetry(root, b, b.TargetSHA, "main", id); err == nil {
		t.Fatal("rebound reservation accepted")
	}
}
