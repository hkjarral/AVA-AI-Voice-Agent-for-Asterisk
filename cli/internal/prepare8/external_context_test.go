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

func TestExternalContextNativeGolden(t *testing.T) {
	raw, err := os.ReadFile("testdata/external_context_metadata.json")
	if err != nil {
		t.Fatal(err)
	}
	expectedRaw, err := os.ReadFile("testdata/external_context_metadata_expected.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []string
	var expected []map[string]any
	if json.Unmarshal(raw, &cases) != nil || json.Unmarshal(expectedRaw, &expected) != nil || len(cases) != len(expected) {
		t.Fatal("invalid Context golden")
	}
	for index, source := range cases {
		encoded, _ := json.Marshal(ParseExternalContextMetadata([]byte(source)))
		var actual map[string]any
		_ = json.Unmarshal(encoded, &actual)
		if !reflect.DeepEqual(actual, expected[index]) {
			t.Errorf("external Context case%d differs: %s", index, encoded)
		}
		if strings.Contains(string(encoded), "synthetic-private") {
			t.Fatal("Context source text escaped metadata")
		}
	}
}

func TestExternalContextMatchesActualAdminParser(t *testing.T) {
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		t.Skip("set AAVA_PREP_TEST_PYTHON for mandatory paired Context qualification")
	}
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	code := `import json,sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_inputs import parse_external_context_metadata
with open(sys.argv[2]) as fixture: cases=json.load(fixture)
print(json.dumps([parse_external_context_metadata(source) for source in cases],sort_keys=True))`
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, filepath.Join(root, "admin_ui/backend"), filepath.Join(root, "cli/internal/prepare8/testdata/external_context_metadata.json"))
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	output, err := command.Output()
	if err != nil {
		t.Fatal("actual Admin Context parser failed", err)
	}
	var expected []map[string]any
	if json.Unmarshal(output, &expected) != nil {
		t.Fatal("invalid paired Context metadata")
	}
	raw, err := os.ReadFile("testdata/external_context_metadata.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []string
	if json.Unmarshal(raw, &cases) != nil || len(cases) != len(expected) {
		t.Fatal("invalid Context fixture")
	}
	for index, source := range cases {
		encoded, _ := json.Marshal(ParseExternalContextMetadata([]byte(source)))
		var actual map[string]any
		_ = json.Unmarshal(encoded, &actual)
		if !reflect.DeepEqual(actual, expected[index]) {
			t.Errorf("paired Context case%d differs: %s", index, encoded)
		}
	}
}
