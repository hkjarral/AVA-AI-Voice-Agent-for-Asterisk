package prepare8

import (
	"io"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"

	"gopkg.in/yaml.v3"
)

// This deliberately small common grammar qualifies yaml.v3 and PyYAML equally.
// Unproved native YAML semantics never become a presence claim.
var scalarDecimal = regexp.MustCompile(`^[+-]?(0|[1-9][0-9]*)$`)
var scalarNumber = regexp.MustCompile(`(?i)^[+-]?(?:[0-9][0-9_]*(?:\.[0-9_]*)?(?:e[+-]?[0-9]+)?|\.[0-9_]+(?:e[+-]?[0-9]+)?|0[xob][0-9a-f_]+|\.(?:inf|nan))$`)
var scalarSexagesimal = regexp.MustCompile(`^[+-]?[0-9][0-9_]*(?::[0-9][0-9_]*)+(?:\.[0-9_]*)?$`)
var scalarTimestamp = regexp.MustCompile(`^[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:[Tt ].*)?$`)

// YAMLValueClass projects no raw values or parser diagnostics. The wrapper
// matches expansion into an unquoted mapping value, including empty YAML null.
func YAMLValueClass(raw string) string {
	if len(raw) > 4096 || !utf8.ValidString(raw) || strings.ContainsAny(raw, "$\r\n\t\x00") {
		return "unknown"
	}
	dec := yaml.NewDecoder(strings.NewReader("v: " + raw + "\n"))
	var doc, extra yaml.Node
	if dec.Decode(&doc) != nil || dec.Decode(&extra) != io.EOF || len(doc.Content) != 1 {
		return "unknown"
	}
	root := doc.Content[0]
	if root.Kind != yaml.MappingNode || len(root.Content) != 2 || root.Content[0].Value != "v" {
		return "unknown"
	}
	count := 0
	var safe func(*yaml.Node, int) bool
	safe = func(n *yaml.Node, depth int) bool {
		count++
		if count > 64 || depth > 8 || n.Anchor != "" || n.Kind == yaml.AliasNode || n.Style&yaml.TaggedStyle != 0 {
			return false
		}
		for _, c := range n.Content {
			if !safe(c, depth+1) {
				return false
			}
		}
		return true
	}
	if !safe(&doc, 0) {
		return "unknown"
	}
	n := root.Content[1]
	if n.Kind == yaml.SequenceNode || n.Kind == yaml.MappingNode {
		if len(n.Content) == 0 {
			return "falsy"
		}
		return "unknown"
	}
	if n.Kind != yaml.ScalarNode {
		return "unknown"
	}
	plain := n.Style == 0
	if plain {
		switch strings.ToLower(n.Value) {
		case "yes", "no", "on", "off", "y", "n":
			return "unknown"
		}
		if scalarTimestamp.MatchString(n.Value) || strings.Contains(n.Value, ":") && scalarSexagesimal.MatchString(n.Value) {
			return "unknown"
		}
		if scalarDecimal.MatchString(n.Value) {
			if strings.TrimLeft(n.Value, "+-0") == "" {
				return "falsy"
			}
			return "truthy"
		}
		if scalarNumber.MatchString(n.Value) {
			return "unknown"
		}
	}
	switch n.Tag {
	case "!!null":
		return "null"
	case "!!bool":
		if n.Value == "false" {
			return "falsy"
		}
		if n.Value == "true" {
			return "truthy"
		}
		return "unknown"
	case "!!int":
		if !scalarDecimal.MatchString(n.Value) {
			return "unknown"
		}
		if strings.TrimLeft(n.Value, "+-0") == "" {
			return "falsy"
		}
		return "truthy"
	case "!!str":
		if n.Value == "" {
			return "falsy"
		}
		if !ScalarNonblank(n.Value) {
			return "blank"
		}
		return "truthy"
	}
	return "unknown"
}

// ScalarNonblank follows the engine's Python string normalization, including
// the four information separators that unicode.IsSpace alone excludes.
func ScalarNonblank(value string) bool {
	return strings.TrimFunc(value, func(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f }) != ""
}

// YAMLQuotedSafe proves the raw value is the same literal inside either YAML
// quote style, with no second environment expansion or escape processing.
func YAMLQuotedSafe(raw string) bool {
	if len(raw) > 4096 || !utf8.ValidString(raw) {
		return false
	}
	for _, r := range raw {
		if r == '$' || r == '\'' || r == '"' || r == '\\' || r == 0x2028 || r == 0x2029 {
			return false
		}
		if !(r == '\t' || r >= 0x20 && r <= 0x7e || r >= 0xa0 && r <= 0xd7ff || r >= 0xe000 && r <= 0xfffd || r >= 0x10000 && r <= 0x10ffff) {
			return false
		}
	}
	return true
}
