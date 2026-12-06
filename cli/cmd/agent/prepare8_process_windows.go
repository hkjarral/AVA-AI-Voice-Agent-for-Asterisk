//go:build windows

package main

import (
	"os"
	"os/exec"
)

func configurePreparationProcess(command *exec.Cmd) func() {
	stop := func() {
		if command.Process != nil {
			_ = command.Process.Kill()
		}
	}
	return stop
}

func inheritedPreparationControl() *os.File { return nil }
