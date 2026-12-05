package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func recoveryContext(root, base, target string) *updateContext {
	return &updateContext{repoRoot: root, oldSHA: base, newSHA: target,
		servicesToRebuild: map[string]bool{}, servicesToRestart: map[string]bool{},
		skippedServices: map[string]string{}}
}

// Real local Git fast-forward + simulated Docker failure. This exercises the
// run/plan entry points, rather than calling the planner in isolation.
func initRecoveryUpdateRepo(t *testing.T) (string, string, string) {
	t.Helper()
	withInjectedComposePolicy(t)
	oldPreflight := checkUpdateResources
	checkUpdateResources = func(string, []string, string, string, bool, *resourcePreflightReport) error { return nil }
	t.Cleanup(func() { checkUpdateResources = oldPreflight })
	if runtime.GOOS == "windows" {
		t.Skip("fixture uses a POSIX Docker CLI shim")
	}
	initDiscardLocalChangesRepo(t)
	root, _ := os.Getwd()
	runLocalGit(t, "branch", "-M", "main")
	if err := os.MkdirAll(filepath.Join(root, "admin_ui", "backend"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), []byte("app = FastAPI(version=\"7.7.6\")\n"), 0600); err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "add", "admin_ui/backend/main.py")
	runLocalGit(t, "commit", "-m", "synthetic installed version")
	base, _ := gitRevParse("HEAD")
	if err := os.WriteFile("Dockerfile", []byte("FROM scratch\n"), 0600); err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "add", "Dockerfile")
	runLocalGit(t, "commit", "-m", "requires engine rebuild")
	target, _ := gitRevParse("HEAD")
	// Fetch from another local repo, with no network or real Docker mutations.
	origin := t.TempDir()
	runLocalGit(t, "clone", "--bare", root, origin)
	runLocalGit(t, "remote", "add", "origin", origin)
	runLocalGit(t, "reset", "--hard", base)
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte("#!/bin/sh\necho 'Docker Compose version v5.5.1'\n"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "true")
	oldRef, oldRemote, oldRebuild, oldPolicy, oldBackup := updateRef, updateRemote, updateRebuild, updateLocalChanges, updateBackupID
	oldSelf, oldCheck, oldPlan, oldJSON := updateSelfUpdate, updateSkipCheck, updatePlan, updatePlanJSON
	t.Cleanup(func() {
		updateRef, updateRemote, updateRebuild, updateLocalChanges, updateBackupID = oldRef, oldRemote, oldRebuild, oldPolicy, oldBackup
		updateSelfUpdate, updateSkipCheck, updatePlan, updatePlanJSON = oldSelf, oldCheck, oldPlan, oldJSON
	})
	updateRef, updateRemote, updateRebuild, updateLocalChanges = "main", "origin", "auto", "abort"
	updateSelfUpdate, updateSkipCheck, updatePlan, updatePlanJSON = false, true, false, false
	return root, base, target
}

func TestUpdateRetriesFailedDockerActionsAtSameCommit(t *testing.T) {
	root, _, target := initRecoveryUpdateRepo(t)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	normalRun := runDockerCommandForUpdate
	runDockerCommandForUpdate = func(name string, args ...string) (string, error) {
		out, err := normalRun(name, args...)
		if strings.Join(args, " ") == "compose build ai_engine" {
			// A fresh recovery record must already exist when Docker starts.
			pending, readErr := readPendingDockerActions(root)
			if readErr != nil || pending == nil || pending.TargetSHA != target {
				t.Fatalf("missing pre-checkout recovery record: %#v, %v", pending, readErr)
			}
			return "", errors.New("synthetic build failure")
		}
		return out, err
	}
	updateBackupID = "first-attempt"
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "synthetic build failure") {
		t.Fatalf("expected build failure, got %v", err)
	}
	if head, _ := gitRevParse("HEAD"); head != target {
		t.Fatalf("fixture did not advance Git: %s", head)
	}
	before, err := os.ReadFile(pendingDockerPath(root))
	if err != nil {
		t.Fatal(err)
	}
	// The GUI's JSON preview must show pending work without consuming it.
	updatePlan, updatePlanJSON = true, true
	stdout := os.Stdout
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	os.Stdout = writer
	planErr := runUpdatePlan(recoveryContext(root, target, target))
	os.Stdout = stdout
	writer.Close()
	output, _ := io.ReadAll(reader)
	reader.Close()
	var report updatePlanReport
	if planErr != nil || json.Unmarshal(output, &report) != nil {
		t.Fatalf("invalid recovery preview: %v, %s", planErr, output)
	}
	if report.CodeChanged || !containsString(report.ServicesRebuild, "ai_engine") || len(report.Warnings) == 0 {
		t.Fatalf("preview lost pending actions: %#v", report)
	}
	after, _ := os.ReadFile(pendingDockerPath(root))
	if string(before) != string(after) {
		t.Fatal("preview modified recovery state")
	}
	updatePlan, updatePlanJSON = false, false
	runDockerCommandForUpdate = func(name string, args ...string) (string, error) {
		out, err := normalRun(name, args...)
		if strings.Join(args, " ") == "compose ps --services --status running" {
			// A recreate failure may leave the engine stopped before the retry.
			return "", nil
		}
		return out, err
	}
	*commands = nil
	updateBackupID = "retry"
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
	if !commandSeen(*commands, "docker compose up -d --no-build --pull never ai_engine") {
		t.Fatalf("retry skipped rebuild: %v", *commands)
	}
	if _, err := os.Stat(pendingDockerPath(root)); !os.IsNotExist(err) {
		t.Fatalf("successful Docker apply must clear pending state: %v", err)
	}
	*commands = nil
	updateBackupID = "no-op"
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
	if len(*commands) != 0 {
		t.Fatalf("completed update must return to a no-op: %v", *commands)
	}
}

func TestUpdateRebuildAllAtSameCommit(t *testing.T) {
	_, _, target := initRecoveryUpdateRepo(t)
	runLocalGit(t, "reset", "--hard", target)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	updateRebuild, updateBackupID = "all", "same-head-rebuild"
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
	if !commandSeen(*commands, "docker compose up -d --no-build --pull never ai_engine") {
		t.Fatalf("explicit rebuild-all ignored: %v", *commands)
	}
}

func TestManualRecoveryRetainsOldPendingIntentForNewTarget(t *testing.T) {
	root, base, manualTarget := initRecoveryUpdateRepo(t)
	runLocalGit(t, "checkout", "--detach", manualTarget)
	if err := os.MkdirAll("admin_ui", 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile("admin_ui/change", []byte("new target\n"), 0600); err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "add", "admin_ui/change")
	runLocalGit(t, "commit", "-m", "later UI change")
	newTarget, _ := gitRevParse("HEAD")
	runLocalGit(t, "checkout", "--detach", manualTarget)
	// A manual recovery can complete the old target without consuming the CLI
	// journal. A later preview must not silently erase that recovery evidence.
	pending := recoveryContext(root, base, manualTarget)
	pending.composeChanged, pending.pairingTransition = true, true
	pending.runningBeforeUpdate = map[string]bool{}
	for _, service := range []string{"ai_engine", "admin_ui", "local_ai_server"} {
		pending.servicesToRebuild[service] = true
		pending.runningBeforeUpdate[service] = true
	}
	if err := os.MkdirAll(filepath.Dir(pendingDockerPath(root)), 0700); err != nil {
		t.Fatal(err)
	}
	if err := savePendingDockerActions(pending); err != nil {
		t.Fatal(err)
	}
	before, _ := os.ReadFile(pendingDockerPath(root))
	preview := recoveryContext(root, manualTarget, newTarget)
	preview.changedFiles = []string{"admin_ui/change"}
	if err := planDockerActions(preview); err != nil {
		t.Fatal(err)
	}
	if !preview.pendingDocker || !preview.composeChanged || !preview.pairingTransition {
		t.Fatalf("lost historical pending intent: %#v", preview)
	}
	for _, service := range []string{"ai_engine", "admin_ui", "local_ai_server"} {
		if !preview.servicesToRebuild[service] || !preview.runningBeforeUpdate[service] {
			t.Fatalf("lost pending service %s", service)
		}
	}
	after, _ := os.ReadFile(pendingDockerPath(root))
	if string(before) != string(after) {
		t.Fatal("preview consumed the old manual-recovery journal")
	}
}

func TestPendingSameCommitStillGuardsActiveCalls(t *testing.T) {
	root, _, target := initRecoveryUpdateRepo(t)
	runLocalGit(t, "reset", "--hard", target)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	queryActiveCallsForUpdate = queryActiveCalls
	if err := os.MkdirAll(filepath.Dir(pendingDockerPath(root)), 0700); err != nil {
		t.Fatal(err)
	}
	ctx := recoveryContext(root, target, target)
	ctx.servicesToRebuild["ai_engine"] = true
	if err := savePendingDockerActions(ctx); err != nil {
		t.Fatal(err)
	}
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte("#!/bin/sh\nif [ \"$1\" = exec ]; then echo '{\"active_calls\":2}'; else echo compose; fi\n"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
	updateBackupID = "active-calls"
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "2 active call(s)") {
		t.Fatalf("recovery bypassed active-call guard: %v", err)
	}
	if commandContainingSeen(*commands, "compose up") {
		t.Fatalf("active-call guard allowed recreation: %v", *commands)
	}
	if pending, err := readPendingDockerActions(root); err != nil || pending == nil {
		t.Fatal("active-call refusal must retain recovery state")
	}
}

func TestRunningSnapshotFailureStopsBeforeCheckout(t *testing.T) {
	root, base, _ := initRecoveryUpdateRepo(t)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	originalRun := runDockerCommandForUpdate
	runDockerCommandForUpdate = func(name string, args ...string) (string, error) {
		out, err := originalRun(name, args...)
		if strings.HasPrefix(strings.Join(args, " "), "compose ps") {
			return "", errors.New("daemon unavailable")
		}
		return out, err
	}
	updateBackupID = "snapshot-failure"
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "cannot snapshot running services") {
		t.Fatalf("snapshot failure was ignored: %v", err)
	}
	if head, _ := gitRevParse("HEAD"); head != base {
		t.Fatal("checkout advanced without a running-state snapshot")
	}
	if _, err := os.Stat(pendingDockerPath(root)); !os.IsNotExist(err) {
		t.Fatal("snapshot failure must not write a partial recovery record")
	}
	if commandContainingSeen(*commands, "compose up") {
		t.Fatalf("snapshot failure must not recreate containers: %v", *commands)
	}
}

func TestRecoveryRestoresPreviouslyRunningDeletedLocalAI(t *testing.T) {
	root := t.TempDir()
	base, target := strings.Repeat("a", 40), strings.Repeat("b", 40)
	if err := os.MkdirAll(filepath.Dir(pendingDockerPath(root)), 0700); err != nil {
		t.Fatal(err)
	}
	ctx := recoveryContext(root, base, target)
	ctx.servicesToRebuild["local_ai_server"] = true
	ctx.runningBeforeUpdate = map[string]bool{"local_ai_server": true}
	if err := savePendingDockerActions(ctx); err != nil {
		t.Fatal(err)
	}
	commands := withDockerActionState(t, "", map[string]bool{"ai_engine": true})
	withLocalAIUpdateState(t, localAIUpdateState{existingKnown: true, selectionKnown: true})
	withUpdateRebuildMode(t, rebuildAuto)
	ctx = recoveryContext(root, target, target)
	if err := planDockerActions(ctx); err != nil {
		t.Fatal(err)
	}
	if err := applyDockerActions(ctx); err != nil {
		t.Fatal(err)
	}
	if !commandSeen(*commands, "docker compose up -d --no-build --pull never local_ai_server") {
		t.Fatalf("recovery dropped previously running Local AI: %v", *commands)
	}
}

func TestPendingDockerStateRejectsUnsafeRecovery(t *testing.T) {
	base, target := strings.Repeat("a", 40), strings.Repeat("b", 40)
	for _, scenario := range []string{"different-head", "excluded-ui", "rebuild-none", "invalid-json", "symlink", "oversized"} {
		t.Run(scenario, func(t *testing.T) {
			root := t.TempDir()
			if err := os.MkdirAll(filepath.Dir(pendingDockerPath(root)), 0700); err != nil {
				t.Fatal(err)
			}
			ctx := recoveryContext(root, base, target)
			ctx.servicesToRebuild["admin_ui"] = true
			if err := savePendingDockerActions(ctx); err != nil {
				t.Fatal(err)
			}
			commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
			withUpdateRebuildMode(t, rebuildAuto)
			updateIncludeUI = true
			ctx = recoveryContext(root, target, target)
			switch scenario {
			case "different-head":
				ctx.oldSHA = strings.Repeat("c", 40)
			case "excluded-ui":
				updateIncludeUI = false
			case "rebuild-none":
				updateRebuild = "none"
			case "invalid-json":
				os.WriteFile(pendingDockerPath(root), []byte("{"), 0600)
			case "oversized":
				os.WriteFile(pendingDockerPath(root), []byte(strings.Repeat(" ", 16385)), 0600)
			case "symlink":
				os.Remove(pendingDockerPath(root))
				if err := os.Symlink(filepath.Join(root, "outside"), pendingDockerPath(root)); err != nil {
					t.Skip(err)
				}
			}
			if err := planDockerActions(ctx); err == nil {
				t.Fatal("unsafe/incomplete recovery was accepted")
			}
			if len(*commands) != 0 {
				t.Fatalf("invalid recovery must fail before Docker: %v", *commands)
			}
			if _, err := os.Lstat(pendingDockerPath(root)); err != nil {
				t.Fatal("invalid recovery must preserve the record")
			}
		})
	}
}

func TestSharedBuildFailureRetainsStateAndDoesNotRecreate(t *testing.T) {
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	ctx := recoveryContext(t.TempDir(), "", "")
	ctx.servicesToRebuild["ai_engine"] = true
	runComposeBuildForUpdate = func(_ *composeTopology, services []string) (string, error) {
		if len(services) != 1 || services[0] != "ai_engine" {
			t.Fatalf("scope widened: %v", services)
		}
		return "", errors.New("synthetic shared runner failure")
	}
	if err := applyDockerActions(ctx); err == nil {
		t.Fatal("expected build failure")
	}
	if commandContainingSeen(*commands, "compose up") {
		t.Fatal("failed build must not recreate")
	}
}

func TestComposeReconciliationWaitsForEveryImage(t *testing.T) {
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	ctx := recoveryContext(t.TempDir(), "", "")
	ctx.composeChanged = true
	ctx.servicesToRebuild["ai_engine"] = true
	originalRun := runDockerCommandForUpdate
	runDockerCommandForUpdate = func(name string, args ...string) (string, error) {
		out, err := originalRun(name, args...)
		if strings.Join(args, " ") == "compose build ai_engine" {
			return "", errors.New("new dependency failed")
		}
		return out, err
	}
	if err := applyDockerActions(ctx); err == nil {
		t.Fatal("build failure must fail the update")
	}
	if commandContainingSeen(*commands, "compose up") || commandContainingSeen(*commands, "compose restart") {
		t.Fatalf("failed build changed existing containers: %v", *commands)
	}
}

func TestUpdateRefusesUnknownHealthBeforeCheckout(t *testing.T) {
	_, base, _ := initRecoveryUpdateRepo(t)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
	queryActiveCallsForUpdate = func() (int, bool, error) { return 0, false, errors.New("health timeout") }
	updateBackupID = "unreachable-health"
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "cannot confirm active-call state") {
		t.Fatalf("unknown health allowed checkout: %v", err)
	}
	if head, _ := gitRevParse("HEAD"); head != base {
		t.Fatal("checkout advanced with unknown active-call state")
	}
	if commandContainingSeen(*commands, "compose build") || commandContainingSeen(*commands, "compose up") {
		t.Fatalf("unknown health allowed Docker changes: %v", *commands)
	}
}

func TestCallsStartingDuringBuildDeferRecreationUntilRetry(t *testing.T) {
	root, _, target := initRecoveryUpdateRepo(t)
	commands := withDockerActionState(t, "ai_engine\n", map[string]bool{})
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
	probes := 0
	queryActiveCallsForUpdate = func() (int, bool, error) {
		probes++
		if probes > 1 {
			return 2, true, nil
		}
		return 0, true, nil
	}
	updateBackupID = "calls-during-build"
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "2 active call(s)") {
		t.Fatalf("late active calls did not defer recreation: %v", err)
	}
	if head, _ := gitRevParse("HEAD"); head != target {
		t.Fatal("fixture did not reach the post-checkout stage")
	}
	if commandContainingSeen(*commands, "compose up") || commandContainingSeen(*commands, "compose restart") {
		t.Fatalf("late active calls were interrupted: %v", *commands)
	}
	if pending, err := readPendingDockerActions(root); err != nil || pending == nil {
		t.Fatal("deferred recreation must retain pending work")
	}
	queryActiveCallsForUpdate = func() (int, bool, error) { return 0, true, nil }
	updateBackupID = "calls-drained"
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
}

func TestPendingRecoveryAcceptsInterruptedBranchCheckout(t *testing.T) {
	root := t.TempDir()
	base, intermediate, target := strings.Repeat("a", 40), strings.Repeat("b", 40), strings.Repeat("c", 40)
	if err := os.MkdirAll(filepath.Dir(pendingDockerPath(root)), 0700); err != nil {
		t.Fatal(err)
	}
	ctx := recoveryContext(root, base, target)
	ctx.checkoutSHA = intermediate
	ctx.servicesToRebuild["ai_engine"] = true
	if err := savePendingDockerActions(ctx); err != nil {
		t.Fatal(err)
	}
	withDockerActionState(t, "ai_engine\n", map[string]bool{})
	withUpdateRebuildMode(t, rebuildAuto)
	ctx = recoveryContext(root, intermediate, target)
	if err := planDockerActions(ctx); err != nil {
		t.Fatalf("interruption between branch checkout and fast-forward must be recoverable: %v", err)
	}
	if !ctx.servicesToRebuild["ai_engine"] {
		t.Fatal("intermediate checkout recovery lost pending rebuilds")
	}
}

func TestComposeOnlyBuildChangesRebuildEligibleServices(t *testing.T) {
	previousRead := readComposeForPairingUpdate
	t.Cleanup(func() { readComposeForPairingUpdate = previousRead })
	readComposeForPairingUpdate = func(_ string, _ string) (string, error) { return "services: {ai_engine: {}}", nil }

	withUpdateRebuildMode(t, rebuildAuto)
	withDockerActionState(t, "ai_engine\n", map[string]bool{})
	withLocalAIUpdateState(t, localAIUpdateState{selectionKnown: true, existingKnown: true})
	ctx := recoveryContext(t.TempDir(), "", "")
	ctx.changedFiles = []string{"docker-compose.yml"}
	if err := planDockerActions(ctx); err != nil {
		t.Fatal(err)
	}
	if !ctx.servicesToRebuild["ai_engine"] || ctx.servicesToRebuild["admin_ui"] || ctx.servicesToRebuild["local_ai_server"] {
		t.Fatalf("Compose build changes must honor UI/optional-service filters: %#v", ctx.servicesToRebuild)
	}
}

func TestHealthProbeRejectsMissingOrInvalidCounts(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("fixture uses a POSIX Docker CLI shim")
	}
	chdirTemp(t)
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte("#!/bin/sh\nprintf '%s' \"$AAVA_TEST_HEALTH_JSON\"\n"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	for _, payload := range []string{`{}`, `{"active_calls":null}`, `{"active_calls":-1}`, `{"active_calls":1.5}`, `{"active_calls":true}`} {
		t.Setenv("AAVA_TEST_HEALTH_JSON", payload)
		if _, _, err := queryActiveCalls(); err == nil {
			t.Fatalf("health payload must fail closed: %s", payload)
		}
	}
}

func TestEngineStartingDuringBuildIsRecheckedBeforeRecovery(t *testing.T) {
	withInjectedComposePolicy(t)
	commands := withDockerActionState(t, "", map[string]bool{})
	ctx := recoveryContext(t.TempDir(), "", "")
	ctx.servicesToRebuild["ai_engine"] = true
	ctx.runningBeforeUpdate = map[string]bool{"ai_engine": true}
	originalRun := runDockerCommandForUpdate
	statusReads := 0
	runDockerCommandForUpdate = func(name string, args ...string) (string, error) {
		out, err := originalRun(name, args...)
		if strings.Join(args, " ") == "compose ps --services --status running" {
			statusReads++
			if statusReads > 1 {
				return "ai_engine\n", nil
			}
		}
		return out, err
	}
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
	queryActiveCallsForUpdate = func() (int, bool, error) { return 1, true, nil }
	if err := applyDockerActions(ctx); err == nil || !strings.Contains(err.Error(), "1 active call(s)") {
		t.Fatalf("engine starting during build bypassed the guard: %v", err)
	}
	if commandContainingSeen(*commands, "compose up") {
		t.Fatal("recovery interrupted a call accepted by the newly started engine")
	}
}

func TestActiveCallsGuardRunningLocalAIButAllowBuildOnlyRecovery(t *testing.T) {
	for _, running := range []bool{true, false} {
		t.Run(fmt.Sprintf("local-running-%t", running), func(t *testing.T) {
			initRecoveryUpdateRepo(t)
			withDockerActionState(t, "ai_engine\n", map[string]bool{"local_ai_server": true})
			t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
			probed := false
			queryActiveCallsForUpdate = func() (int, bool, error) { probed = true; return 1, true, nil }
			ctx := recoveryContext(t.TempDir(), "", "")
			ctx.servicesToRebuild["local_ai_server"] = true
			ctx.localAIExisting = true
			ctx.currentlyRunning = map[string]bool{"ai_engine": true, "local_ai_server": running}
			err := preflightDockerChangeGuard(ctx)
			if (err != nil) != running || probed != running {
				t.Fatalf("unexpected Local AI guard outcome: running=%t probed=%t err=%v", running, probed, err)
			}
		})
	}
}

func TestInferenceOnlyHostRequiresRemoteDrainForRuntimeChanges(t *testing.T) {
	withDockerActionState(t, "local_ai_server\n", map[string]bool{"local_ai_server": true})
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
	if err := guardUpdateActiveCalls("recreate Local AI", false, true); err == nil || !strings.Contains(err.Error(), "remote active calls") {
		t.Fatalf("missing local engine must not imply remote calls are drained: %v", err)
	}
	if err := guardUpdateActiveCalls("build stopped image", false, false); err != nil {
		t.Fatalf("build-only recovery should remain available: %v", err)
	}
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "true")
	if err := guardUpdateActiveCalls("recreate after verified drain", false, true); err != nil {
		t.Fatal(err)
	}
}

func TestTargetBranchMappingRetainsMainAndCustom(t *testing.T) {
	_, _, target := initRecoveryUpdateRepo(t)
	origin, _ := runGitCmd("remote", "get-url", "origin")
	runLocalGit(t, "--git-dir="+strings.TrimSpace(origin), "branch", "release/7.7", target)
	clone := filepath.Join(t.TempDir(), "single-branch")
	runLocalGit(t, "clone", "--single-branch", "--branch", "main", strings.TrimSpace(origin), clone)
	if err := os.Chdir(clone); err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
	runLocalGit(t, "config", "--add", "remote.origin.fetch", "+refs/heads/custom:refs/remotes/origin/custom")
	runLocalGit(t, "fetch", "origin", "refs/heads/release/7.7:refs/remotes/origin/release/7.7")
	if err := ensureTargetBranchMapping("origin", "release/7.7"); err != nil {
		t.Fatal(err)
	}
	if err := ensureTargetBranchMapping("origin", "release/7.7"); err != nil {
		t.Fatal(err)
	}
	out, _ := runGitCmd("config", "--get-all", "remote.origin.fetch")
	if len(strings.Fields(out)) != 3 || !strings.Contains(out, "refs/heads/main:") || !strings.Contains(out, "refs/heads/custom:") {
		t.Fatalf("lost mappings: %s", out)
	}
	if err := gitCheckoutPinned("release/7.7", "origin/release/7.7", target); err != nil {
		t.Fatal(err)
	}
}

func TestPinnedCheckoutTrackingFailureIsWarning(t *testing.T) {
	_, _, target := initRecoveryUpdateRepo(t)
	if err := gitCheckoutPinned("release/7.7", "origin/nonexistent", target); err != nil {
		t.Fatalf("tracking failure aborted checkout: %v", err)
	}
	head, _ := gitRevParse("HEAD")
	if head != target {
		t.Fatal(head)
	}
}

func TestPostCheckoutFailurePersistsTruthfulRecovery(t *testing.T) {
	root, base, target := initRecoveryUpdateRepo(t)
	withDockerActionState(t, "ai_engine\n", map[string]bool{})
	normal := runDockerCommandForUpdate
	runDockerCommandForUpdate = func(name string, args ...string) (string, error) {
		if strings.Join(args, " ") == "compose build ai_engine" {
			return "", errors.New("injected build failure")
		}
		return normal(name, args...)
	}
	err := runUpdate()
	if err == nil || !strings.Contains(err.Error(), "Docker application may be incomplete") || !strings.Contains(err.Error(), base) || !strings.Contains(err.Error(), target) || !strings.Contains(err.Error(), "--self-update=false") {
		t.Fatalf("untruthful error: %v", err)
	}
	pending, e := readPendingDockerActions(root)
	if e != nil || pending == nil || pending.ActualSHA != target || pending.FinishCommand == "" {
		t.Fatalf("missing durable recovery: %#v %v", pending, e)
	}
}

func TestPreSwitchFailureFinishCommandRetainsAuthorizedCheckout(t *testing.T) {
	root, base, target := initRecoveryUpdateRepo(t)
	withDockerActionState(t, "ai_engine\n", map[string]bool{})
	origin, _ := runGitCmd("remote", "get-url", "origin")
	runLocalGit(t, "--git-dir="+strings.TrimSpace(origin), "branch", "release/7.7", target)
	oldCheckout, oldIncludeUI := updateCheckout, updateIncludeUI
	t.Cleanup(func() { updateCheckout, updateIncludeUI = oldCheckout, oldIncludeUI })
	updateRef, updateCheckout = "release/7.7", true
	fault := filepath.Join(root, ".git", "config.lock")
	if err := os.WriteFile(fault, []byte("injected lock"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := runUpdate(); err == nil {
		t.Fatal("expected pre-switch mapping failure")
	}
	pending, err := readPendingDockerActions(root)
	if err != nil || pending == nil || pending.ActualSHA != base {
		t.Fatalf("missing pre-switch state: %#v %v", pending, err)
	}
	if !strings.Contains(pending.FinishCommand, "--checkout=true") {
		t.Fatalf("finish cannot switch to reviewed branch: %s", pending.FinishCommand)
	}
	if err := os.Remove(fault); err != nil {
		t.Fatal(err)
	}
	// Execute the emitted shell guard and capture its exact immutable target and
	// argv, then dispatch to the same updater with the fixture Docker controls.
	capture := filepath.Join(t.TempDir(), "args")
	bin := t.TempDir()
	shim := "#!/bin/sh\nprintf '%s\\n' \"$AAVA_UPDATE_RESOLVED_SHA\" \"$@\" > " + quoteRecoveryShell(capture) + "\n"
	if err := os.WriteFile(filepath.Join(bin, "agent"), []byte(shim), 0700); err != nil {
		t.Fatal(err)
	}
	command := exec.Command("bash", "-c", pending.FinishCommand)
	command.Env = append(os.Environ(), "PATH="+bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	if out, err := command.CombinedOutput(); err != nil {
		t.Fatalf("emitted command failed: %v %s", err, out)
	}
	raw, err := os.ReadFile(capture)
	if err != nil {
		t.Fatal(err)
	}
	args := strings.Split(strings.TrimSpace(string(raw)), "\n")
	if len(args) < 3 || args[0] != target || args[1] != "update" {
		t.Fatalf("lost pinned identity/command: %q", args)
	}
	t.Setenv("AAVA_UPDATE_RESOLVED_SHA", args[0])
	if err := updateCmd.ParseFlags(args[2:]); err != nil {
		t.Fatal(err)
	}
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
	if head, _ := gitRevParse("HEAD"); head != target {
		t.Fatal("finish failed to reach pinned target")
	}
	if branch, _ := gitCurrentBranch(); strings.TrimSpace(branch) != "release/7.7" {
		t.Fatal("finish left original branch")
	}
	if pending, err := readPendingDockerActions(root); err != nil || pending != nil {
		t.Fatalf("finish left pending work: %#v %v", pending, err)
	}
}
