package main

import (
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func TestOptionalCaptureUsesBoundPreCheckoutSelectionAndPropagatesRefusal(t *testing.T) {
	root := t.TempDir()
	source := filepath.Join(root, "docker-compose.yml")
	if err := os.WriteFile(source, []byte("preceding definition"), 0600); err != nil {
		t.Fatal(err)
	}
	oldResolve, oldArgs, oldRun := resolveComposeForUpdate, composeArgsForUpdate, runOptionalCapture
	t.Cleanup(func() {
		resolveComposeForUpdate, composeArgsForUpdate, runOptionalCapture = oldResolve, oldArgs, oldRun
	})
	expected := []string{"compose", "-p", "synthetic", "-f", source}
	composeArgsForUpdate = func(_ *composeTopology, args ...string) ([]string, error) { return expected, nil }
	called := false
	refusal := errors.New("capture refused")
	runOptionalCapture = func(gotRoot string, args []string) error {
		called = true
		if gotRoot != root || !reflect.DeepEqual(args, expected) {
			t.Fatal("capture lost bound installation identity")
		}
		current, err := os.ReadFile(source)
		if err != nil || string(current) != "preceding definition" {
			t.Fatal("preceding checkout replaced before capture")
		}
		return refusal
	}
	ctx := &updateContext{repoRoot: root, compose: &composeTopology{root: root}}
	if err := captureOptionalBeforeCheckout(ctx); !errors.Is(err, refusal) {
		t.Fatalf("refusal lost: %v", err)
	}
	if !called {
		t.Fatal("capture did not run")
	}
	current, _ := os.ReadFile(source)
	if string(current) != "preceding definition" {
		t.Fatal("refusal mutated checkout")
	}
}

func TestOptionalCaptureHookPrecedesCheckoutAndCoreNeverRemovesOptionalOrphans(t *testing.T) {
	data, err := os.ReadFile("update.go")
	if err != nil {
		t.Fatal(err)
	}
	text := string(data)
	capture := strings.Index(text, "captureOptionalBeforeCheckout(ctx)")
	pending := strings.Index(text, "if err := savePendingDockerActions(ctx)")
	checkout := strings.Index(text, "if err := gitCheckout(updateRef)")
	if capture < 0 || pending < capture || checkout < pending {
		t.Fatal("capture must run before journal and checkout")
	}
	if strings.Contains(text, "\"--remove-orphans\"") {
		t.Fatal("Core reconciliation would delete retained legacy services")
	}
}

func TestRunUpdateCaptureRefusalKeepsCheckoutAndRuntimeUnchanged(t *testing.T) {
	root, base, _ := initRecoveryUpdateRepo(t)
	commands := withDockerActionState(t, "ai_engine\nava_bot\nava_agent\n", map[string]bool{"ava_bot": true, "ava_agent": true})
	previous := runOptionalCapture
	t.Cleanup(func() { runOptionalCapture = previous })
	runOptionalCapture = func(string, []string) error { return errors.New("synthetic capture refusal") }
	if err := runUpdate(); err == nil || !strings.Contains(err.Error(), "synthetic capture refusal") {
		t.Fatalf("unexpected result: %v", err)
	}
	if head, _ := gitRevParse("HEAD"); head != base {
		t.Fatal("refusal advanced checkout")
	}
	if pending, _ := readPendingDockerActions(root); pending != nil {
		t.Fatal("refusal started update journal")
	}
	for _, command := range *commands {
		if strings.Contains(command, " compose up ") || strings.Contains(command, " stop ") || strings.Contains(command, "remove-orphans") {
			t.Fatalf("refusal changed optional runtime: %s", command)
		}
	}
}
