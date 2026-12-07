package prepare8

import (
	"bytes"
	"regexp"
	"strings"
	"unicode/utf8"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/envsource"
)

var envName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,127}$`)

// ParseEnvPresenceMetadata observes the existing CLI first-assignment profile.
// It neither loads environment variables nor assigns container precedence. The
// boundary guard qualifies simple native forms; the shared existing decoder is
// the only code that extracts a selected value. Unproved syntax stays unknown.
func ParseEnvPresenceMetadata(data []byte, names []string) map[string]any {
	unavailable := map[string]any{"schema_version": 1, "source_state": "unavailable", "parser_profile": "go_cli_first_binding"}
	if len(data) > 256*1024 || !utf8.Valid(data) || bytes.IndexByte(data, 0) >= 0 || len(names) > 256 {
		return unavailable
	}
	values := map[string]any{}
	for _, name := range names {
		if !envName.MatchString(name) || values[name] != nil {
			return unavailable
		}
		values[name] = map[string]any{"state": "unset"}
	}
	seen := map[string]bool{}
	for _, raw := range strings.Split(string(data), "\n") {
		line := strings.TrimSpace(raw)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		if strings.ContainsRune(line, '\r') {
			return unavailable
		}
		line = strings.TrimPrefix(line, "export ")
		parts := strings.SplitN(line, "=", 2)
		key := strings.TrimSpace(parts[0])
		if !envName.MatchString(key) {
			return unavailable
		}
		value := ""
		if len(parts) == 2 {
			value = strings.TrimSpace(parts[1])
			if len(value) > 0 && (value[0] == '\'' || value[0] == '"') {
				if len(value) < 2 || value[len(value)-1] != value[0] {
					return unavailable
				}
				if strings.ContainsRune(value[1:len(value)-1], rune(value[0])) {
					return unavailable
				}
			} else if strings.ContainsAny(value, "\"'") {
				return unavailable
			}
		}
		if values[key] == nil {
			continue
		}
		if seen[key] || strings.Contains(value, "${") || strings.Contains(value, "\\") || strings.ContainsAny(value, "\x1c\x1d\x1e\x1f") {
			values[key] = map[string]any{"state": "unavailable"}
		}
		seen[key] = true
	}
	for _, key := range names {
		if values[key].(map[string]any)["state"] == "unavailable" {
			continue
		}
		value, found := envsource.LookupFirst(data, key)
		fact := map[string]any{"state": "unset"}
		if found {
			if value == "" {
				fact["state"] = "empty"
			} else {
				fact["state"] = "nonempty"
				fact["nonblank"] = ScalarNonblank(value)
				fact["yaml_value"] = YAMLValueClass(value)
				fact["yaml_quoted_safe"] = YAMLQuotedSafe(value)
				if fact["yaml_value"] == "null" {
					fact["yaml_null"] = true
				}
			}
		}
		values[key] = fact
	}
	return map[string]any{"schema_version": 1, "source_state": "observed", "parser_profile": "go_cli_first_binding", "values": values}
}
