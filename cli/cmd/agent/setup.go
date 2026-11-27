package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/wizard"
	"github.com/spf13/cobra"
)

var setupListTargets bool

var setupCmd = &cobra.Command{
	Use:   "setup",
	Short: "Interactive setup wizard",
	Long: fmt.Sprintf(`Interactive setup wizard for Asterisk AI Voice Agent (%s).

Guides you through configuration and then runs:
  agent check

Notes:
  - Writes .env (secrets) and config/ai-agent.local.yaml (operator overrides)
  - Prints the expected Stasis app name and dialplan snippet`,
		version),
	RunE: func(cmd *cobra.Command, args []string) error {
		if setupListTargets {
			cfg, err := wizard.LoadConfig()
			if err != nil {
				return err
			}
			fmt.Printf("Current provider: %s\n", cfg.DefaultProvider)
			fmt.Printf("Current pipeline: %s\n", cfg.ActivePipeline)
			fmt.Println("Available pipelines:")
			for _, name := range cfg.AvailablePipelines {
				fmt.Println("  " + name)
			}
			fmt.Println("Available full-agent providers:")
			for _, name := range cfg.AvailableProviders {
				fmt.Println("  " + name)
			}
			return nil
		}
		w, err := wizard.NewWizard(setupComposeActions())
		if err != nil {
			return fmt.Errorf("failed to initialize wizard: %w", err)
		}
		if err := w.Run(); err != nil {
			return err
		}

		// Run agent check at the end as the standard post-setup validation.
		runner := checkCmd.RunE
		if runner != nil {
			return runner(cmd, args)
		}
		return nil
	},
}

func init() {
	setupCmd.Flags().BoolVar(&setupListTargets, "list-targets", false, "list configured providers and pipelines without making changes")
	rootCmd.AddCommand(setupCmd)
}

func setupComposeActions() wizard.ComposeActions {
	return wizard.ComposeActions{
		Prepare: func(envPath string) error {
			// Fresh installation and save-only setup without Docker remain supported.
			if wizard.TestDockerRunning() != nil {
				return nil
			}
			root, err := os.Getwd()
			if err != nil {
				return err
			}
			bound, err := resolveComposeTopology(root)
			if err != nil {
				return err
			}
			env, err := filepath.Abs(envPath)
			if err != nil {
				return err
			}
			if env != filepath.Join(bound.root, ".env") || len(bound.envFiles) > 1 || len(bound.envFiles) == 1 && bound.envFiles[0] != env {
				return composeRefusal("Setup edits only the project .env, but this stack uses a different or multiple environment files. No setup files were saved. Edit the selected environment files on the host or use Admin settings; then restart with that verified selection")
			}
			return nil
		},
		Rebuild: func(pipeline string) error {
			root, err := os.Getwd()
			if err != nil {
				return err
			}
			ctx := &updateContext{repoRoot: root}
			if err := ctx.bindCompose(); err != nil {
				return err
			}
			targets := []string{"ai_engine"}
			if strings.Contains(pipeline, "local") {
				out, err := ctx.composeCommand("ps", "--all", "--services")
				if err != nil {
					return err
				}
				if containsString(strings.Fields(out), "local_ai_server") {
					targets = append(targets, "local_ai_server")
				}
			}
			wizard.PrintInfo("Rebuilding containers: " + strings.Join(targets, ", "))
			if err := buildBoundDockerServices(ctx, targets); err != nil {
				return err
			}
			for _, name := range targets {
				if _, err := ctx.composeCommand("up", "-d", "--force-recreate", "--no-build", "--pull", "never", name); err != nil {
					return err
				}
			}
			wizard.PrintSuccess("Containers rebuilt successfully")
			return nil
		},
		RecoveryHint: func() string {
			root, err := os.Getwd()
			if err != nil {
				return "Inspect the installation on its host: " + composeInspectionCommand
			}
			bound, err := resolveComposeTopology(root)
			if err != nil {
				return err.Error()
			}
			return "Run on the installation host in the same Docker context: " + bound.hostCommand("up", "-d", "--no-build", "--pull", "never", "--force-recreate", "ai_engine")
		},
	}
}
