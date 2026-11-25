package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func cloneTopologyRow(row composeContainer, service string) composeContainer {
	clone := row
	clone.Config.Labels = map[string]string{}
	for key, value := range row.Config.Labels {
		clone.Config.Labels[key] = value
	}
	clone.Config.Labels["com.docker.compose.service"] = service
	return clone
}

func TestDefaultEnvironmentPinSurvivesMixedRecreationInEitherOrder(t *testing.T) {
	for _, translated := range []bool{false, true} {
		t.Run(map[bool]string{false: "host", true: "updater-mount"}[translated], func(t *testing.T) {
			root, old := topologyFixture(t)
			os.WriteFile(filepath.Join(root, ".env"), []byte("SYNTHETIC_ONLY=true\n"), 0600)
			delete(old.Config.Labels, "com.docker.compose.project.environment_file")
			host := root
			if translated {
				host = "/synthetic/host/install"
				for key, value := range old.Config.Labels {
					old.Config.Labels[key] = strings.ReplaceAll(value, root, host)
				}
				composeLocalHostRoot = func(string) (string, error) { return host, nil }
			}
			fresh := cloneTopologyRow(old, "admin_ui")
			fresh.Config.Labels["com.docker.compose.project.environment_file"] = filepath.Join(host, ".env")
			topologyRows(t, old, cloneTopologyRow(old, "ari-fixture"))
			bound, err := resolveComposeTopology(root)
			if err != nil {
				t.Fatal(err)
			}
			pin, err := bound.args()
			if err != nil {
				t.Fatal(err)
			}
			if len(bound.envFiles) != 1 || bound.envFiles[0] != filepath.Join(root, ".env") {
				t.Fatalf("default not typed/pinned locally: %q", bound.envFiles)
			}
			// Genuine registered read entry returns the same pinned argument prefix.
			var output bytes.Buffer
			priorOut, priorErr := rootCmd.OutOrStdout(), rootCmd.ErrOrStderr()
			rootCmd.SetOut(&output)
			rootCmd.SetErr(&output)
			rootCmd.SetArgs([]string{"update-compose-args", "--project-root", root})
			t.Cleanup(func() { rootCmd.SetOut(priorOut); rootCmd.SetErr(priorErr); rootCmd.SetArgs(nil) })
			if err := rootCmd.Execute(); err != nil {
				t.Fatal(err)
			}
			var exported []string
			if err := json.Unmarshal(output.Bytes(), &exported); err != nil {
				t.Fatal(err)
			}
			if strings.Join(exported, "|") != strings.Join(pin, "|") {
				t.Fatal("hidden helper changed default selection")
			}
			ctx := &updateContext{repoRoot: root, compose: bound}
			savedRun := runDockerCommandForUpdate
			runDockerCommandForUpdate = func(name string, args ...string) (string, error) {
				want := append(append([]string{}, pin...), "ps", "--services")
				if name != "docker" || strings.Join(args, "|") != strings.Join(want, "|") {
					t.Fatalf("CLI dispatch lost pin: %q", args)
				}
				return "ai_engine", nil
			}
			t.Cleanup(func() { runDockerCommandForUpdate = savedRun })
			for _, rows := range [][]composeContainer{{old, fresh}, {fresh, old}, {fresh, cloneTopologyRow(fresh, "ai_engine")}, {old, cloneTopologyRow(old, "ari-fixture")}} {
				topologyRows(t, rows...)
				args, err := bound.args()
				if err != nil {
					t.Fatal(err)
				}
				if strings.Join(args, "|") != strings.Join(pin, "|") {
					t.Fatalf("recreation drift: %q vs %q", args, pin)
				}
				if _, err := ctx.composeCommand("ps", "--services"); err != nil {
					t.Fatal(err)
				}
			}
			os.WriteFile(filepath.Join(root, ".env"), []byte("SYNTHETIC_ONLY=changed\n"), 0600)
			if _, err := bound.args("up", "-d", "ai_engine"); err == nil {
				t.Fatal("default environment changed without refusing dispatch")
			}
		})
	}
}

func TestMixedDefaultEnvironmentStillRefusesUnsafeOrDifferentSelections(t *testing.T) {
	for _, which := range []string{"missing", "symlink", "directory", "world-writable", "custom", "multiple", "duplicate", "foreign"} {
		t.Run(which, func(t *testing.T) {
			root, old := topologyFixture(t)
			env := filepath.Join(root, ".env")
			os.WriteFile(env, []byte("SYNTHETIC=true\n"), 0600)
			delete(old.Config.Labels, "com.docker.compose.project.environment_file")
			fresh := cloneTopologyRow(old, "admin_ui")
			fresh.Config.Labels["com.docker.compose.project.environment_file"] = env
			switch which {
			case "missing":
				os.Remove(env)
			case "symlink":
				os.Remove(env)
				os.Symlink(filepath.Join(root, "operator.env"), env)
			case "directory":
				os.Remove(env)
				os.Mkdir(env, 0700)
			case "world-writable":
				os.Chmod(env, 0666)
			case "custom":
				fresh.Config.Labels["com.docker.compose.project.environment_file"] = filepath.Join(root, "operator.env")
			case "multiple":
				fresh.Config.Labels["com.docker.compose.project.environment_file"] = env + "," + filepath.Join(root, "operator.env")
			case "duplicate":
				fresh.Config.Labels["com.docker.compose.project.environment_file"] = env + "," + env
			case "foreign":
				fresh.Config.Labels["com.docker.compose.project.working_dir"] = "/foreign/install"
			}
			topologyRows(t, old, fresh)
			if _, err := resolveComposeTopology(root); err == nil {
				t.Fatalf("unsafe default accepted: %s", which)
			}
		})
	}
}

func TestAllUnlabelledStackWithoutDotenvKeepsVerifiedAbsence(t *testing.T) {
	root, row := topologyFixture(t)
	delete(row.Config.Labels, "com.docker.compose.project.environment_file")
	topologyRows(t, row, cloneTopologyRow(row, "admin_ui"))
	bound, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	args, err := bound.args()
	if err != nil {
		t.Fatal(err)
	}
	if len(bound.envFiles) != 0 || containsString(args, "--env-file") {
		t.Fatalf("invented nonexistent .env: %q", args)
	}
	os.WriteFile(filepath.Join(root, ".env"), []byte("SYNTHETIC=new\n"), 0600)
	if _, err := bound.args("up", "-d", "ai_engine"); err == nil {
		t.Fatal("new implicit environment did not invalidate absence pin")
	}
}
