package prepare8

import (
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

func TestMetadataMatchesActualAdminParserAcrossGoldenYAML(t *testing.T) {
	raw, err := os.ReadFile("testdata/yaml_metadata.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []string
	if json.Unmarshal(raw, &cases) != nil {
		t.Fatal("invalid fixture")
	}
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		t.Skip("set AAVA_PREP_TEST_PYTHON to the qualified Admin Python for paired parser qualification")
	}
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	code := `import json,sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_inputs import parse_metadata
with open(sys.argv[2]) as fixture: cases=json.load(fixture)
print(json.dumps([parse_metadata(text) for text in cases],sort_keys=True))`
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, filepath.Join(root, "admin_ui/backend"), filepath.Join(root, "cli/internal/prepare8/testdata/yaml_metadata.json"))
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	output, err := command.Output()
	if err != nil {
		t.Fatal("actual Admin parser fixture failed", err)
	}
	var expected []map[string]any
	if json.Unmarshal(output, &expected) != nil || len(expected) != len(cases) {
		t.Fatal("invalid actual-parser metadata")
	}
	for index, text := range cases {
		actual := ParseYAMLMetadata([]byte(text))
		encoded, _ := json.Marshal(actual)
		var normalized map[string]any
		_ = json.Unmarshal(encoded, &normalized)
		if !reflect.DeepEqual(normalized, expected[index]) {
			t.Errorf("case%d metadata mismatch: Go=%s Admin=%v", index, encoded, expected[index])
		}
		if strings.Contains(string(encoded), "synthetic-private") || strings.Contains(string(encoded), "prompt") {
			t.Fatal("metadata leaked fixture source")
		}
	}
}

func TestNativeMetadataMatchesQualifiedGoldenWithoutPython(t *testing.T) {
	raw, err := os.ReadFile("testdata/yaml_metadata.json")
	if err != nil {
		t.Fatal(err)
	}
	expectedRaw, err := os.ReadFile("testdata/yaml_metadata_expected.json")
	if err != nil {
		t.Fatal(err)
	}
	var sources []string
	var expected []map[string]any
	if json.Unmarshal(raw, &sources) != nil || json.Unmarshal(expectedRaw, &expected) != nil || len(sources) != len(expected) {
		t.Fatal("invalid qualified golden")
	}
	for index, source := range sources {
		actual, _ := json.Marshal(ParseYAMLMetadata([]byte(source)))
		var normalized map[string]any
		_ = json.Unmarshal(actual, &normalized)
		if !reflect.DeepEqual(normalized, expected[index]) {
			t.Errorf("native golden case%d differs", index)
		}
	}
}

func TestPairedParserLaneIsExplicitAndBadInterpreterCannotSkip(t *testing.T) {
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	tests := []struct {
		name        string
		interpreter string
		success     bool
	}{
		{"unset", "", true}, {"explicit-unavailable", "/synthetic/unavailable-python", false},
	}
	if qualified := os.Getenv("AAVA_PREP_TEST_PYTHON"); qualified != "" {
		// -S removes site-packages from the actual qualified interpreter. An
		// explicit lane missing PyYAML must fail, never skip or find another Python.
		wrapper := filepath.Join(t.TempDir(), "without-site-packages")
		quoted := "'" + strings.ReplaceAll(qualified, "'", "'\"'\"'") + "'"
		if err := os.WriteFile(wrapper, []byte("#!/bin/sh\nexec "+quoted+" -S \"$@\"\n"), 0700); err != nil {
			t.Fatal(err)
		}
		tests = append(tests, struct {
			name        string
			interpreter string
			success     bool
		}{"explicit-missing-dependency", wrapper, false})
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			command := exec.CommandContext(ctx, executable, "-test.run=^TestMetadataMatchesActualAdminParserAcrossGoldenYAML$", "-test.v")
			command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
			if test.interpreter != "" {
				command.Env = append(command.Env, "AAVA_PREP_TEST_PYTHON="+test.interpreter)
			}
			output, err := command.CombinedOutput()
			if test.success && (err != nil || !strings.Contains(string(output), "SKIP")) {
				t.Fatal("unqualified host Python was implicitly required")
			}
			if !test.success && (err == nil || strings.Contains(string(output), "SKIP")) {
				t.Fatal("explicit bad interpreter did not fail the paired lane")
			}
		})
	}
}
