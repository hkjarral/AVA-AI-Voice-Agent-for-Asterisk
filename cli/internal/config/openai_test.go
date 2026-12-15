package config

import (
	"strings"
	"testing"
)

func TestRealtimeModelLifecycle(t *testing.T) {
	for model, date := range map[string]string{
		"gpt-realtime-2.1":             "",
		"gpt-realtime-2.1-mini":        "",
		"gpt-realtime-1.5":             "",
		"gpt-realtime-2":               "June 1, 2027",
		"gpt-realtime":                 "January 20, 2027",
		"gpt-realtime-2025-08-28":      "January 20, 2027",
		"gpt-realtime-mini":            "January 20, 2027",
		"gpt-realtime-mini-2025-12-15": "January 20, 2027",
		"gpt-4o-realtime":              "January 20, 2027",
		"gpt-4o-mini-realtime":         "January 20, 2027",
	} {
		result := &ValidationResult{}
		settings := map[string]interface{}{"model": model}
		(&Validator{}).validateProviderConfig("openai_realtime", settings, result)
		if settings["model"] != model {
			t.Errorf("validation changed model %s", model)
		}
		if date == "" {
			if len(result.Passed) != 1 || len(result.Warnings) != 0 {
				t.Errorf("current model %s: %+v", model, result)
			}
		} else if len(result.Passed) != 0 || len(result.Warnings) != 1 || !strings.Contains(result.Warnings[0], date) {
			t.Errorf("missing retirement date for %s: %+v", model, result)
		}
	}
}
