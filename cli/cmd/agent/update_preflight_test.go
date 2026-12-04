package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestResourceRefusalPrecedesBackupsAndCheckout(t *testing.T) {
	root, base, target := initRecoveryUpdateRepo(t)
	seen := 0
	checkUpdateResources = func(_ string, services []string, sourceCommit, targetCommit string, preliminary bool, _ *resourcePreflightReport) error {
		seen++
		if seen == 1 && (!preliminary || sourceCommit != "" || targetCommit != "") {
			t.Fatal("first check must be preliminary, without a hop claim")
		}
		if seen == 2 && (preliminary || sourceCommit != base || targetCommit != target) {
			t.Fatalf("final check lost verified source/target: %q %q preliminary=%v", sourceCommit, targetCommit, preliminary)
		}
		if len(services) > 0 {
			return errors.New("available 1 GiB; required 8 GiB")
		}
		return nil
	}
	err := runUpdate()
	if err == nil || !strings.Contains(err.Error(), "required 8 GiB") {
		t.Fatalf("expected exact-set refusal: %v", err)
	}
	if seen != 2 {
		t.Fatalf("expected bootstrap and exact checks; got %d", seen)
	}
	if head, _ := gitRevParse("HEAD"); head != base {
		t.Fatal("preflight changed checkout")
	}
	if _, err := os.Stat(filepath.Join(root, ".agent", "update-backups")); !os.IsNotExist(err) {
		t.Fatal("preflight created backup state")
	}
}
func TestCheapResourceRefusalPrecedesUpdateState(t *testing.T) {
	root, base, _ := initRecoveryUpdateRepo(t)
	checkUpdateResources = func(string, []string, string, string, bool, *resourcePreflightReport) error {
		return errors.New("unknown Docker host resources")
	}
	if err := runUpdate(); err == nil {
		t.Fatal("expected refusal")
	}
	if head, _ := gitRevParse("HEAD"); head != base {
		t.Fatal("checkout changed")
	}
	if _, err := os.Stat(filepath.Join(root, ".agent")); !os.IsNotExist(err) {
		t.Fatal("preflight created updater state")
	}
}

func TestPlanResourceCheckUsesResolvedIdentityAndEmitsReport(t *testing.T) {
	_, base, target := initRecoveryUpdateRepo(t)
	updatePlan = true
	updatePlanJSON = true
	called := false
	checkUpdateResources = func(_ string, services []string, source, destination string, preliminary bool, report *resourcePreflightReport) error {
		called = true
		if preliminary || source != base || destination != target || report == nil {
			t.Fatalf("plan needs final verified check: %s %s %v", source, destination, preliminary)
		}
		report.Warnings = []string{"capacity unknown"}
		report.Capacity = map[string]interface{}{"external_verified": false}
		return nil
	}
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
	if !called {
		t.Fatal("plan bypassed resource check")
	}
}

func TestResourceProfileChangeDuringMeasurementRefusesBoundCompose(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	oldResolve, oldArgs, oldCheck := resolveComposeForUpdate, composeArgsForUpdate, checkUpdateResources
	t.Cleanup(func() {
		resolveComposeForUpdate, composeArgsForUpdate, checkUpdateResources = oldResolve, oldArgs, oldCheck
	})
	resolveComposeForUpdate = resolveComposeTopology
	composeArgsForUpdate = (*composeTopology).args
	ctx := recoveryContext(root, strings.Repeat("a", 40), strings.Repeat("b", 40))
	ctx.servicesToRebuild["local_ai_server"] = true
	checkUpdateResources = func(_ string, _ []string, _, _ string, _ bool, _ *resourcePreflightReport) error {
		if ctx.compose == nil {
			t.Fatal("measurement preceded bound Compose inputs")
		}
		return os.WriteFile(filepath.Join(root, "operator.env"), []byte("INCLUDE_MELOTTS=true\n"), 0600)
	}
	if err := checkPlannedUpdateResources(ctx, nil); err == nil || !strings.Contains(err.Error(), "changed after inspection") {
		t.Fatalf("changed profile adopted old budget: %v", err)
	}
}

func TestCapacityEnvContentSurvivesOnlyIdenticalAtomicRestore(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	bound, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	env := filepath.Join(root, "operator.env")
	original, err := os.ReadFile(env)
	if err != nil {
		t.Fatal(err)
	}
	replacement := env + ".new"
	if err := os.WriteFile(replacement, original, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(replacement, env); err != nil {
		t.Fatal(err)
	}
	if err := bound.verifyCapacityEnvironment(); err != nil {
		t.Fatalf("identical restored environment rejected: %v", err)
	}
	if err := os.WriteFile(env, []byte("INCLUDE_MELOTTS=true\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := bound.verifyCapacityEnvironment(); err == nil || !strings.Contains(err.Error(), "capacity profile") {
		t.Fatalf("changed environment accepted: %v", err)
	}
}
