package prepare8

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestYAMLValueClassCommonGrammar(t *testing.T) {
	cases := map[string]string{"null": "null", " null ": "null", " ": "null", "\u00a0null\u00a0": "truthy", "false": "falsy", "0": "falsy", "-0": "falsy", "+0": "falsy", "[]": "falsy", "{}": "falsy", "'false'": "truthy", "'0'": "truthy", "''": "falsy", "' '": "blank", "true": "truthy", "42": "truthy", "012": "unknown", "1.2": "unknown", "1e3": "unknown", "yes": "unknown", "on": "unknown", "[a]": "unknown", "{a: b}": "unknown", "&a null": "unknown", "!!str null": "unknown", "x\ny": "unknown", "1:20": "unknown", "2026-12-07": "unknown", "123abc": "truthy", "0abcd": "truthy", "123e4567-e89b-12d3-a456-426614174000": "truthy"}
	for raw, want := range cases {
		if got := YAMLValueClass(raw); got != want {
			t.Errorf("fixture %q got %s want %s", raw, got, want)
		}
	}
}

func TestYAMLValueClassPairedActualFacts(t *testing.T) {
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		t.Skip("set AAVA_PREP_TEST_PYTHON for paired actual scalar qualification")
	}
	cases := []string{"$EMPTY", "${SET}", "ordinary$SET", "synthetic-private-\"broken", "synthetic-private-'broken", "a\\b", "\u2028", "\u2029", "a\tb", "é", "😀", "null", "Null", "NULL", "~", " null ", " ", "\t", "\u00a0null\u00a0", "null\u00a0", "\u00a0", "false", "False", "FALSE", "true", "True", "yes", "no", "on", "off", "y", "n", "0", "+0", "-0", "1", "-1", "+1", "01", "09", "0xFF", "0o10", "0b10", "1_000", "1.0", "1e3", ".inf", "-.Inf", ".nan", "1:20", "2026-12-07", "2026-12-07T01:02:03Z", "123abc", "0abcd", "123e4567-e89b-12d3-a456-426614174000", "[]", "{}", "[a]", "{a: b}", "[", "{", "a: b", "!!str false", "!local x", "&a null", "*a", "null\nx: y", "null\r", "null\x00", "---", "...", "# comment", "''", "' '", "'false'", "'0'", `"\x1c"`, `"\u00a0"`, `"null"`, "|", ">", strings.Repeat("a", 4096), strings.Repeat("a", 4097), strings.Repeat("[", 100) + strings.Repeat("]", 100), "[" + strings.Repeat("a,", 100) + "a]", strings.Repeat("9", 100)}
	for _, prefix := range []string{"", "+", "-"} {
		for _, value := range []string{"0", "00", "1", "10", "1.2", "1e2", "123abc", "0abcd", "2026-1-1"} {
			cases = append(cases, prefix+value)
		}
	}
	data, _ := json.Marshal(cases)
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	code := `import json,sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_presence import binding_fact
print(json.dumps([binding_fact(raw,defined=True) for raw in json.load(sys.stdin)]))`
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, filepath.Join(root, "admin_ui/backend"))
	command.Stdin = bytes.NewReader(data)
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	output, err := command.Output()
	if err != nil {
		t.Fatal("paired actual producer failed")
	}
	var facts []map[string]any
	if json.Unmarshal(output, &facts) != nil || len(facts) != len(cases) {
		t.Fatal("incomplete paired facts")
	}
	for i, raw := range cases {
		want := map[string]any{"state": "nonempty", "nonblank": ScalarNonblank(raw), "yaml_value": YAMLValueClass(raw), "yaml_quoted_safe": YAMLQuotedSafe(raw)}
		if want["yaml_value"] == "null" {
			want["yaml_null"] = true
		}
		if !reflect.DeepEqual(want, facts[i]) {
			t.Errorf("paired scalar fixture %d differs: Go class %v Admin class %v", i, want["yaml_value"], facts[i]["yaml_value"])
		}
	}
}

func TestYAMLValueClassBoundsAndUnsupportedSyntax(t *testing.T) {
	for _, raw := range []string{strings.Repeat("a", 4097), "\xff", "x\r", "x\n", "x\x00", "[&x null]", "{x: !!str null}", "!local null", "null\n---\nnull", "null\nx: y", strings.Repeat("[", 100) + strings.Repeat("]", 100)} {
		if YAMLValueClass(raw) != "unknown" {
			t.Fatal("unproved input became qualified")
		}
	}
	if YAMLValueClass(strings.Repeat("a", 4096)) != "truthy" {
		t.Fatal("bounded string not qualified")
	}
}

func TestYAMLQuotedSafeAndExpansionGuard(t *testing.T) {
	for _, raw := range []string{"$EMPTY", "${SET}", "ordinary$SET", "'$EMPTY'"} {
		if YAMLValueClass(raw) != "unknown" {
			t.Fatal("second expansion became proved scalar")
		}
	}
	for _, raw := range []string{"ordinary-key", "false", "0", "\u00a0null\u00a0", "a\tb", "é", "😀", strings.Repeat("a", 4096)} {
		if !YAMLQuotedSafe(raw) {
			t.Fatal("literal-safe fixture rejected")
		}
	}
	for _, raw := range []string{"$EMPTY", "synthetic-private-\"broken", "synthetic-private-'broken", "a\\b", "a\r", "a\n", "a\x00", "\u2028", "\u2029", "\x7f", "\u0085", "\ufffe", "\uffff", "\xff", strings.Repeat("a", 4097)} {
		if YAMLQuotedSafe(raw) {
			t.Fatal("unsafe quoted fixture proved literal")
		}
	}
}
