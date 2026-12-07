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

func envCases(t *testing.T) []struct {
	Source string
	Fact   map[string]any
} {
	t.Helper()
	raw, err := os.ReadFile("testdata/env_presence.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases [][]json.RawMessage
	if json.Unmarshal(raw, &cases) != nil {
		t.Fatal("invalid fixture")
	}
	result := make([]struct {
		Source string
		Fact   map[string]any
	}, len(cases))
	for i, entry := range cases {
		if len(entry) != 2 || json.Unmarshal(entry[0], &result[i].Source) != nil || json.Unmarshal(entry[1], &result[i].Fact) != nil {
			t.Fatal("invalid fixture case")
		}
	}
	// Preserve the existing raw-presence fixture, adding explicit new facts.
	for i := range result {
		fact := result[i].Fact
		if fact["state"] == "nonempty" {
			fact["yaml_quoted_safe"] = true
			fact["yaml_value"] = "truthy"
			if fact["nonblank"] == false {
				fact["yaml_value"] = "null"
				fact["yaml_null"] = true
			}
		}
	}
	return result
}

func TestEnvPresenceNativeGolden(t *testing.T) {
	for index, test := range envCases(t) {
		actual := ParseEnvPresenceMetadata([]byte(test.Source), []string{"KEY"})
		if actual["source_state"] != "observed" || actual["parser_profile"] != "go_cli_first_binding" {
			t.Fatalf("case%d: unqualified source", index)
		}
		values := actual["values"].(map[string]any)
		if !reflect.DeepEqual(values["KEY"], test.Fact) {
			t.Fatalf("case%d differs", index)
		}
	}
}

func TestEnvPresencePairedActualParser(t *testing.T) {
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		t.Skip("set AAVA_PREP_TEST_PYTHON for mandatory paired dotenv qualification")
	}
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	code := `import json,sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_presence import parse_env_presence_metadata
with open(sys.argv[2]) as fixture: cases=json.load(fixture)
print(json.dumps([parse_env_presence_metadata(case[0],['KEY']) for case in cases]))`
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, filepath.Join(root, "admin_ui/backend"), filepath.Join(root, "cli/internal/prepare8/testdata/env_presence.json"))
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	output, err := command.Output()
	if err != nil {
		t.Fatal("actual dotenv parser failed", err)
	}
	var expected []map[string]any
	if json.Unmarshal(output, &expected) != nil {
		t.Fatal("invalid paired result")
	}
	cases := envCases(t)
	if len(expected) != len(cases) {
		t.Fatal("incomplete paired result")
	}
	for index, test := range cases {
		actual := ParseEnvPresenceMetadata([]byte(test.Source), []string{"KEY"})
		if expected[index]["parser_profile"] != "python_dotenv_last_binding" || expected[index]["source_state"] != actual["source_state"] || !reflect.DeepEqual(expected[index]["values"], actual["values"]) {
			t.Fatalf("paired case%d differs", index)
		}
	}
}

func TestEnvPresenceUnprovedBoundariesAndBounds(t *testing.T) {
	for _, source := range []string{"PROMPT=\"first\nKEY=synthetic-private-key\nlast\"", "KEY='unfinished", "KEY=\"a\"b\"", "PROMPT=one\rKEY=fixture", "KEY=\x00fixture", strings.Repeat("x", 256*1024+1)} {
		actual := ParseEnvPresenceMetadata([]byte(source), []string{"KEY"})
		if actual["source_state"] != "unavailable" || actual["values"] != nil {
			t.Fatal("unproved source became presence")
		}
		encoded, _ := json.Marshal(actual)
		if strings.Contains(string(encoded), "synthetic-private") {
			t.Fatal("source escaped metadata")
		}
	}
	for _, names := range [][]string{{"KEY", "KEY"}, {"bad key"}, make([]string, 257)} {
		if ParseEnvPresenceMetadata([]byte("KEY=fixture"), names)["source_state"] != "unavailable" {
			t.Fatal("invalid selection accepted")
		}
	}
}

func TestNativeYAMLNullFactIsExactAndValueFree(t *testing.T) {
	for _, value := range []string{"null", "Null", "NULL", "~", " null ", "ordinary", "true", "0", "nUlL"} {
		encoded, _ := json.Marshal(value)
		observed := ParseEnvPresenceMetadata([]byte("KEY="+string(encoded)+"\n"), []string{"KEY"})
		fact := observed["values"].(map[string]any)["KEY"].(map[string]any)
		want := value == "null" || value == "Null" || value == "NULL" || value == "~" || value == " null "
		if got, _ := fact["yaml_null"].(bool); got != want {
			t.Errorf("value %q null fact mismatch", value)
		}
	}
}
