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
		python, err = exec.LookPath("python3")
		if err != nil {
			t.Skip("Python3 with retained Admin dependencies required")
		}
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
