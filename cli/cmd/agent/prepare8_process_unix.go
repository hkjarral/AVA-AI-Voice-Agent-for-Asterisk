//go:build !windows

package main

import (
	"os"
	"os/exec"
	"syscall"
)

func configurePreparationProcess(command *exec.Cmd) func() {
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	stop := func() {
		if command.Process != nil {
			_ = syscall.Kill(-command.Process.Pid, syscall.SIGKILL)
		}
	}
	command.Cancel = func() error { stop(); return nil }
	return stop
}

// The existing runner holds FD201's control lease through the CLI invocation.
// Duplicate that open-file description instead of reacquiring its own lock.
func inheritedPreparationControl() *os.File {
	fd, err := syscall.Dup(201)
	if err != nil {
		return nil
	}
	return os.NewFile(uintptr(fd), "inherited-update-control")
}
