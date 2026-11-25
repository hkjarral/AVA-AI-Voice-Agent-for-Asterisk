package main

import (
	"context"
	"encoding/json"
	"fmt"
	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/updatepreflight"
	"github.com/spf13/cobra"
	"os/exec"
	"strconv"
	"strings"
	"time"
)

var checkUpdateResources = runUpdateResourcePreflight

func runUpdateResourcePreflight(root string, services []string) error {
	ctx, cancel := context.WithTimeout(context.Background(), 70*time.Second)
	defer cancel()
	code := "EMBEDDED_SOURCE=" + strconv.Quote(updatepreflight.Script) + "\n" + updatepreflight.Script
	out, err := exec.CommandContext(ctx, "python3", "-c", code, "--project", root, "--services", strings.Join(services, ",")).Output()
	var result struct {
		OK     bool   `json:"ok"`
		Detail string `json:"detail"`
	}
	if json.Unmarshal(out, &result) != nil {
		return fmt.Errorf("update preflight unavailable: run this command on the Docker host with Python 3 and ordinary Docker access; no checkout or build started (%v)", err)
	}
	if err != nil || !result.OK {
		return fmt.Errorf("%s", result.Detail)
	}
	return nil
}
func init() {
	var services string
	command := &cobra.Command{Use: "update-preflight", Short: "Check update build resources without changing source or images", RunE: func(cmd *cobra.Command, args []string) error {
		root, err := gitShowTopLevel()
		if err != nil {
			return err
		}
		selected := []string{}
		if services != "" {
			selected = strings.Split(services, ",")
		}
		return checkUpdateResources(root, selected)
	}}
	command.Flags().StringVar(&services, "services", "", "Exact planned rebuild services (comma-separated)")
	rootCmd.AddCommand(command)
}
