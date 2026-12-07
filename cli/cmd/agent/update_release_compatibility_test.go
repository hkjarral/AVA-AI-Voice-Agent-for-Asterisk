package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestLegacyReleaseComposeDoesNotRequirePairingVolumes(t *testing.T) {
	// A 7.x release has no optional-package trust mounts. Keep this fixture
	// independent of the current 8.x Compose topology.
	contents := []byte("services:\n  ai_engine:\n    image: fixture/engine:7\n")
	features, err := pairingFeatures(string(contents))
	if err != nil || features != 0 {
		t.Fatalf("legacy Compose must not require trust volumes: %d %v", features, err)
	}
	previous := readComposeForPairingUpdate
	previousInclude := updateIncludeUI
	t.Cleanup(func() {
		readComposeForPairingUpdate = previous
		updateIncludeUI = previousInclude
	})
	reads := 0
	readComposeForPairingUpdate = func(_ string, revision string) (string, error) {
		reads++
		if revision != "2222222222222222222222222222222222222222" {
			t.Fatal("a target without trust mounts must not require a previous trust identity")
		}
		return string(contents), nil
	}
	transition, err := detectPairingTransition("", "1111111111111111111111111111111111111111", "2222222222222222222222222222222222222222")
	if err != nil || transition || reads != 1 {
		t.Fatalf("legacy target must skip signing transition: %v %v reads=%d", transition, err, reads)
	}
	updateIncludeUI = false
	ctx := &updateContext{pairingTransition: transition}
	if ctx.includesAdmin() {
		t.Fatal("legacy Compose must not force an Admin rebuild for signing")
	}
}

func TestPairingComposeReadSupportsLegacyGit(t *testing.T) {
	root := t.TempDir()
	bin := t.TempDir()
	git := `#!/bin/sh
for arg do [ "$arg" != -C ] || exit 99; done
[ "$PWD" = "$EXPECTED_ROOT" ] || exit 98
[ "$1" = show ] || exit 97
[ "$2" = 1111111111111111111111111111111111111111:docker-compose.yml ] || exit 96
printf 'services: {}\n'
`
	if err := os.WriteFile(filepath.Join(bin, "git"), []byte(git), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("EXPECTED_ROOT", root)
	text, err := readComposeForPairingUpdate(root, "1111111111111111111111111111111111111111")
	if err != nil || text != "services: {}" {
		t.Fatalf("legacy Git compose read: %q %v", text, err)
	}
}
