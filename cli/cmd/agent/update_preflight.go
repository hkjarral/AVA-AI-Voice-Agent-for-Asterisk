package main

import (
	"context"
	"encoding/json"
	"fmt"
	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/updatepreflight"
	"github.com/spf13/cobra"
	"os/exec"
	"strings"
	"time"
)

var checkUpdateResources = runUpdateResourcePreflight

type resourcePreflightReport struct {
	Capacity map[string]interface{} `json:"capacity,omitempty"`
	Warnings []string               `json:"warnings"`
}

func runUpdateResourcePreflight(root string, services []string, sourceCommit, targetCommit string, preliminary bool, report *resourcePreflightReport) error {
	ctx, cancel := context.WithTimeout(context.Background(), 70*time.Second)
	defer cancel()
	code := "import sys; EMBEDDED_SOURCE=sys.stdin.read(); exec(compile(EMBEDDED_SOURCE, '<aava-update-preflight>', 'exec'))"
	args := []string{"-c", code, "--project", root, "--services", strings.Join(services, ","), "--source-commit", sourceCommit, "--target-commit", targetCommit}
	if preliminary {
		args = append(args, "--phase", "preliminary")
	}
	command := exec.CommandContext(ctx, "python3", args...)
	command.Stdin = strings.NewReader(updatepreflight.Script)
	out, err := command.Output()
	var result struct {
		OK       bool                    `json:"ok"`
		Detail   string                  `json:"detail"`
		Measured resourcePreflightReport `json:"measured"`
	}
	if json.Unmarshal(out, &result) != nil {
		return fmt.Errorf("update preflight unavailable: run this command on the Docker host with Python 3 and ordinary Docker access; no checkout or build started (%v)", err)
	}
	if err != nil || !result.OK {
		return fmt.Errorf("%s", result.Detail)
	}
	if result.Measured.Warnings == nil {
		result.Measured.Warnings = []string{}
	}
	if report != nil {
		*report = result.Measured
	}
	if report == nil {
		for _, warning := range result.Measured.Warnings {
			printUpdateInfo("WARN: %s", warning)
		}
	}
	return nil
}
func init() {
	var services, sourceCommit, targetCommit string
	var preliminary bool
	command := &cobra.Command{Use: "update-preflight", Short: "Check update build resources without changing source or images", RunE: func(cmd *cobra.Command, args []string) error {
		root, err := gitShowTopLevel()
		if err != nil {
			return err
		}
		selected := []string{}
		if services != "" {
			selected = strings.Split(services, ",")
		}
		return checkUpdateResources(root, selected, sourceCommit, targetCommit, preliminary, nil)
	}}
	command.Flags().StringVar(&services, "services", "", "Exact planned rebuild services (comma-separated)")
	command.Flags().StringVar(&sourceCommit, "source-commit", "", "Exact source commit for hop verification")
	command.Flags().StringVar(&targetCommit, "target-commit", "", "Exact target commit for hop verification")
	command.Flags().BoolVar(&preliminary, "internal-preliminary", false, "Internal base-resource check; never authorizes an update")
	_ = command.Flags().MarkHidden("internal-preliminary")
	rootCmd.AddCommand(command)
}
