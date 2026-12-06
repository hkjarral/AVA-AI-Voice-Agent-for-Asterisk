package main

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/optionalpackage"
)

var runOptionalCapture = func(root string, args []string) error {
	directory, err := os.MkdirTemp("", "ava-optional-capture-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(directory)
	for _, name := range []string{"optional_capture.py", "optional_rollback.py"} {
		data, err := optionalpackage.Helpers.ReadFile(name)
		if err != nil {
			return err
		}
		if err := os.WriteFile(filepath.Join(directory, name), data, 0600); err != nil {
			return err
		}
	}
	selected, err := json.Marshal(args)
	if err != nil {
		return err
	}
	command := exec.Command("python3", filepath.Join(directory, "optional_capture.py"), "--root", root, "--compose-args-json", string(selected))
	command.Dir = root
	if err := command.Run(); err != nil {
		return fmt.Errorf("could not retain the preceding optional-service definition; update stopped before checkout")
	}
	return nil
}

func captureOptionalBeforeCheckout(ctx *updateContext) error {
	if err := ctx.bindCompose(); err != nil {
		return err
	}
	args, err := composeArgsForUpdate(ctx.compose)
	if err != nil {
		return err
	}
	return runOptionalCapture(ctx.repoRoot, args)
}
