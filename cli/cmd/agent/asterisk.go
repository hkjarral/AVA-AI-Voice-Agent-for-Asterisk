package main

import (
	"os/exec"

	"github.com/spf13/cobra"
)

func newAsteriskCommand() *cobra.Command {
	group := &cobra.Command{Use: "asterisk", Short: "Inspect and manage AVA's Asterisk setup"}
	for _, action := range []string{"status", "setup", "undo"} {
		command := &cobra.Command{Use: action, Args: cobra.NoArgs}
		var yes, removeExtension bool
		var testExtension, agent string
		if action == "setup" {
			command.Flags().StringVar(&testExtension, "test-extension", "", "Internal number to check and route")
			command.Flags().StringVar(&agent, "agent", "", "Active agent slug for the test extension")
			command.Flags().BoolVar(&removeExtension, "remove-test-extension", false, "Remove the reviewed managed test extension")
			command.MarkFlagsRequiredTogether("test-extension", "agent")
			command.MarkFlagsMutuallyExclusive("test-extension", "remove-test-extension")
		}
		if action != "status" {
			command.Flags().BoolVar(&yes, "yes", false, "Confirm the displayed managed changes")
		}
		command.RunE = func(cmd *cobra.Command, _ []string) error {
			args := []string{"exec", "-i", "-u", "appuser", "admin_ui", "python", "-m", "services.pbx_console", cmd.Name()}
			if yes {
				args = append(args, "--yes")
			}
			if cmd.Flags().Changed("test-extension") {
				args = append(args, "--test-extension="+testExtension, "--agent="+agent)
			}
			if removeExtension {
				args = append(args, "--remove-test-extension")
			}
			process := exec.CommandContext(cmd.Context(), "docker", args...)
			process.Stdin, process.Stdout, process.Stderr = cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr()
			return process.Run()
		}
		group.AddCommand(command)
	}
	return group
}

func init() { rootCmd.AddCommand(newAsteriskCommand()) }
