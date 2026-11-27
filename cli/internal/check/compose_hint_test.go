package check

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestMissingServiceGuidanceNeverInventsDefaultComposeStart(t *testing.T) {
	bin := t.TempDir()
	os.WriteFile(filepath.Join(bin, "docker"), []byte("#!/bin/sh\nexit 1\n"), 0700)
	t.Setenv("PATH", bin)
	runner := NewRunner(false, "synthetic", "synthetic")
	for _, optional := range []bool{false, true} {
		var item Item
		if optional {
			_, item = runner.inspectOptionalContainer("synthetic")
		} else {
			_, item = runner.inspectContainer("synthetic")
		}
		if !strings.Contains(item.Remediation, "docker ps -a") || strings.Contains(item.Remediation, "compose -p") {
			t.Fatal(item.Remediation)
		}
	}
}
