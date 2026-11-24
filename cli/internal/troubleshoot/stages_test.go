package troubleshoot

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRunnerDisplaysAPIStagesBeforeLogAnalysisAndFallsBack(t *testing.T) {
	bin := t.TempDir()
	docker := "#!/bin/sh\nif [ \"$1\" = logs ]; then echo 'call_id=1234.5678 connected'; else echo null; fi\n"
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(docker), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	t.Setenv("AAVA_ADMIN_TOKEN", "stage-test-session")
	t.Setenv("AAVA_ADMIN_TOKEN_FILE", "")
	status := 200
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/calls/1234.5678/stages" || r.Header.Get("Authorization") != "Bearer stage-test-session" {
			t.Error("incorrect API request")
		}
		w.WriteHeader(status)
		fmt.Fprint(w, `{"stages":[{"name":"reached","status":"ok","at_ms":0,"source":"engine","detail":"session registered"},{"name":"reply_generated","status":"unknown","detail":"no recorded observation"}],"explain":{"legacy":true,"next_step":"Check the configured model."}}`)
	}))
	defer server.Close()
	t.Setenv("AAVA_ADMIN_URL", server.URL)
	run := func() string {
		r, w, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		old := os.Stdout
		os.Stdout = w
		err = NewRunner("1234.5678", "", false, false, true, false, false, false, false).Run()
		os.Stdout = old
		w.Close()
		body, _ := io.ReadAll(r)
		r.Close()
		if err != nil {
			t.Fatal(err)
		}
		return string(body)
	}
	out := run()
	stages, analysis := strings.Index(out, "What happened"), strings.Index(out, "Call Troubleshooting")
	if stages < 0 || analysis < stages || !strings.Contains(out, "Not enough information") || !strings.Contains(out, "Recorded before 8.0") || !strings.Contains(out, "0 ms") {
		t.Fatalf("stage evidence missing or out of order: %s", out)
	}
	status = 404
	if out = run(); strings.Contains(out, "What happened") || !strings.Contains(out, "Call Troubleshooting") {
		t.Fatal("older server broke log report")
	}
}
