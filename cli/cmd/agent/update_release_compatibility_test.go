package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestLegacyReleaseComposeDoesNotRequirePairingVolumes(t *testing.T) {
	contents, err := os.ReadFile(filepath.Join("..", "..", "..", "docker-compose.yml"))
	if err != nil {
		t.Fatal(err)
	}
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
