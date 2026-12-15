package troubleshoot

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestOpenAIDiagnosticRequest(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Error(err)
			return
		}
		if body["model"] != "gpt-6-luna" || body["max_completion_tokens"] != float64(800) || body["reasoning_effort"] != "none" || body["max_tokens"] != nil || body["temperature"] != nil {
			t.Errorf("unexpected request: %v", body)
		}
		_, _ = w.Write([]byte(`{"choices":[{"message":{"content":"diagnosis"}}]}`))
	}))
	defer server.Close()
	t.Setenv("TROUBLESHOOT_LLM_PROVIDER", "openai")
	t.Setenv("OPENAI_API_KEY", "synthetic")
	analyzer, err := NewLLMAnalyzer()
	if err != nil {
		t.Fatal(err)
	}
	text, err := analyzer.callOpenAIEndpoint("test", server.URL)
	if err != nil || text != "diagnosis" {
		t.Fatalf("response=%q error=%v", text, err)
	}
}
