package troubleshoot

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"unicode"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/adminapi"
)

type callStage struct {
	Name   string `json:"name"`
	Status string `json:"status"`
	Source string `json:"source,omitempty"`
	Detail string `json:"detail,omitempty"`
	AtMS   *int   `json:"at_ms,omitempty"`
}

type stageReport struct {
	Stages  []callStage `json:"stages"`
	Explain struct {
		FailingStage string   `json:"failing_stage,omitempty"`
		Evidence     []string `json:"evidence,omitempty"`
		NotObserved  []string `json:"not_observed,omitempty"`
		NextStep     string   `json:"next_step,omitempty"`
		Legacy       bool     `json:"legacy"`
	} `json:"explain"`
}

func loadStages(ctx context.Context, client *adminapi.Client, callID string) *stageReport {
	if client == nil {
		return nil
	}
	ctx, cancel := context.WithTimeout(ctx, adminapi.DefaultTimeout)
	defer cancel()
	var report stageReport
	if err := client.DoJSON(ctx, http.MethodGet, "/api/calls/"+url.PathEscape(callID)+"/stages", nil, &report); err != nil || len(report.Stages) == 0 {
		return nil
	}
	return &report
}

func terminalText(s string) string {
	return strings.Map(func(r rune) rune {
		if !unicode.IsPrint(r) {
			return ' '
		}
		return r
	}, s)
}

func (report *stageReport) display(w io.Writer) {
	fmt.Fprintln(w, "What happened")
	if report.Explain.Legacy {
		fmt.Fprintln(w, "Recorded before 8.0: limited detail")
	}
	for _, stage := range report.Stages {
		status := strings.ReplaceAll(stage.Status, "_", " ")
		if stage.Status == "unknown" {
			status = "Not enough information"
		}
		fmt.Fprintf(w, "  %s: %s", terminalText(strings.ReplaceAll(stage.Name, "_", " ")), terminalText(status))
		if stage.Source != "" {
			fmt.Fprintf(w, " [%s]", terminalText(stage.Source))
		}
		if stage.AtMS != nil {
			fmt.Fprintf(w, " +%d ms", *stage.AtMS)
		}
		if stage.Detail != "" {
			fmt.Fprintf(w, " — %s", terminalText(stage.Detail))
		}
		fmt.Fprintln(w)
	}
	if report.Explain.NextStep != "" {
		fmt.Fprintln(w, terminalText(report.Explain.NextStep))
	}
	fmt.Fprintln(w)
}
