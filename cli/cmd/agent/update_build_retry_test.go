package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func retryFixture(t *testing.T) (string, *buildRetryBinding) {
	oldProbe := checkRetryRuntime
	t.Cleanup(func() { checkRetryRuntime = oldProbe })
	checkRetryRuntime = func(string, map[string]*retryRuntimeService) error { return nil }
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
	fields["old_services_healthy"] = true
	fields["settings_match"] = true
	fields["target_on_disk"] = true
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
	os.WriteFile(filepath.Join(root, "scripts", "optional-refresh.sh"), []byte("#!/bin/sh\ntouch bot-was-started\n"), 0700)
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

func TestBuildRetryThreeFailedRetriesStop(t *testing.T) {
	root, b := retryFixture(t)
	jobs := filepath.Join(root, ".agent/updates/jobs")
	raw, _ := os.ReadFile(filepath.Join(jobs, b.SourceJobID+".json"))
	var job map[string]interface{}
	json.Unmarshal(raw, &job)
	for n := 1; n <= 3; n++ {
		parent := *b
		b.SourceJobID = strings.Repeat(string(rune('2'+n)), 32)
		job["job_id"] = b.SourceJobID
		job["retry"] = parent
		job["started_at"] = "2026-01-01T00:0" + string(rune('0'+n)) + ":00Z"
		data, _ := json.Marshal(job)
		os.WriteFile(filepath.Join(jobs, b.SourceJobID+".json"), data, 0600)
		if n < 3 {
			if err := validateBuildRetry(root, b, b.TargetSHA, "main", ""); err != nil {
				t.Fatalf("valid retry %d refused: %v", n+1, err)
			}
		}
	}
	if err := validateBuildRetry(root, b, b.TargetSHA, "main", ""); err == nil || !strings.Contains(err.Error(), "Three failed") {
		t.Fatalf("cap not enforced: %v", err)
	}
}

func TestBuildRetryLiveRuntimeReadOnlyFence(t *testing.T) {
	withInjectedComposePolicy(t)
	root := t.TempDir()
	bin := filepath.Join(root, "bin")
	os.Mkdir(bin, 0700)
	id := strings.Repeat("1", 64)
	image := "sha256:" + strings.Repeat("2", 64)
	script := "#!/bin/sh\ncase \"$*\" in\n'compose ps --status running --services') echo ai_engine;;\n'compose ps -q ai_engine') echo " + id + ";;\ninspect*) echo '" + image + " true healthy';;\n*) exit 91;;\nesac\n"
	os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700)
	t.Setenv("PATH", bin)
	expected := map[string]*retryRuntimeService{"ai_engine": {Container: id, Image: image, Health: "healthy"}}
	if err := verifyRetryRuntime(root, expected); err != nil {
		t.Fatal(err)
	}
	expected["ai_engine"].Container = strings.Repeat("3", 64)
	if err := verifyRetryRuntime(root, expected); err == nil {
		t.Fatal("changed runtime accepted")
	}
	expected["ai_engine"].Container = id
	expected["ai_engine"].Health = "unknown"
	if err := verifyRetryRuntime(root, expected); err == nil {
		t.Fatal("unknown accepted")
	}
}

func TestBuildRetryHealthWithoutDockerHealthcheckUsesFixedLoopbackProbe(t *testing.T) {
	withInjectedComposePolicy(t)
	root := t.TempDir()
	bin := filepath.Join(root, "bin")
	os.Mkdir(bin, 0700)
	id := strings.Repeat("1", 64)
	image := "sha256:" + strings.Repeat("2", 64)
	script := "#!/bin/sh\ncase \"$1\" in\ncompose) case \"$*\" in *--services) echo ai_engine;; *) echo " + id + ";; esac;;\ninspect) echo '" + image + " true unknown';;\nexec) [ \"$6\" = HEALTH_BIND_PORT ] && [ \"$7\" = 15000 ] || exit 90; echo healthy;;\n*) exit 91;;\nesac\n"
	os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700)
	t.Setenv("PATH", bin)
	expected := map[string]*retryRuntimeService{"ai_engine": {Container: id, Image: image, Health: "healthy"}}
	if err := verifyRetryRuntime(root, expected); err != nil {
		t.Fatal(err)
	}
	script = strings.Replace(script, "echo healthy;;", "echo unhealthy;;", 1)
	os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700)
	if err := verifyRetryRuntime(root, expected); err == nil {
		t.Fatal("unhealthy accepted")
	}
}
