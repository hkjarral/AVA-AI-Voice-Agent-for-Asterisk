package main

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func topologyFixture(t *testing.T) (string, composeContainer) {
	t.Helper()
	oldHost := composeLocalHostRoot
	composeLocalHostRoot = func(root string) (string, error) { return root, nil }
	t.Cleanup(func() { composeLocalHostRoot = oldHost })
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"docker-compose.yml", "custom.yml", "operator.env"} {
		if err := os.WriteFile(filepath.Join(root, name), []byte("services: {}\n"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	row := composeContainer{ID: strings.Repeat("a", 64)}
	row.Config.Labels = map[string]string{"com.docker.compose.project": "synthetic-stack", "com.docker.compose.service": "ai_engine", "com.docker.compose.project.working_dir": root, "com.docker.compose.project.config_files": filepath.Join(root, "docker-compose.yml") + "," + filepath.Join(root, "custom.yml"), "com.docker.compose.project.environment_file": filepath.Join(root, "operator.env")}
	row.State.Running = true
	return root, row
}
func topologyRows(t *testing.T, rows ...composeContainer) {
	t.Helper()
	old := composeTopologyCommand
	composeTopologyCommand = func(name string, args ...string) (string, error) {
		if strings.Join(args, " ") == "ps -aq --filter label=com.docker.compose.project" {
			ids := []string{}
			for i := range rows {
				ids = append(ids, fmt.Sprintf("%064x", i+1))
			}
			return strings.Join(ids, "\n"), nil
		}
		data, _ := json.Marshal(rows)
		return string(data), nil
	}
	t.Cleanup(func() { composeTopologyCommand = old })
}
func TestComposeTopologyKeepsProjectOrderedFilesAndEnvironment(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	bound, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	args, err := bound.args("up", "-d", "ai_engine")
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"compose", "--project-directory", root, "-p", "synthetic-stack", "-f", filepath.Join(root, "docker-compose.yml"), "-f", filepath.Join(root, "custom.yml"), "--env-file", filepath.Join(root, "operator.env"), "up", "-d", "ai_engine"}
	if strings.Join(args, "|") != strings.Join(want, "|") {
		t.Fatalf("lost recorded selection: %q", args)
	}
	row.Config.Labels["com.docker.compose.service"] = "admin_ui"
	topologyRows(t, row)
	if _, err := resolveComposeTopology(root); err != nil {
		t.Fatal(err)
	}
}
func TestComposeTopologyRejectsUnsafeSelections(t *testing.T) {
	for _, which := range []string{"mixed", "foreign", "missing", "symlink", "writable", "duplicate", "environment", "no-files"} {
		t.Run(which, func(t *testing.T) {
			root, row := topologyFixture(t)
			second := row
			second.Config.Labels = map[string]string{}
			for k, v := range row.Config.Labels {
				second.Config.Labels[k] = v
			}
			rows := []composeContainer{row}
			switch which {
			case "mixed":
				second.Config.Labels["com.docker.compose.project.config_files"] = filepath.Join(root, "custom.yml")
				rows = append(rows, second)
			case "foreign":
				second.Config.Labels["com.docker.compose.project.working_dir"] = "/foreign"
				rows = append(rows, second)
			case "missing":
				os.Remove(filepath.Join(root, "custom.yml"))
			case "symlink":
				os.Remove(filepath.Join(root, "custom.yml"))
				os.Symlink(filepath.Join(root, "docker-compose.yml"), filepath.Join(root, "custom.yml"))
			case "writable":
				os.Mkdir(filepath.Join(root, "data"), 0700)
				os.WriteFile(filepath.Join(root, "data", "custom.yml"), []byte("services: {}"), 0600)
				rows[0].Config.Labels["com.docker.compose.project.config_files"] = filepath.Join(root, "data", "custom.yml")
			case "duplicate":
				rows[0].Config.Labels["com.docker.compose.project.config_files"] = filepath.Join(root, "custom.yml") + "," + filepath.Join(root, "custom.yml")
			case "environment":
				rows[0].Config.Labels["com.docker.compose.project.environment_file"] = "/foreign/secret.env"
			case "no-files":
				delete(rows[0].Config.Labels, "com.docker.compose.project.config_files")
			}
			topologyRows(t, rows...)
			if _, err := resolveComposeTopology(root); err == nil {
				t.Fatal("unsafe topology accepted")
			}
		})
	}
}
func TestComposeTopologyRefusesFilesChangedAfterBinding(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	bound, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	os.WriteFile(filepath.Join(root, "custom.yml"), []byte("services: {changed: {}}"), 0600)
	if _, err := bound.args("up", "-d", "ai_engine"); err == nil {
		t.Fatal("changed file accepted")
	}
}
func TestComposeTopologyTranslatesVerifiedUpdaterMount(t *testing.T) {
	root, row := topologyFixture(t)
	host := "/synthetic/host/install"
	for _, key := range []string{"com.docker.compose.project.working_dir", "com.docker.compose.project.config_files", "com.docker.compose.project.environment_file"} {
		row.Config.Labels[key] = strings.ReplaceAll(row.Config.Labels[key], root, host)
	}
	old := composeLocalHostRoot
	composeLocalHostRoot = func(local string) (string, error) {
		if local != root {
			t.Fatal(local)
		}
		return host, nil
	}
	t.Cleanup(func() { composeLocalHostRoot = old })
	topologyRows(t, row)
	bound, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	args, err := bound.args("up", "-d", "ai_engine")
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(strings.Join(args, " "), host) {
		t.Fatalf("untranslated host file: %q", args)
	}
}
func TestFreshComposeTopologyKeepsConventionalOverrideAndGPU(t *testing.T) {
	root, _ := topologyFixture(t)
	for name, data := range map[string]string{"docker-compose.yml": "name: synthetic-fresh\nservices: {}\n", "docker-compose.override.yml": "services: {}\n", "docker-compose.gpu.yml": "services: {}\n", ".env": "GPU_AVAILABLE=true\n"} {
		os.WriteFile(filepath.Join(root, name), []byte(data), 0600)
	}
	old := composeTopologyCommand
	composeTopologyCommand = func(string, ...string) (string, error) { return "", nil }
	t.Cleanup(func() { composeTopologyCommand = old })
	bound, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	args, err := bound.args("up", "-d", "local_ai_server")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(strings.Join(args, " "), "docker-compose.override.yml") || !strings.Contains(strings.Join(args, " "), "docker-compose.gpu.yml") || bound.project != "synthetic-fresh" {
		t.Fatalf("fresh/GPU selection lost: %q", args)
	}
}

func TestUpdateActualFlowDispatchesRecordedComposeSelectors(t *testing.T) {
	root, _, _ := initRecoveryUpdateRepo(t)
	runLocalGit(t, "fetch", "origin", "main")
	runLocalGit(t, "reset", "--hard", "FETCH_HEAD")
	// Use the real topology resolver and real command dispatch in this integration
	// fixture. Only the Docker executable and active-call response are synthetic.
	resolveComposeForUpdate = resolveComposeTopology
	composeArgsForUpdate = (*composeTopology).args
	composeTopologyCommand = quietComposeMetadata
	oldMetadata := composeTopologyCommand
	t.Cleanup(func() { composeTopologyCommand = oldMetadata })
	files := map[string]string{
		"docker-compose.yml": "name: synthetic-stack\nservices: {ai_engine: {image: synthetic:fixed}}\n",
		"custom.yml":         "services:\n  ai_engine:\n    network_mode: none\n    environment: {SYNTHETIC_MARKER: retained}\n    volumes: [synthetic_state:/synthetic]\nvolumes: {synthetic_state: {}}\n",
		"operator.env":       "SYNTHETIC_ONLY=true\n",
	}
	for name, data := range files {
		if err := os.WriteFile(filepath.Join(root, name), []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.MkdirAll(filepath.Join(root, "admin_ui", "backend"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), []byte("app = FastAPI(version=\"7.7.6\")\n"), 0600); err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "add", "docker-compose.yml", "custom.yml", "operator.env", "admin_ui/backend/main.py")
	runLocalGit(t, "commit", "-m", "synthetic compose selectors")
	target, _ := gitRevParse("HEAD")
	runLocalGit(t, "push", "origin", "HEAD:main")
	runLocalGit(t, "reset", "--hard", "HEAD~1")
	// Files must exist before checkout as on a configured installation. Retain the
	// same operator file set while the tracked base changes in the update.
	for name, data := range files {
		if name != "docker-compose.yml" {
			os.WriteFile(filepath.Join(root, name), []byte(data), 0600)
		}
	}
	// The base selection also exists in the old installation; commit an identical
	// local fixture base is not necessary for the refusal-before-checkout case.
	os.WriteFile(filepath.Join(root, "docker-compose.yml"), []byte(files["docker-compose.yml"]), 0600)
	// Keep these synthetic operator files ignored so normal local-change policy
	// remains authoritative and does not hide an unrelated dirty tracked file.
	os.WriteFile(filepath.Join(root, ".git", "info", "exclude"), []byte("docker-compose.yml\ncustom.yml\noperator.env\n"), 0600)
	_, row := topologyFixture(t)

	row.Config.Labels["com.docker.compose.project.working_dir"] = root
	row.Config.Labels["com.docker.compose.project.config_files"] = filepath.Join(root, "docker-compose.yml") + "," + filepath.Join(root, "custom.yml")
	row.Config.Labels["com.docker.compose.project.environment_file"] = filepath.Join(root, "operator.env")
	data, _ := json.Marshal(row)
	bin := t.TempDir()
	log := filepath.Join(bin, "commands.jsonl")
	metadata := filepath.Join(bin, "row.json")
	os.WriteFile(metadata, data, 0600)
	script := `#!/usr/bin/env python3
import json,os,sys
args=sys.argv[1:]
with open(os.environ['SYNTHETIC_COMMAND_LOG'],'a') as stream: stream.write(json.dumps(args)+'\n')
if args[:2]==['ps','-aq']: print('a'*64)
elif args[0]=='inspect': print(open(os.environ['SYNTHETIC_METADATA']).read())
elif args[:2]==['compose','version']: print('Docker Compose version v2.39.0')
elif 'ps' in args: print('ai_engine')
elif any(word in args for word in ['up','restart']): pass
else: sys.exit('unreviewed synthetic Docker command: '+repr(args))
`
	os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700)
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("SYNTHETIC_COMMAND_LOG", log)
	t.Setenv("SYNTHETIC_METADATA", metadata)
	withLocalAIUpdateState(t, localAIUpdateState{selectionKnown: true, existingKnown: true})
	oldProbe := queryActiveCallsForUpdate
	queryActiveCallsForUpdate = func() (int, bool, error) { return 0, true, nil }
	t.Cleanup(func() { queryActiveCallsForUpdate = oldProbe })
	updateRebuild = "none"
	updateBackupID = "bound-compose-flow"
	if err := runUpdate(); err != nil {
		t.Fatal(err)
	}
	if head, _ := gitRevParse("HEAD"); head != target {
		t.Fatal("normal update did not reach its target")
	}
	raw, err := os.ReadFile(log)
	if err != nil {
		t.Fatal(err)
	}
	saw := false
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var args []string
		json.Unmarshal([]byte(line), &args)
		if !containsString(args, "up") {
			continue
		}
		saw = true
		joined := strings.Join(args, "|")
		for _, want := range []string{"-p|synthetic-stack", "-f|" + filepath.Join(root, "docker-compose.yml") + "|-f|" + filepath.Join(root, "custom.yml"), "--env-file|" + filepath.Join(root, "operator.env")} {
			if !strings.Contains(joined, want) {
				t.Fatalf("normal update lost selector %q: %q", want, args)
			}
		}
	}
	if !saw {
		t.Fatal("normal update did not dispatch Compose up")
	}
}

func TestCheckFixRefusesTopologyBeforeRestoringFiles(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	old, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	os.Chdir(root)
	t.Cleanup(func() { os.Chdir(old) })
	os.Remove(filepath.Join(root, "custom.yml"))
	os.WriteFile(filepath.Join(root, ".env"), []byte("SYNTHETIC=current\n"), 0600)
	os.WriteFile(filepath.Join(root, ".env.bak"), []byte("SYNTHETIC=older\n"), 0600)
	if _, err := runBackupRecovery(); err == nil {
		t.Fatal("unsafe recovery accepted")
	}
	data, _ := os.ReadFile(filepath.Join(root, ".env"))
	if string(data) != "SYNTHETIC=current\n" {
		t.Fatal("refusal changed operator settings")
	}
	if _, err := os.Lstat(filepath.Join(root, ".agent")); !os.IsNotExist(err) {
		t.Fatal("refusal created recovery state")
	}
}

func TestComposeTopologyAcceptsStandardGPUSiblingsAndVerifiedRecovery(t *testing.T) {
	root, row := topologyFixture(t)
	os.WriteFile(filepath.Join(root, "operator.env"), []byte("GPU_AVAILABLE=true\n"), 0600)
	os.WriteFile(filepath.Join(root, "docker-compose.gpu.yml"), []byte("services: {}\n"), 0600)
	base := filepath.Join(root, "docker-compose.yml")
	row.Config.Labels["com.docker.compose.project.config_files"] = base
	sibling := row
	sibling.Config.Labels = map[string]string{}
	for k, v := range row.Config.Labels {
		sibling.Config.Labels[k] = v
	}
	sibling.Config.Labels["com.docker.compose.service"] = "local_ai_server"
	sibling.Config.Labels["com.docker.compose.project.config_files"] = base + "," + filepath.Join(root, "docker-compose.gpu.yml")
	topologyRows(t, row, sibling)
	b, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	args, err := b.args("up", "-d", "local_ai_server")
	if err != nil {
		t.Fatal(err)
	}
	if !containsString(args, filepath.Join(root, "docker-compose.gpu.yml")) {
		t.Fatal("GPU selection dropped")
	}
	// Admin's closed provenance removes only its own temporary image/env layer;
	// unknown .agent files remain refused by the top-level file policy.
	transient := ".agent/recreate-recovery/recreate-abcdefgh.yml"
	proof, _ := json.Marshal(map[string]any{"version": 1, "service": "ai_engine", "transient": transient, "base_files": []string{base}})
	row.Config.Labels["org.ava.recreate-recovery"] = string(proof)
	row.Config.Labels["com.docker.compose.project.config_files"] = base + "," + filepath.Join(root, transient)
	topologyRows(t, row, sibling)
	b, err = resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	for _, file := range b.files {
		if strings.Contains(file, ".agent") {
			t.Fatal("temporary recovery layer reused")
		}
	}
	row.Config.Labels["org.ava.recreate-recovery"] = strings.ReplaceAll(string(proof), "abcdefgh", "wrongxxx")
	topologyRows(t, row)
	if _, err := resolveComposeTopology(root); err == nil {
		t.Fatal("mismatched recovery provenance accepted")
	}
}

func TestComposeTopologyRefusesRuntimeWritableSelectedFile(t *testing.T) {
	root, row := topologyFixture(t)
	mount := struct {
		Type, Source, Destination string
		RW                        bool
	}{"bind", filepath.Join(root, "custom.yml"), "/synthetic/config.yml", true}
	row.Mounts = append(row.Mounts, mount)
	topologyRows(t, row)
	if _, err := resolveComposeTopology(root); err == nil {
		t.Fatal("runtime-writable operator file accepted")
	}
}

func TestComposeTopologyResolvedModelPreservesOverride(t *testing.T) {
	docker, err := exec.LookPath("docker")
	if err != nil {
		t.Skip("local Compose binary absent")
	}
	if err := exec.Command(docker, "compose", "version").Run(); err != nil {
		t.Skip("local Compose plugin absent")
	}
	root, row := topologyFixture(t)
	os.WriteFile(filepath.Join(root, "docker-compose.yml"), []byte("services:\n  ai_engine:\n    image: synthetic:no-pull\n"), 0600)
	os.WriteFile(filepath.Join(root, "custom.yml"), []byte("services:\n  ai_engine:\n    network_mode: none\n    volumes: [synthetic_state:/synthetic]\n    environment: {SYNTHETIC_MARKER: '${SYNTHETIC_MARKER}'}\nvolumes: {synthetic_state: {}}\n"), 0600)
	os.WriteFile(filepath.Join(root, "operator.env"), []byte("SYNTHETIC_MARKER=retained\n"), 0600)
	topologyRows(t, row)
	b, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	args, err := b.args("config", "--format", "json")
	if err != nil {
		t.Fatal(err)
	}
	// config is a local-only model resolution, no daemon or image operation.
	out, err := exec.Command(docker, args...).CombinedOutput()
	if err != nil {
		t.Fatalf("Compose config: %v: %s", err, out)
	}
	var model struct {
		Name     string
		Services map[string]struct {
			NetworkMode string `json:"network_mode"`
			Environment map[string]string
			Volumes     []struct{ Source, Target string }
		}
	}
	if err := json.Unmarshal(out, &model); err != nil {
		t.Fatal(err)
	}
	service := model.Services["ai_engine"]
	if model.Name != "synthetic-stack" || service.NetworkMode != "none" || service.Environment["SYNTHETIC_MARKER"] != "retained" || len(service.Volumes) != 1 || service.Volumes[0].Source != "synthetic_state" || service.Volumes[0].Target != "/synthetic" {
		t.Fatalf("resolved operator settings lost: %+v", model)
	}
}

func TestCheckFixFallbackCommandsKeepBoundSelectors(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	b, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	bin := t.TempDir()
	log := filepath.Join(bin, "commands.jsonl")
	script := `#!/usr/bin/env python3
import json,os,sys
args=sys.argv[1:]
with open(os.environ['SYNTHETIC_COMMAND_LOG'],'a') as stream: stream.write(json.dumps(args)+'\n')
if args==['compose','version']: pass
elif 'restart' in args: sys.exit(1)
elif 'up' in args and 'ai_engine' in args and 'admin_ui' in args: sys.exit(1)
elif 'up' not in args: sys.exit(2)
`
	os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700)
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("SYNTHETIC_COMMAND_LOG", log)
	if err := restartCoreServicesBound(b); err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(log)
	count := 0
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var args []string
		json.Unmarshal([]byte(line), &args)
		if len(args) == 2 {
			continue
		}
		count++
		if !containsString(args, filepath.Join(root, "custom.yml")) || !containsString(args, filepath.Join(root, "operator.env")) || !containsString(args, "synthetic-stack") {
			t.Fatalf("fallback lost topology: %q", args)
		}
	}
	if count != 5 {
		t.Fatalf("expected scoped combined up and both fallback pairs: %d", count)
	}
}

func TestBoundBuildPolicyAcceptsExactFileProjectAndEnvSelection(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	b, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	bin := t.TempDir()
	log := filepath.Join(bin, "commands.jsonl")
	script := `#!/usr/bin/env python3
import json,os,sys
args=sys.argv[1:]
with open(os.environ['SYNTHETIC_COMMAND_LOG'],'a') as stream: stream.write(json.dumps(args)+'\n')
if args==['compose','version']: print('Docker Compose version v2.39.0')
elif args[:1]==['info']: print('synthetic-daemon')
elif args==['context','show']: print('default')
elif args==['buildx','inspect','default']: print('Driver: docker\nStatus: running')
elif args==['buildx','bake','--help']: print('--allow --load')
elif args[0]=='compose' and args[-2:]==['build','--help']: print('--print')
else: sys.exit('unreviewed synthetic Docker command: '+repr(args))
`
	os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700)
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("SYNTHETIC_COMMAND_LOG", log)
	t.Setenv("DOCKER_HOST", "unix:///synthetic/not-used")
	t.Setenv("BUILDX_BUILDER", "default")
	// Execute the same embedded policy entry with its supported non-building check
	// option, proving selectors traverse the actual shell parser unchanged.
	if _, err := runComposeBuildForUpdate(b, []string{"--check"}); err != nil {
		t.Fatal(err)
	}
	expected, err := b.args("build", "--help")
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(log)
	found := false
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var args []string
		json.Unmarshal([]byte(line), &args)
		if strings.Join(args, "|") == strings.Join(expected, "|") {
			found = true
		}
	}
	if !found {
		t.Fatalf("build policy did not retain exact topology: %s", raw)
	}
}

func TestComposeTopologyRechecksSiblingSelectionBeforeDispatch(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	b, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	row.Config.Labels["com.docker.compose.project.config_files"] = filepath.Join(root, "docker-compose.yml")
	topologyRows(t, row)
	if _, err := b.args("up", "-d", "ai_engine"); err == nil {
		t.Fatal("changed running stack selection accepted")
	}
}
