package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestResourceRefusalPrecedesBackupsAndCheckout(t *testing.T) {
	root, base, _ := initRecoveryUpdateRepo(t)
	seen := 0
	checkUpdateResources = func(_ string, services []string) error {
		seen++
		if len(services) > 0 {
			return errors.New("available 1 GiB; required 8 GiB")
		}
		return nil
	}
	err := runUpdate()
	if err == nil || !strings.Contains(err.Error(), "required 8 GiB") {
		t.Fatalf("expected exact-set refusal: %v", err)
	}
	if seen != 2 {
		t.Fatalf("expected bootstrap and exact checks; got %d", seen)
	}
	if head, _ := gitRevParse("HEAD"); head != base {
		t.Fatal("preflight changed checkout")
	}
	if _, err := os.Stat(filepath.Join(root, ".agent", "update-backups")); !os.IsNotExist(err) {
		t.Fatal("preflight created backup state")
	}
}
func TestCheapResourceRefusalPrecedesUpdateState(t *testing.T) {
	root, base, _ := initRecoveryUpdateRepo(t)
	checkUpdateResources = func(string, []string) error { return errors.New("unknown Docker host resources") }
	if err := runUpdate(); err == nil {
		t.Fatal("expected refusal")
	}
	if head, _ := gitRevParse("HEAD"); head != base {
		t.Fatal("checkout changed")
	}
	if _, err := os.Stat(filepath.Join(root, ".agent")); !os.IsNotExist(err) {
		t.Fatal("preflight created updater state")
	}
}
