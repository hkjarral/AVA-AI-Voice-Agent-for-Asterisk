package check

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestWebUpdaterStartup(t *testing.T) {
	bin := t.TempDir()
	log := filepath.Join(bin, "calls")
	script := `#!/bin/sh
printf '%s\n' "$*" >> "$PROBE_LOG"
case "$1" in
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
	if got := probeWebUpdater("updater:latest"); got.Status != StatusWarn {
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
	if got := probeWebUpdater(image); got.Status != StatusPass {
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
