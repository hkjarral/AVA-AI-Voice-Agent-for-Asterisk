package main

import (
	"encoding/json"
	"errors"
	"path/filepath"

	"github.com/spf13/cobra"
)

var updateComposeRoot string
var updateComposeArgsCmd = &cobra.Command{
	Use: "update-compose-args", Hidden: true, Args: cobra.NoArgs,
	RunE: func(cmd *cobra.Command, args []string) error {
		if !filepath.IsAbs(updateComposeRoot) {
			return errors.New("--project-root must be an absolute installation path")
		}
		bound, err := resolveComposeTopology(updateComposeRoot)
		if err != nil {
			return err
		}
		argv, err := bound.args()
		if err != nil {
			return err
		}
		raw, err := json.Marshal(argv)
		if err != nil {
			return err
		}
		if len(raw) > 64*1024 {
			return errors.New("verified Compose arguments exceed 64 KiB")
		}
		_, err = cmd.OutOrStdout().Write(append(raw, '\n'))
		return err
	},
}

func init() {
	updateComposeArgsCmd.Flags().StringVar(&updateComposeRoot, "project-root", "", "absolute installation path")
	rootCmd.AddCommand(updateComposeArgsCmd)
}
