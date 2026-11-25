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

func TestEnginePairingCheckUsesFixedAdminProbeAndHandlesOlderImages(t *testing.T) {
	bin := t.TempDir()
	script := "#!/bin/sh\nif [ \"$1\" = inspect ]; then echo '[{\"State\":{\"Running\":true}}]'; exit 0; fi\n[ \"$*\" = 'exec -u appuser admin_ui python -m services.pairing_checks' ] || exit 9\necho \"$MESSAGE\"; exit \"$CODE\"\n"
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	for _, tc := range []struct {
		code, msg string
		status    Status
	}{
		{"0", "Engine paired.", StatusPass}, {"2", "Engine not paired. Re-pair engine.", StatusWarn},
		{"1", "Unsafe trust mounts.", StatusFail}, {"1", "No module named services.pairing_checks", StatusSkip},
	} {
		t.Setenv("MESSAGE", tc.msg)
		t.Setenv("CODE", tc.code)
		if got := (&Runner{}).checkEnginePairing(); got.Status != tc.status {
			t.Fatalf("exit %s gave %v", tc.code, got)
		}
	}
}

func TestKnowledgeImportReadinessIsAdvisoryDuringUpgrades(t *testing.T) {
	bin := t.TempDir()
	script := "#!/bin/sh\nif [ \"$1\" = inspect ]; then echo '[{\"State\":{\"Running\":true}}]'; exit 0; fi\n[ \"$*\" = 'exec -u appuser admin_ui python -m services.knowledge_import_check' ] || exit 9\necho \"$MESSAGE\"; exit \"$CODE\"\n"
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	for _, tc := range []struct {
		code, msg string
		want      Status
	}{
		{"0", "Ready", StatusPass}, {"2", "Use New note", StatusWarn},
		{"1", "No module named services.knowledge_import_check", StatusSkip}, {"1", "runtime unavailable", StatusWarn},
	} {
		t.Setenv("MESSAGE", tc.msg)
		t.Setenv("CODE", tc.code)
		if got := (&Runner{}).checkKnowledgeImport(); got.Status != tc.want {
			t.Fatalf("exit %s: got %+v", tc.code, got)
		}
	}
}
