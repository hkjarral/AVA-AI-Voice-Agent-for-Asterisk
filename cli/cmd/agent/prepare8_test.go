package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestPrepare8NormalCommandUsesCanonicalReport(t *testing.T) {
	root, _, _ := initRecoveryUpdateRepo(t)
	if err := os.MkdirAll(filepath.Join(root, "data"), 0755); err != nil {
		t.Fatal(err)
	}
	command, _, err := rootCmd.Find([]string{"prepare-8"})
	if err != nil || command == rootCmd {
		t.Fatal("prepare-8 command is missing")
	}
	output := &bytes.Buffer{}
	command.SetOut(output)
	t.Cleanup(func() {
		command.SetOut(nil)
		_ = command.Flags().Set("ref", "v8.0.0")
		_ = command.Flags().Set("json", "false")
	})
	_ = command.Flags().Set("ref", "main")
	_ = command.Flags().Set("json", "true")
	if err := command.RunE(command, nil); err != nil {
		t.Fatal(err)
	}
	var report map[string]any
	if json.Unmarshal(output.Bytes(), &report) != nil || report["schema_version"] != float64(2) || report["can_upgrade"] != false {
		t.Fatalf("invalid canonical report: %s", output)
	}
	if info, err := os.Stat(filepath.Join(root, "data", "upgrade-prep")); err != nil || !info.IsDir() {
		t.Fatal("report command must initialize the receipt directory")
	}
	if len(report) != 9 {
		t.Fatalf("public report keys changed: %v", report)
	}
}

func TestPrepare8IncludedAccountNoticeHumanAndJSONParity(t *testing.T) {
	initRecoveryUpdateRepo(t)
	command, _, err := rootCmd.Find([]string{"prepare-8"})
	if err != nil {
		t.Fatal(err)
	}
	old := preparationCommand
	preparationCommand = func(options preparationOptions) (json.RawMessage, error) {
		return json.RawMessage(`{"items":[{"id":"target","state":"pass","reason":"target_readiness_available","actions":["account_migration_included"]}],"backup":{"state":"verified"},"can_record":true}`), nil
	}
	output := &bytes.Buffer{}
	command.SetOut(output)
	t.Cleanup(func() {
		preparationCommand = old
		command.SetOut(nil)
		_ = command.Flags().Set("ref", "v8.0.0")
		_ = command.Flags().Set("json", "false")
	})
	_ = command.Flags().Set("ref", "main")
	_ = command.Flags().Set("json", "true")
	if err := command.RunE(command, nil); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(output.String(), `"account_migration_included"`) {
		t.Fatalf("missing canonical action: %s", output)
	}
	output.Reset()
	_ = command.Flags().Set("json", "false")
	if err := command.RunE(command, nil); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(output.String(), "After the upgrade, sign in with your existing recovery admin account") || !strings.Contains(output.String(), "No account changes are needed before the upgrade.") {
		t.Fatalf("missing account transition notice: %s", output)
	}
}

func TestUpdateDefaultMainUsesPreparationGateBeforeCheckout(t *testing.T) {
	for _, skip := range []bool{false, true} {
		t.Run(map[bool]string{false: "ordinary", true: "unsupported_skip"}[skip], func(t *testing.T) {
			root, base, _ := initRecoveryUpdateRepo(t)
			t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
			runLocalGit(t, "fetch", "origin", "main")
			runLocalGit(t, "reset", "--hard", "FETCH_HEAD")
			os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), []byte("app = FastAPI(version=\"8.0.0\")\n"), 0600)
			runLocalGit(t, "add", "admin_ui/backend/main.py")
			runLocalGit(t, "commit", "-m", "major target fixture")
			target, _ := gitRevParse("HEAD")
			runLocalGit(t, "push", "origin", "HEAD:main")
			runLocalGit(t, "reset", "--hard", base)
			oldCommand := preparationCommand
			oldSkip := updateSkipPrepare
			t.Cleanup(func() { preparationCommand = oldCommand; updateSkipPrepare = oldSkip })
			updateSkipPrepare = skip
			calls := 0
			preparationCommand = func(options preparationOptions) (json.RawMessage, error) {
				calls++
				if options.Operation != "admit" || options.Commit != target || options.Ref != "main" || options.SkipPrepare != skip {
					t.Fatalf("wrong gate invocation: %+v", options)
				}
				return nil, errors.New("preparation needs action")
			}
			if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "preparation needs action") {
				t.Fatalf("gate should refuse: %v", err)
			}
			if calls != 1 {
				t.Fatalf("gate calls=%d", calls)
			}
			head, _ := gitRevParse("HEAD")
			if head != base {
				t.Fatal("refused major update changed checkout")
			}
		})
	}
}

func TestPreparationDeadlineOwnsBlockedChild(t *testing.T) {
	if os.PathSeparator == '\\' {
		t.Skip("POSIX process-group fixture")
	}
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "python3"), []byte("#!/bin/sh\nsleep 30\n"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	old := preparationLimit
	preparationLimit = 50 * time.Millisecond
	t.Cleanup(func() { preparationLimit = old })
	start := time.Now()
	_, err := executePreparation(preparationOptions{Root: t.TempDir(), Operation: "report", Ref: "main", Mode: "main"})
	if err == nil || time.Since(start) > 2*time.Second {
		t.Fatalf("owned child did not stop promptly: %v", err)
	}
}

func TestPreparationAdapterDoesNotExposeEnvironmentValues(t *testing.T) {
	t.Setenv("PRIVATE_TEST_KEY", "do-not-project-secret")
	output, err := preparationAdapter([]byte(`{"kind":"process_presence","names":["PRIVATE_TEST_KEY"],"environment":{"PRIVATE_TEST_KEY":"engine-only-secret"}}`))
	raw, _ := json.Marshal(output)
	if err != nil || strings.Contains(string(raw), "do-not-project-secret") || !strings.Contains(string(raw), "nonempty") {
		t.Fatalf("unsafe presence projection: %s %v", raw, err)
	}
}

func TestPlanHonorsReservedSHAAndOriginalBranch(t *testing.T) {
	root, base, target := initRecoveryUpdateRepo(t)
	runLocalGit(t, "fetch", "origin", "main")
	runLocalGit(t, "reset", "--hard", "FETCH_HEAD")
	os.WriteFile(filepath.Join(root, "later.txt"), []byte("later remote change\n"), 0600)
	runLocalGit(t, "add", "later.txt")
	runLocalGit(t, "commit", "-m", "later remote target")
	runLocalGit(t, "push", "origin", "HEAD:main")
	runLocalGit(t, "reset", "--hard", base)
	t.Setenv("AAVA_UPDATE_RESOLVED_SHA", target)
	updatePlan = true
	updatePlanJSON = true
	oldStdout := os.Stdout
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	os.Stdout = writer
	planErr := runUpdate()
	os.Stdout = oldStdout
	writer.Close()
	raw, _ := io.ReadAll(reader)
	reader.Close()
	if planErr != nil {
		t.Fatal(planErr)
	}
	// runUpdate prints a step before the JSON; inspect the actual bounded report.
	start := bytes.IndexByte(raw, '{')
	if start < 0 {
		t.Fatalf("missing plan: %s", raw)
	}
	var plan updatePlanReport
	if json.Unmarshal(raw[start:], &plan) != nil {
		t.Fatalf("invalid plan: %s", raw)
	}
	if plan.Ref != "main" || plan.NewSHA != target || plan.TargetBranch != "main" {
		t.Fatalf("lost reserved target/branch semantics: %+v", plan)
	}
	if plan.NewSHA != target {
		t.Fatal("plan resolved a moved remote ref")
	}
}

func TestMajorPreparedTargetRefusesAheadLocalBranchWithoutDiscard(t *testing.T) {
	root, base, _ := initRecoveryUpdateRepo(t)
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
	runLocalGit(t, "fetch", "origin", "main")
	runLocalGit(t, "reset", "--hard", "FETCH_HEAD")
	os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), []byte("app = FastAPI(version=\"8.0.0\")\n"), 0600)
	runLocalGit(t, "add", "admin_ui/backend/main.py")
	runLocalGit(t, "commit", "-m", "prepared target")
	target, _ := gitRevParse("HEAD")
	runLocalGit(t, "push", "origin", "HEAD:main")
	os.WriteFile(filepath.Join(root, "local-only.txt"), []byte("preserve this local commit\n"), 0600)
	runLocalGit(t, "add", "local-only.txt")
	runLocalGit(t, "commit", "-m", "local ahead commit")
	ahead, _ := gitRevParse("HEAD")
	runLocalGit(t, "checkout", "-b", "release/7.7", base)
	oldCommand := preparationCommand
	oldCalls := queryActiveCallsForUpdate
	oldCheckout := updateCheckout
	t.Cleanup(func() {
		preparationCommand = oldCommand
		queryActiveCallsForUpdate = oldCalls
		updateCheckout = oldCheckout
	})
	updateCheckout = true
	queryActiveCallsForUpdate = func() (int, bool, error) { return 0, true, nil }
	preparationCommand = func(options preparationOptions) (json.RawMessage, error) {
		if options.Operation == "finish" {
			return json.RawMessage(`{}`), nil
		}
		if _, err := options.AcquireLease(); err != nil {
			return nil, err
		}
		return json.Marshal(preparationAdmission{JobID: strings.Repeat("1", 32), RecordID: strings.Repeat("2", 32), SourceCommit: base, TargetCommit: target})
	}
	err := runUpdate()
	if err == nil || !strings.Contains(err.Error(), "differs from the prepared target") {
		t.Fatalf("ahead local branch must refuse: %v", err)
	}
	head, _ := gitRevParse("HEAD")
	branch, _ := gitCurrentBranch()
	localMain, _ := gitRevParse("main")
	if head != base || branch != "release/7.7" || localMain != ahead {
		t.Fatal("refusal changed source branch or discarded local commits")
	}
}

func TestMajorCallSafetyCannotBeOverridden(t *testing.T) {
	old := queryActiveCallsForUpdate
	t.Cleanup(func() { queryActiveCallsForUpdate = old })
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "true")
	for _, value := range []struct {
		count     int
		reachable bool
	}{{1, true}, {0, false}} {
		queryActiveCallsForUpdate = func() (int, bool, error) { return value.count, value.reachable, nil }
		if checkMajorUpdateCalls() == nil {
			t.Fatal("major call guard accepted unqualified idle state")
		}
	}
	queryActiveCallsForUpdate = func() (int, bool, error) { return 0, true, nil }
	if err := checkMajorUpdateCalls(); err != nil {
		t.Fatal(err)
	}
	oldTarget := preparationTarget
	t.Cleanup(func() { preparationTarget = oldTarget })
	root, source, _ := initRecoveryUpdateRepo(t)
	preparationTarget = func(_ string, commit string) (int, error) {
		if commit == source {
			return 7, nil
		}
		return 8, nil
	}
	if _, err := prepareMajorUpdate(root, "main", strings.Repeat("a", 40)); err == nil || !strings.Contains(err.Error(), "override") {
		t.Fatalf("major admission must reject forced calls: %v", err)
	}
}

func TestNativeCredentialPathSelectionRetainsFileRouteForCanonicalAssessment(t *testing.T) {
	raw := `providers:
  openai:
    api_key_file: /app/project/secrets/key.txt
    api_key: do-not-export-this-credential
`
	request, _ := json.Marshal(map[string]any{"kind": "credential_paths", "source": base64.StdEncoding.EncodeToString([]byte(raw))})
	result, err := preparationAdapter(request)
	encoded, _ := json.Marshal(result)
	if err != nil || strings.Contains(string(encoded), "do-not-export-this-credential") || !strings.Contains(string(encoded), "/app/project/secrets/key.txt") {
		t.Fatalf("bad private file selector: %s %v", encoded, err)
	}
}

func TestPreparationLeaseDenialReachesChildBeforeCleanup(t *testing.T) {
	if os.PathSeparator == '\\' {
		t.Skip("POSIX protocol fixture")
	}
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("Python3 required")
	}
	bin := t.TempDir()
	marker := filepath.Join(bin, "failed-job.json")
	script := `#!` + python + `
import json,os,sys
print(json.dumps({'schema_version':1,'kind':'acquire_update_lock'}),flush=True)
reply=json.loads(sys.stdin.readline())
if reply=={'ok':False}:
    with open(os.environ['PREP_FAILURE_MARKER'],'w') as stream:
        json.dump({'status':'failed','finished_at':'fixture'},stream)
    print(json.dumps({'schema_version':1,'kind':'result','ok':False,'detail':'Another update is running. Check Recent Runs before continuing.'}),flush=True)
    raise SystemExit(1)
raise SystemExit(2)
`
	if err := os.WriteFile(filepath.Join(bin, "python3"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("PREP_FAILURE_MARKER", marker)
	_, err = executePreparation(preparationOptions{Root: t.TempDir(), Operation: "admit", Ref: "main", Mode: "main", AcquireLease: func() (func(), error) { return nil, errors.New("synthetic lease held") }})
	if err == nil || !strings.Contains(err.Error(), "Another update is running") {
		t.Fatalf("child refusal lost: %v", err)
	}
	raw, readErr := os.ReadFile(marker)
	if readErr != nil || !strings.Contains(string(raw), `"status": "failed"`) {
		t.Fatalf("child was killed before known refusal cleanup: %s %v", raw, readErr)
	}
}

func TestPrepare8BranchChecksFetchedTargetRatherThanStaleLocalBranch(t *testing.T) {
	root, base, _ := initRecoveryUpdateRepo(t)
	runLocalGit(t, "fetch", "origin", "main")
	runLocalGit(t, "reset", "--hard", "FETCH_HEAD")
	os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), []byte("app = FastAPI(version=\"8.0.0\")\n"), 0600)
	runLocalGit(t, "add", "admin_ui/backend/main.py")
	runLocalGit(t, "commit", "-m", "remote major target")
	target, _ := gitRevParse("HEAD")
	runLocalGit(t, "push", "origin", "HEAD:main")
	runLocalGit(t, "reset", "--hard", base)
	command, _, err := rootCmd.Find([]string{"prepare-8"})
	if err != nil {
		t.Fatal(err)
	}
	old := preparationCommand
	t.Cleanup(func() {
		preparationCommand = old
		command.SetOut(nil)
		command.Flags().Set("ref", "v8.0.0")
		command.Flags().Set("json", "false")
	})
	var observed string
	preparationCommand = func(options preparationOptions) (json.RawMessage, error) {
		observed = options.Commit
		return json.RawMessage(`{"schema_version":2}`), nil
	}
	command.SetOut(&bytes.Buffer{})
	command.Flags().Set("ref", "main")
	command.Flags().Set("json", "true")
	if err := command.RunE(command, nil); err != nil {
		t.Fatal(err)
	}
	if observed != target {
		t.Fatalf("prepare-8 checked stale local source %s rather than fetched target %s", observed, target)
	}
	head, _ := gitRevParse("HEAD")
	if head != base {
		t.Fatal("report command changed the local branch")
	}
}

func TestPrepare8HumanBackupPrerequisiteRemainsAdvisory(t *testing.T) {
	initRecoveryUpdateRepo(t)
	command, _, err := rootCmd.Find([]string{"prepare-8"})
	if err != nil {
		t.Fatal(err)
	}
	oldCommand := preparationCommand
	output := &bytes.Buffer{}
	command.SetOut(output)
	t.Cleanup(func() {
		preparationCommand = oldCommand
		command.SetOut(nil)
		_ = command.Flags().Set("ref", "v8.0.0")
		_ = command.Flags().Set("json", "false")
	})
	preparationCommand = func(options preparationOptions) (json.RawMessage, error) {
		return json.RawMessage(`{"items":[{"id":"backup","state":"not_observed","reason":"backup_unavailable","actions":["review_backup"]}],"backup":{"state":"not_verified"},"can_record":true}`), nil
	}
	_ = command.Flags().Set("json", "false")
	if err := command.RunE(command, nil); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"Recovery backup: Not checked", "Python 3.6 or newer with a working SQLite module", "AVA cannot verify the host Python prerequisite from this check", "python3 -I -S -B -c", "own backup or snapshot"} {
		if !strings.Contains(output.String(), want) {
			t.Errorf("missing %q in %s", want, output)
		}
	}
	output.Reset()
	_ = command.Flags().Set("json", "true")
	if err := command.RunE(command, nil); err != nil {
		t.Fatal(err)
	}
	var result map[string]any
	if err := json.Unmarshal(output.Bytes(), &result); err != nil || len(result) != 3 {
		t.Fatalf("JSON report changed: %s (%v)", output, err)
	}
}

func TestEightPatchUpdateSkipsOnlySevenPreparation(t *testing.T) {
	root, _, _ := initRecoveryUpdateRepo(t)
	if err := os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), []byte("from src import __version__\napp = FastAPI(version=__version__)\n"), 0600); err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "add", "admin_ui/backend/main.py")
	os.MkdirAll(filepath.Join(root, "src"), 0700)
	os.WriteFile(filepath.Join(root, "src", "__init__.py"), []byte("__version__ = \"8.0.0\"\n"), 0600)
	runLocalGit(t, "add", "src/__init__.py")
	runLocalGit(t, "commit", "-m", "installed eight")
	if err := os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), []byte("from src import __version__\napp = FastAPI(version=__version__)\n"), 0600); err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "add", "admin_ui/backend/main.py")
	if err := os.WriteFile(filepath.Join(root, "Dockerfile"), []byte("FROM scratch\n# patch fixture\n"), 0600); err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "add", "Dockerfile")
	os.WriteFile(filepath.Join(root, "src", "__init__.py"), []byte("__version__ = \"8.0.1\"\n"), 0600)
	runLocalGit(t, "add", "src/__init__.py")
	runLocalGit(t, "commit", "-m", "patch eight")
	target, _ := gitRevParse("HEAD")
	runLocalGit(t, "reset", "--hard", "HEAD~1")
	old := preparationCommand
	t.Cleanup(func() { preparationCommand = old })
	preparationCommand = func(preparationOptions) (json.RawMessage, error) {
		t.Fatal("8.x patch entered 7.x census")
		return nil, nil
	}
	admission, err := prepareMajorUpdate(root, "main", target)
	if err != nil || admission != nil {
		t.Fatalf("normal 8.x update must retain normal safety path: %v %v", admission, err)
	}
	// The bypass does not bypass final capacity, lease exclusion or idle proof.
	t.Setenv("AAVA_UPDATE_RESOLVED_SHA", target)
	t.Setenv("AAVA_UPDATE_FORCE_ACTIVE_CALLS", "false")
	withDockerActionState(t, "ai_engine\n", map[string]bool{"ai_engine": true})
	preflights := 0
	checkUpdateResources = func(_ string, _ []string, _, _ string, preliminary bool, _ *resourcePreflightReport) error {
		preflights++
		if !preliminary {
			if release, err := acquireUpdateLock(root); err == nil {
				release()
				t.Fatal("final preflight ran outside update lease")
			}
		}
		return nil
	}
	oldCalls := queryActiveCallsForUpdate
	t.Cleanup(func() { queryActiveCallsForUpdate = oldCalls })
	queryActiveCallsForUpdate = func() (int, bool, error) { return 1, true, nil }
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "active call") {
		t.Fatalf("8.x patch waived idle safety: %v", err)
	}
	if preflights < 2 {
		t.Fatal("8.x patch waived capacity preflight")
	}
	if _, err := os.Stat(filepath.Join(root, ".agent", "updates", "update.lock")); !os.IsNotExist(err) {
		t.Fatal("8.x refusal retained finished lock")
	}
}

func TestFutureMajorCannotSkipPreparation(t *testing.T) {
	oldTarget := preparationTarget
	oldSkip := updateSkipPrepare
	t.Cleanup(func() { preparationTarget = oldTarget; updateSkipPrepare = oldSkip })
	preparationTarget = func(string, string) (int, error) { return 9, nil }
	updateSkipPrepare = true
	if _, err := prepareMajorUpdate(t.TempDir(), "main", strings.Repeat("a", 40)); err == nil || !strings.Contains(err.Error(), "future major") {
		t.Fatalf("future major bypassed admission: %v", err)
	}
}

func TestPrepare8ConfigurationAdvisoryHumanOnly(t *testing.T) {
	initRecoveryUpdateRepo(t)
	command, _, err := rootCmd.Find([]string{"prepare-8"})
	if err != nil {
		t.Fatal(err)
	}
	old := preparationCommand
	output := &bytes.Buffer{}
	command.SetOut(output)
	t.Cleanup(func() {
		preparationCommand = old
		command.SetOut(nil)
		_ = command.Flags().Set("ref", "v8.0.0")
		_ = command.Flags().Set("json", "false")
	})
	_ = command.Flags().Set("ref", "main")
	notice := "Agents and settings is advisory in AVA 8.0.0 and does not block this upgrade. AVA 8.0 validates your settings when it starts; if it cannot, restore with your recovery backup."
	for _, state := range []string{"pass", "not_observed", "attention", "fail"} {
		raw := json.RawMessage(`{"items":[{"id":"config_agents","state":"` + state + `","reason":"config_inputs_unavailable"}],"backup":{"state":"verified"},"can_record":true}`)
		preparationCommand = func(options preparationOptions) (json.RawMessage, error) { return raw, nil }
		output.Reset()
		_ = command.Flags().Set("json", "true")
		if err := command.RunE(command, nil); err != nil {
			t.Fatal(err)
		}
		if strings.TrimSpace(output.String()) != string(raw) {
			t.Fatalf("JSON changed: %s", output)
		}
		output.Reset()
		_ = command.Flags().Set("json", "false")
		if err := command.RunE(command, nil); err != nil {
			t.Fatal(err)
		}
		expected := 1
		if state == "pass" {
			expected = 0
		}
		if strings.Count(output.String(), notice) != expected {
			t.Fatalf("state %s advisory mismatch: %s", state, output)
		}
	}
}

func TestPreparationAdapterIgnoresCallerEnvironment(t *testing.T) {
	t.Setenv("PRIVATE_TEST_KEY", "caller-only-secret")
	output, err := preparationAdapter([]byte(`{"kind":"process_presence","names":["PRIVATE_TEST_KEY"],"environment":{}}`))
	raw, _ := json.Marshal(output)
	if err != nil || !strings.Contains(string(raw), `"state":"unset"`) {
		t.Fatalf("caller shell affected facts: %s %v", raw, err)
	}
}
func TestPreparationAdapterUsesEngineEnvironment(t *testing.T) {
	t.Setenv("PRIVATE_TEST_KEY", "")
	if err := os.Unsetenv("PRIVATE_TEST_KEY"); err != nil {
		t.Fatal(err)
	}
	output, err := preparationAdapter([]byte(`{"kind":"process_presence","names":["PRIVATE_TEST_KEY"],"environment":{"PRIVATE_TEST_KEY":"engine-only-secret"}}`))
	raw, _ := json.Marshal(output)
	if err != nil || strings.Contains(string(raw), "engine-only-secret") || !strings.Contains(string(raw), `"state":"nonempty"`) {
		t.Fatalf("wrong engine projection: %s %v", raw, err)
	}
}

func TestPreparationAdapterBoundsEnginePresence(t *testing.T) {
	for _, raw := range []string{
		`{"kind":"process_presence","names":["BAD-NAME"],"environment":{}}`,
		`{"kind":"process_presence","names":["KEY","KEY"],"environment":{}}`,
	} {
		if _, err := preparationAdapter([]byte(raw)); err == nil {
			t.Fatalf("accepted invalid presence request: %s", raw)
		}
	}
}

func TestPreparationAdapterExactYAMLNullFacts(t *testing.T) {
	for _, value := range []string{"null", "Null", "NULL", "~", " \tNull\n", "nUlL", "null-value", "true", "0", "synthetic-private-key", " ", ""} {
		expected := value == "null" || value == "Null" || value == "NULL" || value == "~" || value == " "
		request, _ := json.Marshal(map[string]any{"kind": "process_presence", "names": []string{"CUSTOM_KEY"}, "environment": map[string]string{"CUSTOM_KEY": value}})
		output, err := preparationAdapter(request)
		if err != nil {
			t.Fatal(err)
		}
		fact := output["CUSTOM_KEY"].(map[string]any)
		flag, _ := fact["yaml_null"].(bool)
		if flag != expected {
			t.Fatalf("yaml null flag mismatch: %v", fact)
		}
		raw, _ := json.Marshal(output)
		if strings.Contains(string(raw), "synthetic-private-key") {
			t.Fatal("source value escaped projection")
		}
	}
}

func TestPreparationAdapterScalarClasses(t *testing.T) {
	for raw, want := range map[string]string{"null": "null", " ": "null", "\u00a0null\u00a0": "truthy", "false": "falsy", "0": "falsy", "[]": "falsy", "{}": "falsy", "' '": "blank", "''": "falsy", "'false'": "truthy", "123abc": "truthy", "0abcd": "truthy", "123e4567-e89b-12d3-a456-426614174000": "truthy", "1e3": "unknown", "yes": "unknown", "!!str null": "unknown", "&a null": "unknown", "null\nx: y": "unknown"} {
		request, _ := json.Marshal(map[string]any{"kind": "process_presence", "names": []string{"KEY"}, "environment": map[string]string{"KEY": raw}})
		output, err := preparationAdapter(request)
		if err != nil {
			t.Fatal(err)
		}
		fact := output["KEY"].(map[string]any)
		if fact["yaml_value"] != want {
			t.Fatalf("scalar class mismatch: got %v want %s", fact["yaml_value"], want)
		}
		if flag, _ := fact["yaml_null"].(bool); flag != (want == "null") {
			t.Fatal("null marker mismatch")
		}
	}
}

func TestPreparationAdapterQuotedScalarWitness(t *testing.T) {
	for raw, safe := range map[string]bool{"ordinary-key": true, "false": true, "0": true, "\u00a0null\u00a0": true, "a\tb": true, "$EMPTY": false, "${SET}": false, "synthetic-private-\"broken": false, "synthetic-private-'broken": false, "a\\b": false, "\u2028": false, "\u2029": false} {
		request, _ := json.Marshal(map[string]any{"kind": "process_presence", "names": []string{"KEY"}, "environment": map[string]string{"KEY": raw}})
		output, err := preparationAdapter(request)
		if err != nil {
			t.Fatal(err)
		}
		fact := output["KEY"].(map[string]any)
		if fact["yaml_quoted_safe"] != safe {
			t.Fatal("quoted scalar witness mismatch")
		}
		if strings.Contains(raw, "$") && fact["yaml_value"] != "unknown" {
			t.Fatal("second expansion classified")
		}
	}
}
