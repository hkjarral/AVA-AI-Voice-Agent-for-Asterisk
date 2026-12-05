package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func runBackfillCommand(args ...string) (string, error) {
	cmd := newExportCommand()
	cmd.SilenceErrors = true
	cmd.SilenceUsage = true
	var out bytes.Buffer
	cmd.SetOut(&out)
	cmd.SetErr(&out)
	cmd.SetArgs(append([]string{"backfill"}, args...))
	err := cmd.Execute()
	return out.String(), err
}

func TestExportBackfillCommand(t *testing.T) {
	const since = "2026-03-14T01:00:00-07:00"
	const until = "2026-03-14T10:00:00Z"
	var requestCount int
	status := http.StatusOK
	reply := `{"enqueued":3}`
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requestCount++
		if r.Method != "POST" || r.URL.Path != "/api/system/export/backfill" || r.Header.Get("Authorization") != "Bearer cli-fixture" {
			t.Error("incorrect authenticated backfill request")
		}
		var body map[string]string
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil || len(body) != 2 || body["since"] != "2026-03-14T08:00:00Z" || body["until"] != until {
			t.Error("incorrect date range")
		}
		w.WriteHeader(status)
		w.Write([]byte(reply))
	}))
	defer server.Close()
	t.Setenv("AAVA_ADMIN_URL", server.URL)
	t.Setenv("AAVA_ADMIN_TOKEN", "cli-fixture")
	t.Setenv("AAVA_ADMIN_TOKEN_FILE", "")
	command, _, err := rootCmd.Find([]string{"export", "backfill"})
	if err != nil || command.CommandPath() != "agent export backfill" {
		t.Fatal("root command missing")
	}
	args := []string{"--since", since, "--until", until}
	out, err := runBackfillCommand(args...)
	if err != nil || !strings.Contains(out, "3") || requestCount != 1 {
		t.Fatal("backfill did not report enqueue count", err, out)
	}
	for _, bounds := range [][]string{nil, {"--since", since}, {"--since", "2026-03-14T01:00:00", "--until", until}, {"--since", until, "--until", since}, {"--since", until, "--until", until}, {"--since", "2026-03-14T01:00:00+24:00", "--until", until}, {"--since", "2026-03-14T01:00:00+00:60", "--until", until}} {
		if _, err = runBackfillCommand(bounds...); err == nil {
			t.Fatal("accepted invalid range")
		}
	}
	if requestCount != 1 {
		t.Fatal("invalid date range reached server")
	}
	for _, bad := range []string{`{}`, `{"enqueued":-1}`, `{"enqueued":"3"}`} {
		reply = bad
		if _, err = runBackfillCommand(args...); err == nil {
			t.Fatal("accepted invalid response")
		}
	}
	status = http.StatusUnauthorized
	reply = "private-response-text"
	out, err = runBackfillCommand(args...)
	if err == nil || strings.Contains(out+err.Error(), reply) || strings.Contains(out+err.Error(), "cli-fixture") {
		t.Fatal("unsafe error")
	}
}
