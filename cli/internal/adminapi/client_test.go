package adminapi

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestClientUsesAuthenticatedOriginAndSanitizesErrors(t *testing.T) {
	targetHits := 0
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { targetHits++ }))
	defer target.Close()
	source := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer session-fixture" {
			t.Errorf("missing bearer")
		}
		switch r.URL.Path {
		case "/api/redirect":
			http.Redirect(w, r, target.URL, http.StatusTemporaryRedirect)
		case "/api/error":
			http.Error(w, "private-response", 401)
		default:
			if r.Method != "POST" || r.Header.Get("Content-Type") != "application/json" {
				t.Error("incorrect JSON request")
			}
			io.WriteString(w, `{"enqueued":3}`)
		}
	}))
	defer source.Close()
	t.Setenv("AAVA_ADMIN_URL", source.URL)
	t.Setenv("AAVA_ADMIN_TOKEN", "session-fixture")
	t.Setenv("AAVA_ADMIN_TOKEN_FILE", "")
	client, err := FromEnvironment()
	if err != nil {
		t.Fatal(err)
	}
	var out struct{ Enqueued int }
	if err := client.DoJSON(context.Background(), "POST", "/api/system/export/backfill", map[string]string{"since": "fixture"}, &out); err != nil || out.Enqueued != 3 {
		t.Fatal("valid JSON request failed", err)
	}
	for _, path := range []string{"/api/redirect", "/api/error", target.URL, "//untrusted.invalid/api", "/api/../auth", "/api/%2e%2e/auth"} {
		err := client.DoJSON(context.Background(), "GET", path, nil, &out)
		if err == nil || strings.Contains(err.Error(), "private-response") || strings.Contains(err.Error(), "session-fixture") {
			t.Fatal("unsafe error or accepted invalid request")
		}
	}
	if targetHits != 0 {
		t.Fatal("followed redirect")
	}
}

func TestEnvironmentOnlyAcceptsSecureOriginsAndPrivateTokenFiles(t *testing.T) {
	t.Setenv("AAVA_ADMIN_TOKEN_FILE", "")
	t.Setenv("AAVA_ADMIN_TOKEN", "fixture")
	for _, origin := range []string{"http://remote.invalid", "https://user:pass@remote.invalid", "https://remote.invalid/api", "https://remote.invalid?q=1", "file:///tmp/test"} {
		t.Setenv("AAVA_ADMIN_URL", origin)
		if _, err := FromEnvironment(); err == nil {
			t.Errorf("accepted invalid origin")
		}
	}
	t.Setenv("AAVA_ADMIN_URL", "")
	t.Setenv("AAVA_ADMIN_TOKEN", "")
	if _, err := FromEnvironment(); err == nil {
		t.Fatal("missing login accepted")
	}
	path := filepath.Join(t.TempDir(), "session")
	if err := os.WriteFile(path, []byte("fixture\n"), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("AAVA_ADMIN_TOKEN_FILE", path)
	if _, err := FromEnvironment(); err != nil {
		t.Fatal(err)
	}
}

type captureDeadline func(req *http.Request) (*http.Response, error)

func (fn captureDeadline) RoundTrip(req *http.Request) (*http.Response, error) { return fn(req) }

func TestInteractiveAndBatchDeadlines(t *testing.T) {
	t.Setenv("AAVA_ADMIN_URL", "")
	t.Setenv("AAVA_ADMIN_TOKEN", "fixture")
	t.Setenv("AAVA_ADMIN_TOKEN_FILE", "")
	c, err := FromEnvironment()
	if err != nil {
		t.Fatal(err)
	}
	for _, budget := range []time.Duration{DefaultTimeout, 2 * time.Minute} {
		c.http.Transport = captureDeadline(func(req *http.Request) (*http.Response, error) {
			deadline, ok := req.Context().Deadline()
			remaining := time.Until(deadline)
			if !ok || remaining > budget || remaining < budget-time.Second {
				t.Fatalf("unexpected request budget %s", remaining)
			}
			return &http.Response{StatusCode: 204, Body: http.NoBody}, nil
		})
		ctx := context.Background()
		if budget != DefaultTimeout {
			var cancel context.CancelFunc
			ctx, cancel = context.WithTimeout(ctx, budget)
			defer cancel()
		}
		if err := c.DoJSON(ctx, http.MethodPost, "/api/system/export/backfill", nil, nil); err != nil {
			t.Fatal(err)
		}
	}
}
