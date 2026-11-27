package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"time"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/adminapi"
	"github.com/spf13/cobra"
)

// time.Parse alone normalizes some out-of-range offsets, altering the requested window.
var exportTimestamp = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])$`)

func parseExportBound(flag, value string) (time.Time, error) {
	stamp, err := time.Parse(time.RFC3339Nano, value)
	if err != nil || !exportTimestamp.MatchString(value) {
		return time.Time{}, fmt.Errorf("--%s requires an RFC3339 timestamp with a time zone", flag)
	}
	return stamp, nil
}

func newExportCommand() *cobra.Command {
	group := &cobra.Command{Use: "export", Short: "Manage call history export"}
	var since, until string
	backfill := &cobra.Command{
		Use: "backfill", Short: "Enqueue existing call records for export",
		Long: "Enqueue calls from the inclusive start to the exclusive end of a time range. Repeating a range is safe.",
		Args: cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			start, err := parseExportBound("since", since)
			if err != nil {
				return err
			}
			end, err := parseExportBound("until", until)
			if err != nil {
				return err
			}
			if !start.Before(end) {
				return errors.New("--until must be later than --since")
			}
			client, err := adminapi.FromEnvironment()
			if err != nil {
				return err
			}
			ctx, cancel := context.WithTimeout(cmd.Context(), 2*time.Minute)
			defer cancel()
			bounds := map[string]string{"since": start.UTC().Format(time.RFC3339Nano), "until": end.UTC().Format(time.RFC3339Nano)}
			var result struct {
				Enqueued *int `json:"enqueued"`
			}
			if err := client.DoJSON(ctx, http.MethodPost, "/api/system/export/backfill", bounds, &result); err != nil {
				return fmt.Errorf("backfill request: %w", err)
			}
			if result.Enqueued == nil || *result.Enqueued < 0 {
				return errors.New("invalid backfill count from Admin API")
			}
			_, err = fmt.Fprintf(cmd.OutOrStdout(), "Newly enqueued for export: %d\n", *result.Enqueued)
			return err
		},
	}
	backfill.Flags().StringVar(&since, "since", "", "inclusive start timestamp (RFC3339)")
	backfill.Flags().StringVar(&until, "until", "", "exclusive end timestamp (RFC3339)")
	_ = backfill.MarkFlagRequired("since")
	_ = backfill.MarkFlagRequired("until")
	group.AddCommand(backfill)
	return group
}

func init() { rootCmd.AddCommand(newExportCommand()) }
