package main

import (
	"github.com/spf13/cobra"
)

var (
	doctorJSON bool
)

var doctorCmd = &cobra.Command{
	Use:    "doctor",
	Short:  "Host diagnostics including web updater startup",
	Hidden: true,
	Long:   "Run host diagnostics and test an installed web updater image on the Docker bridge. Creates a temporary container without mounts or image pulls.",
	RunE: func(cmd *cobra.Command, args []string) error {
		checkJSON = doctorJSON
		return checkCmd.RunE(cmd, args)
	},
}

func init() {
	doctorCmd.Flags().BoolVar(&doctorJSON, "json", false, "output as JSON (JSON only)")
	rootCmd.AddCommand(doctorCmd)
}
