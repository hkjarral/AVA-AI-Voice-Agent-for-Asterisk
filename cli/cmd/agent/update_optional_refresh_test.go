package main

import (
	"os"
	"path/filepath"
	"testing"
)

// D133: the final refresh runs the helper and a failing helper never fails the update.
func TestRefreshInstalledOptionalServicesIsNonBlocking(t *testing.T) {
	root := t.TempDir()
	os.MkdirAll(filepath.Join(root, "scripts"), 0700)
	marker := filepath.Join(root, "refreshed")
	script := "#!/bin/sh\ntouch " + marker + "\nexit 1\n"
	if err := os.WriteFile(filepath.Join(root, "scripts", "optional-refresh.sh"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	refreshInstalledOptionalServices(root) // must not panic or exit
	if _, err := os.Stat(marker); err != nil {
		t.Fatal("refresh helper did not run")
	}
}

func TestRefreshWithoutHelperDoesNothing(t *testing.T) {
	refreshInstalledOptionalServices(t.TempDir())
}
