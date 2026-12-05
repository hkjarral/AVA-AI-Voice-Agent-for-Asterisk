package main

import (
	"encoding/json"
	"errors"
	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/updatepreflight"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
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

func TestEmbeddedResourceProbeUsesStdinAndActuallyExecutes(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("fixture uses POSIX executable shims; native Linux qualification covers argv transport")
	}
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 unavailable")
	}
	bin := t.TempDir()
	capture := filepath.Join(bin, "transport.json")
	// A transparent launcher records the actual argv/stdin boundary, then runs
	// real Python and the full embedded probe. Docker is an inert error fixture.
	launcher := "#!" + python + "\n" + `import json,os,subprocess,sys
source=sys.stdin.read()
with open(os.environ['TRANSPORT_CAPTURE'],'w') as stream:
    json.dump({'largest_arg':max(map(len,sys.argv[1:])), 'source':source},stream)
result=subprocess.run([sys.executable]+sys.argv[1:],input=source,text=True,capture_output=True)
sys.stdout.write(result.stdout);sys.stderr.write(result.stderr)
raise SystemExit(result.returncode)
`
	if err := os.WriteFile(filepath.Join(bin, "python3"), []byte(launcher), 0700); err != nil {
		t.Fatal(err)
	}
	docker := "#!/bin/sh\necho \"docker: 'buildx' is not a docker command.\" >&2\nexit 1\n"
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(docker), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("TRANSPORT_CAPTURE", capture)
	err = runUpdateResourcePreflight(t.TempDir(), nil, "", "", false, nil)
	if err == nil || !strings.Contains(err.Error(), "Buildx is missing") {
		t.Fatalf("real probe did not execute/refuse normally: %v", err)
	}
	raw, err := os.ReadFile(capture)
	if err != nil {
		t.Fatal(err)
	}
	var observed struct {
		LargestArg int    `json:"largest_arg"`
		Source     string `json:"source"`
	}
	if err := json.Unmarshal(raw, &observed); err != nil {
		t.Fatal(err)
	}
	if observed.LargestArg > 1024 {
		t.Fatalf("embedded code remains in argv: %d bytes", observed.LargestArg)
	}
	if observed.Source != updatepreflight.Script {
		t.Fatal("embedded probe source was not streamed exactly")
	}
}
