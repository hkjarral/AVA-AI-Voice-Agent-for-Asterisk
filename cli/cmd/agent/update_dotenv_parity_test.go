package main

import (
	"os"
	"path/filepath"
	"testing"
)

// Freeze the existing caller's decoding and first-assignment semantics before
// sharing its byte parser. This is not health.LoadEnvFile's raw scanner profile.
func TestDotenvValueExistingCallerParity(t *testing.T) {
	cases := []struct {
		source, value string
		found         bool
	}{
		{"KEY=fixture", "fixture", true},
		{"KEY=", "", true},
		{"KEY=\"\"", "", true},
		{"KEY=' '", " ", true},
		{" export KEY = 'fixture'\n", "fixture", true},
		{"KEY=first\nKEY=second", "first", true},
		{"KEY\nKEY=assigned", "assigned", true},
		{"KEY=assigned\nKEY", "assigned", true},
		{"KEY=fixture # comment", "fixture # comment", true},
		{"KEY=\"fixture\\n\"", "fixture\\n", true},
		{"# KEY=ignored\nOTHER=fixture", "", false},
	}
	for index, test := range cases {
		path := filepath.Join(t.TempDir(), "fixture.env")
		if err := os.WriteFile(path, []byte(test.source), 0600); err != nil {
			t.Fatal(err)
		}
		got, found := dotenvValue(path, "KEY")
		if got != test.value || found != test.found {
			t.Fatalf("case%d: existing parser semantics changed", index)
		}
	}
	if _, found := dotenvValue(filepath.Join(t.TempDir(), "absent"), "KEY"); found {
		t.Fatal("missing source is not a binding")
	}
}
