package config

import (
	"strings"
	"testing"
)

func TestRealtimeModelLifecycle(t *testing.T) {
	for _, model := range []string{"gpt-realtime-2.1", "gpt-realtime-2.1-mini", "gpt-realtime", "gpt-realtime-mini"} {
		result := &ValidationResult{}
		(&Validator{}).validateProviderConfig("openai_realtime", map[string]interface{}{"model": model}, result)
		if strings.HasPrefix(model, "gpt-realtime-2.1") {
			if len(result.Passed) != 1 || len(result.Warnings) != 0 {
				t.Errorf("current model %s: %+v", model, result)
			}
		} else if len(result.Warnings) != 1 || !strings.Contains(result.Warnings[0], "2027") {
			t.Errorf("missing retirement warning for %s: %+v", model, result)
		}
	}
}
