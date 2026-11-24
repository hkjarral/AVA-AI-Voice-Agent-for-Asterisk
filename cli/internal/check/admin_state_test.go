package check

import (
	"os"
	"path/filepath"
	"testing"
)

func TestPrivateAdminStateConnectionCheck(t *testing.T) {
	bin := t.TempDir()
	docker := filepath.Join(bin, "docker")
	// Run the Python check in Admin as its runtime user, never in the engine.
	stub := `#!/bin/sh
if [ "$1" = inspect ] && [ "$2" = admin_ui ]; then
  echo '[{"State":{"Running":true}}]'
elif [ "$*" = "exec -u appuser admin_ui python -m services.admin_state" ]; then
  echo "${CHECK_MESSAGE}"
  exit "${CHECK_EXIT}"
else
  exit 9
fi
`
	if err := os.WriteFile(docker, []byte(stub), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	for _, tc := range []struct {
		code, message string
		want          Status
	}{{"0", "writable", StatusPass}, {"1", "unwritable", StatusFail}, {"2", "compatibility", StatusWarn},
		{"1", "No module named services.admin_state", StatusSkip}} {
		t.Setenv("CHECK_EXIT", tc.code)
		t.Setenv("CHECK_MESSAGE", tc.message)
		if got := (&Runner{}).checkAdminState(); got.Status != tc.want {
			t.Fatalf("exit %s: status %s, wanted %s", tc.code, got.Status, tc.want)
		}
	}
}
