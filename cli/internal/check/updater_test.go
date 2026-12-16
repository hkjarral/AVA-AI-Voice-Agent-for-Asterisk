package check

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestWebUpdaterStartup(t *testing.T) {
	bin := t.TempDir()
	setupUpdaterTarget(t, bin)
	log := filepath.Join(bin, "calls")
	script := `#!/bin/sh
printf '%s\n' "$*" >> "$PROBE_LOG"
[ "$1" != --host ] || shift 2
case "$1" in
 context) echo "$PROBE_SOCKET";;
 inspect) echo "$PROBE_INSPECT";;
 image) [ "$PROBE_IMAGE" != error ] || exit 1; [ "$PROBE_IMAGE" = missing ] || echo 'sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';;
 run) exit "$PROBE_EXIT";;
 rm) exit 0;;
 *) exit 99;;
esac
`
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	t.Setenv("PROBE_LOG", log)
	for _, tc := range []struct {
		image, exit string
		want        Status
	}{
		{"present", "0", StatusPass}, {"present", "125", StatusWarn}, {"missing", "0", StatusSkip}, {"error", "0", StatusWarn},
	} {
		t.Setenv("PROBE_IMAGE", tc.image)
		t.Setenv("PROBE_EXIT", tc.exit)
		if err := os.WriteFile(log, nil, 0600); err != nil {
			t.Fatal(err)
		}
		item := (&Runner{}).checkWebUpdater()
		if item.Status != tc.want {
			t.Fatalf("%+v: %+v", tc, item)
		}
		data, err := os.ReadFile(log)
		if err != nil {
			t.Fatal(err)
		}
		calls := string(data)
		if tc.image == "missing" || tc.image == "error" {
			if strings.Contains(calls, "run ") {
				t.Fatal(calls)
			}
			continue
		}
		for _, want := range []string{"--pull=never", "--network bridge", "--entrypoint /bin/true", "--read-only", "--cap-drop=ALL", "--security-opt no-new-privileges", "rm -f aava-doctor-updater-"} {
			if !strings.Contains(calls, want) {
				t.Fatalf("missing %s in %s", want, calls)
			}
		}
		if strings.Contains(calls, "--volume") || strings.Contains(calls, "--privileged") {
			t.Fatal(calls)
		}
	}
}

func TestWebUpdaterRejectsMutableIdentity(t *testing.T) {
	if got := probeWebUpdaterAt("unix:///not-used.sock", "updater:latest"); got.Status != StatusWarn {
		t.Fatal(got)
	}
}

// Explicit opt-in; uses only an immutable image already installed by the operator.
// A missing image, inaccessible daemon or container-start failure fails the test.
func TestWebUpdaterDockerSmoke(t *testing.T) {
	image := os.Getenv("AAVA_TEST_UPDATER_IMAGE_ID")
	if image == "" {
		t.Skip("set AAVA_TEST_UPDATER_IMAGE_ID to an installed trusted updater sha256 ID")
	}
	socket := os.Getenv("AAVA_TEST_UPDATER_SOCKET")
	if !strings.HasPrefix(socket, "unix:///") {
		t.Fatal("set AAVA_TEST_UPDATER_SOCKET to an explicit local unix socket")
	}
	path, err := filepath.EvalSymlinks(strings.TrimPrefix(socket, "unix://"))
	if err != nil {
		t.Fatal(err)
	}
	if got := probeWebUpdaterAt("unix://"+path, image); got.Status != StatusPass {
		t.Fatalf("Docker startup: %+v", got)
	}
}

func TestUpdaterProbeIsExplicitlyEnabled(t *testing.T) {
	bin := t.TempDir()
	script := `#!/bin/sh
case "$1" in
 info|version|compose) exit 0;;
 image) exit 0;;
 *) exit 1;;
esac
`
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	for _, enabled := range []bool{false, true} {
		runner := NewRunner(false, "test", "")
		runner.ProbeUpdater = enabled
		report, _ := runner.Run()
		found := false
		for _, item := range report.Items {
			if item.Name == "Web updater startup" {
				found = true
			}
		}
		if found != enabled {
			t.Fatalf("enabled=%v found=%v", enabled, found)
		}
	}
}

func setupUpdaterTarget(t *testing.T, root string) {
	t.Helper()
	t.Setenv("DOCKER_HOST", "")
	t.Setenv("DOCKER_CONTEXT", "")
	socket := filepath.Join(root, "docker.sock")
	if err := os.WriteFile(socket, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(root, "admin_ui", "backend"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	root, _ = filepath.EvalSymlinks(root)
	old, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Chdir(root); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chdir(old) })
	rows := []any{map[string]any{"Config": map[string]any{"Labels": map[string]string{"com.docker.compose.project.working_dir": root, "com.docker.compose.service": "admin_ui"}}, "Mounts": []any{map[string]string{"Source": root, "Destination": "/app/project"}, map[string]string{"Source": socket, "Destination": "/var/run/docker.sock"}}}}
	data, _ := json.Marshal(rows)
	t.Setenv("PROBE_SOCKET", "unix://"+socket)
	t.Setenv("PROBE_INSPECT", string(data))
}

func TestUpdaterRejectsUnverifiedDaemon(t *testing.T) {
	bin := t.TempDir()
	setupUpdaterTarget(t, bin)
	script := `#!/bin/sh
[ "$1" != --host ] || shift 2
case "$1" in
 context) echo "$PROBE_SOCKET";;
 inspect) echo "$PROBE_INSPECT";;
 *) exit 99;;
esac
`
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	if _, err := verifiedUpdaterDockerTarget(); err != nil {
		t.Fatal(err)
	}
	for _, endpoint := range []string{"ssh://foreign", "tcp://127.0.0.1:2375", "unix:///missing.sock"} {
		t.Setenv("DOCKER_HOST", endpoint)
		if got := (&Runner{}).checkWebUpdater(); got.Status != StatusSkip {
			t.Fatal(got)
		}
	}
	t.Setenv("DOCKER_HOST", "")
	original := os.Getenv("PROBE_INSPECT")
	for _, row := range []string{
		`[{"Config":{"Labels":{"com.docker.compose.project.working_dir":"/foreign"}}}]`,
		strings.Replace(original, "/app/project", "/foreign/project", 1),
		strings.Replace(original, "/var/run/docker.sock", "/foreign/docker.sock", 1),
	} {
		t.Setenv("PROBE_INSPECT", row)
		if got := (&Runner{}).checkWebUpdater(); got.Status != StatusSkip {
			t.Fatal(got)
		}
	}
}

func TestUpdaterPinsVerifiedTarget(t *testing.T) {
	t.Setenv("DOCKER_CONTEXT", "remote")
	t.Setenv("DOCKER_HOST", "ssh://remote")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	cmd := updaterDockerCommand(ctx, "unix:///verified.sock", "image", "ls")
	if strings.Join(cmd.Args[1:], " ") != "--host unix:///verified.sock image ls" {
		t.Fatal(cmd.Args)
	}
	for _, entry := range cmd.Env {
		if strings.HasPrefix(entry, "DOCKER_CONTEXT=") || strings.HasPrefix(entry, "DOCKER_HOST=") {
			t.Fatal(entry)
		}
	}
}
