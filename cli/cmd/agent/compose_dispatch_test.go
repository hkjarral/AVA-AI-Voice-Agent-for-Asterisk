package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/fatih/color"
	"github.com/spf13/cobra"
)

func TestBoundEnvironmentFilesChooseGPULaterValueWins(t *testing.T) {
	for _, later := range []string{"true", "false"} {
		t.Run(later, func(t *testing.T) {
			root, row := topologyFixture(t)
			gpu := filepath.Join(root, "docker-compose.gpu.yml")
			os.WriteFile(gpu, []byte("services: {}\n"), 0600)
			row.Config.Labels["com.docker.compose.project.config_files"] = filepath.Join(root, "docker-compose.yml") + "," + gpu
			for name, data := range map[string]string{"operator.env": "export GPU_AVAILABLE=\"true\" # initial value\n", "later.env": "GPU_AVAILABLE=" + later + " # later value wins\n", ".env": "GPU_AVAILABLE=true\n"} {
				os.WriteFile(filepath.Join(root, name), []byte(data), 0600)
			}
			row.Config.Labels["com.docker.compose.project.environment_file"] = filepath.Join(root, "operator.env") + "," + filepath.Join(root, "later.env")
			topologyRows(t, row)
			b, err := resolveComposeTopology(root)
			if err != nil {
				t.Fatal(err)
			}
			args, err := b.args("up", "-d", "local_ai_server")
			if err != nil {
				t.Fatal(err)
			}
			if containsString(args, gpu) != (later == "true") {
				t.Fatalf("ignored ordered envs: %q", args)
			}
			if !strings.Contains(strings.Join(args, "|"), "--env-file|"+filepath.Join(root, "operator.env")+"|--env-file|"+filepath.Join(root, "later.env")) {
				t.Fatal(args)
			}
		})
	}
}
func TestSafeNestedComposeAndEnvPathsMatchAdminPolicy(t *testing.T) {
	root, row := topologyFixture(t)
	os.Mkdir(filepath.Join(root, "reviewed"), 0700)
	for name, data := range map[string]string{"x.yml": "services: {}\n", "operator.env": "SYNTHETIC=yes\n"} {
		os.WriteFile(filepath.Join(root, "reviewed", name), []byte(data), 0600)
	}
	row.Config.Labels["com.docker.compose.project.config_files"] = filepath.Join(root, "docker-compose.yml") + "," + filepath.Join(root, "reviewed", "x.yml")
	row.Config.Labels["com.docker.compose.project.environment_file"] = filepath.Join(root, "reviewed", "operator.env")
	topologyRows(t, row)
	b, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := b.args("up", "-d", "ai_engine"); err != nil {
		t.Fatal(err)
	}
	os.Rename(filepath.Join(root, "reviewed"), filepath.Join(root, "original"))
	os.Symlink(filepath.Join(root, "original"), filepath.Join(root, "reviewed"))
	if _, err := b.args("up", "-d", "ai_engine"); err == nil {
		t.Fatal("nested symlink accepted")
	}
}
func TestComposeRefusalProvidesSafeConcreteInspection(t *testing.T) {
	s := composeRefusal("missing evidence").Error()
	if !strings.Contains(s, "docker ps -a") || !strings.Contains(s, "com.docker.compose.project.config_files") || strings.Contains(s, "use this installation's original Compose command") {
		t.Fatal(s)
	}
}
func TestHiddenComposeArgsRegisteredEntryDispatch(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	var out bytes.Buffer
	oldOut, oldErr := rootCmd.OutOrStdout(), rootCmd.ErrOrStderr()
	rootCmd.SetOut(&out)
	rootCmd.SetErr(&out)
	rootCmd.SetArgs([]string{"update-compose-args", "--project-root", root})
	t.Cleanup(func() { rootCmd.SetOut(oldOut); rootCmd.SetErr(oldErr); rootCmd.SetArgs(nil) })
	if err := rootCmd.Execute(); err != nil {
		t.Fatal(err)
	}
	var args []string
	if err := json.Unmarshal(out.Bytes(), &args); err != nil {
		t.Fatalf("not one JSON array: %q", out.String())
	}
	if !containsString(args, "synthetic-stack") || !containsString(args, filepath.Join(root, "custom.yml")) || !containsString(args, filepath.Join(root, "operator.env")) {
		t.Fatal(args)
	}
}

type setupRoundTrip func(*http.Request) (*http.Response, error)

func (f setupRoundTrip) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestRegisteredSetupFlowBindsDispatchAndRefusesUnusedEnvBeforeSave(t *testing.T) {
	for _, mode := range []struct{ customEnv, noDocker bool }{{false, false}, {true, false}, {false, true}} {
		t.Run(fmt.Sprint(mode), func(t *testing.T) {
			customEnv, noDocker := mode.customEnv, mode.noDocker
			root, row := topologyFixture(t)
			oldWD, _ := os.Getwd()
			os.Chdir(root)
			t.Cleanup(func() { os.Chdir(oldWD) })
			initial := "ASTERISK_HOST=127.0.0.1\nASTERISK_ARI_USERNAME=synthetic\nASTERISK_ARI_PASSWORD=synthetic-only\nAUDIO_TRANSPORT=externalmedia\n"
			os.WriteFile(filepath.Join(root, ".env"), []byte(initial), 0600)
			if !customEnv {
				row.Config.Labels["com.docker.compose.project.environment_file"] = filepath.Join(root, ".env")
			}
			os.Mkdir(filepath.Join(root, "config"), 0700)
			yaml := "active_pipeline: local_all\ndefault_provider: null\npipelines:\n  local_all: {stt: local_stt, llm: local_llm, tts: local_tts}\nasterisk: {app_name: synthetic-app}\n"
			os.WriteFile(filepath.Join(root, "config", "ai-agent.yaml"), []byte(yaml), 0600)
			os.WriteFile(filepath.Join(root, "config", "ai-agent.example.yaml"), []byte(yaml), 0600)
			topologyRows(t, row)
			bin := t.TempDir()
			log := filepath.Join(bin, "commands.jsonl")
			script := `#!/usr/bin/env python3
import json,os,sys
args=sys.argv[1:]
with open(os.environ['SYNTHETIC_COMMAND_LOG'],'a') as stream:stream.write(json.dumps(args)+'\n')
if args==['info']:
 if os.environ.get('SYNTHETIC_DOCKER_UNAVAILABLE')=='yes':sys.exit(1)
elif 'ps' in args:print('ai_engine\nlocal_ai_server')
elif any(x in args for x in ['build','up']):pass
else:sys.exit('unreviewed synthetic command')
`
			os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700)
			t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
			t.Setenv("SYNTHETIC_COMMAND_LOG", log)
			if noDocker {
				t.Setenv("SYNTHETIC_DOCKER_UNAVAILABLE", "yes")
			}
			oldBuild := runComposeBuildForUpdate
			runComposeBuildForUpdate = func(b *composeTopology, targets []string) (string, error) {
				args, err := b.args(append([]string{"build"}, targets...)...)
				if err != nil {
					return "", err
				}
				return runCmd("docker", args...)
			}
			t.Cleanup(func() { runComposeBuildForUpdate = oldBuild })
			oldTransport := http.DefaultTransport
			http.DefaultTransport = setupRoundTrip(func(r *http.Request) (*http.Response, error) {
				if r.URL.String() != "http://127.0.0.1:8088/ari/asterisk/info" {
					return nil, fmt.Errorf("unreviewed synthetic HTTP target")
				}
				return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader("{}")), Header: make(http.Header)}, nil
			})
			t.Cleanup(func() { http.DefaultTransport = oldTransport })
			inReader, inWriter, _ := os.Pipe()
			outReader, outWriter, _ := os.Pipe()
			oldIn, oldOut := os.Stdin, os.Stdout
			os.Stdin, os.Stdout = inReader, outWriter
			oldColorOut := color.Output
			color.Output = outWriter
			oldCheck := checkCmd.RunE
			checkCmd.RunE = func(*cobra.Command, []string) error { return nil }
			t.Cleanup(func() {
				checkCmd.RunE = oldCheck
				color.Output = oldColorOut
				os.Stdin, os.Stdout = oldIn, oldOut
				inReader.Close()
				inWriter.Close()
				outReader.Close()
				outWriter.Close()
				rootCmd.SetArgs(nil)
			})
			steps := []struct{ prompt, answer string }{{"Choice [", "\n"}, {"Asterisk Host [", "\n"}, {"ARI Username [", "synthetic-next\n"}, {"ARI Password [", "\n"}, {"Choice [", "\n"}, {"Apply changes?", "y\n"}}
			if !customEnv {
				steps = append(steps, struct{ prompt, answer string }{"Rebuild ai_engine container?", "y\n"})
			}
			done := make(chan int, 1)
			go func() {
				next := 0
				pending := ""
				buf := make([]byte, 4096)
				for {
					n, err := outReader.Read(buf)
					pending += string(buf[:n])
					if next < len(steps) && strings.Contains(pending, steps[next].prompt) {
						inWriter.Write([]byte(steps[next].answer))
						next++
						pending = ""
					}
					if err != nil {
						done <- next
						return
					}
				}
			}()
			timer := time.AfterFunc(8*time.Second, func() { inWriter.Close() })
			defer timer.Stop()
			rootCmd.SetArgs([]string{"setup"})
			err := rootCmd.Execute()
			outWriter.Close()
			os.Stdout = oldOut
			observed := <-done
			if observed != len(steps) {
				t.Fatalf("wizard prompt flow stopped at %d/%d: %v", observed, len(steps), err)
			}
			data, _ := os.ReadFile(filepath.Join(root, ".env"))
			if customEnv {
				if err == nil || !strings.Contains(err.Error(), "Setup edits only") || string(data) != initial {
					t.Fatalf("incompatible env saved: %v", err)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if !strings.Contains(string(data), "ASTERISK_ARI_USERNAME=synthetic-next") {
				t.Fatal("setup did not save authorized change")
			}
			raw, _ := os.ReadFile(log)
			seen := 0
			for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
				var args []string
				json.Unmarshal([]byte(line), &args)
				if !containsString(args, "build") && !containsString(args, "up") {
					continue
				}
				seen++
				if !containsString(args, "synthetic-stack") || !containsString(args, filepath.Join(root, "custom.yml")) || !containsString(args, filepath.Join(root, ".env")) {
					t.Fatalf("setup lost selectors: %q", args)
				}
			}
			wanted := 3
			if noDocker {
				wanted = 0
			}
			if seen != wanted {
				t.Fatalf("wrong scoped build/up count: got%d want%d", seen, wanted)
			}
		})
	}
}

func TestRetryRuntimeObservesExactBoundProjectAndMissingEngineRefuses(t *testing.T) {
	root, row := topologyFixture(t)
	topologyRows(t, row)
	bin := t.TempDir()
	log := filepath.Join(bin, "commands.jsonl")
	id := strings.Repeat("1", 64)
	image := "sha256:" + strings.Repeat("2", 64)
	script := `#!/usr/bin/env python3
import json,os,sys
args=sys.argv[1:]
with open(os.environ['SYNTHETIC_COMMAND_LOG'],'a') as stream:stream.write(json.dumps(args)+'\n')
if 'ps' in args:
 if '--services' in args:print('ai_engine' if os.environ['SYNTHETIC_ENGINE_PRESENT']=='yes' else '')
 else:print('` + id + `')
elif args[0]=='inspect':print('` + image + ` true healthy')
else:sys.exit('unreviewed synthetic command')
`
	os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700)
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("SYNTHETIC_COMMAND_LOG", log)
	t.Setenv("SYNTHETIC_ENGINE_PRESENT", "yes")
	expected := map[string]*retryRuntimeService{"ai_engine": {Container: id, Image: image, Health: "healthy"}}
	if err := verifyRetryRuntime(root, expected); err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(log)
	count := 0
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var args []string
		json.Unmarshal([]byte(line), &args)
		if !containsString(args, "ps") {
			continue
		}
		count++
		for _, selector := range []string{"synthetic-stack", filepath.Join(root, "custom.yml"), filepath.Join(root, "operator.env")} {
			if !containsString(args, selector) {
				t.Fatalf("unbound retry observation: %q", args)
			}
		}
	}
	if count != 2 {
		t.Fatal(count)
	}
	t.Setenv("SYNTHETIC_ENGINE_PRESENT", "no")
	if err := verifyRetryRuntime(root, expected); err == nil {
		t.Fatal("missing engine skipped runtime guard")
	}
}

func TestNestedPolicyRefusesAllVoiceWritableRoots(t *testing.T) {
	for _, name := range []string{"data", "models", "asterisk_media", "secrets", "logs", "config", "src", "scripts", ".agent"} {
		t.Run(name, func(t *testing.T) {
			root, row := topologyFixture(t)
			os.Mkdir(filepath.Join(root, name), 0700)
			path := filepath.Join(root, name, "selected.yml")
			os.WriteFile(path, []byte("services: {}\n"), 0600)
			row.Config.Labels["com.docker.compose.project.config_files"] = path
			topologyRows(t, row)
			if _, err := resolveComposeTopology(root); err == nil {
				t.Fatal("writable tree accepted")
			}
		})
	}
}

func TestUnverifiedGPUExpansionRefusesInsteadOfDroppingGPU(t *testing.T) {
	root, row := topologyFixture(t)
	os.WriteFile(filepath.Join(root, "operator.env"), []byte("GPU_AVAILABLE=${SYNTHETIC_GPU:-true}\n"), 0600)
	os.WriteFile(filepath.Join(root, "docker-compose.gpu.yml"), []byte("services: {}\n"), 0600)
	row.Config.Labels["com.docker.compose.project.config_files"] = filepath.Join(root, "docker-compose.yml") + "," + filepath.Join(root, "docker-compose.gpu.yml")
	topologyRows(t, row)
	if _, err := resolveComposeTopology(root); err == nil {
		t.Fatal("unverified expansion silently dropped GPU")
	}
}

func TestWizardHostHintPreservesQuotedInstallationSelectors(t *testing.T) {
	parent, row := topologyFixture(t)
	root := filepath.Join(parent, "installation's folder")
	os.Mkdir(root, 0700)
	for _, name := range []string{"docker-compose.yml", "custom.yml", "operator.env"} {
		data, _ := os.ReadFile(filepath.Join(parent, name))
		os.WriteFile(filepath.Join(root, name), data, 0600)
	}
	for key, value := range row.Config.Labels {
		row.Config.Labels[key] = strings.ReplaceAll(value, parent, root)
	}
	topologyRows(t, row)
	bound, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	command := bound.hostCommand("config", "--format", "json")
	if command == composeInspectionCommand {
		return
	} // Container socket context is deliberately not guessed.
	bin := t.TempDir()
	os.WriteFile(filepath.Join(bin, "docker"), []byte("#!/usr/bin/env python3\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n"), 0700)
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	raw, err := exec.Command("sh", "-c", command).CombinedOutput()
	if err != nil {
		t.Fatalf("quoted hint: %v %s", err, raw)
	}
	var args []string
	if err := json.Unmarshal(raw, &args); err != nil {
		t.Fatal(err)
	}
	want, err := bound.args("config", "--format", "json")
	if err != nil {
		t.Fatal(err)
	}
	if strings.Join(args, "|") != strings.Join(want, "|") {
		t.Fatalf("hint changed selected model: %q != %q", args, want)
	}
}
