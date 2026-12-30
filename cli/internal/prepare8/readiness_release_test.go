package prepare8

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

func TestShippedReleaseManifestThroughEmbeddedReadinessReader(t *testing.T) {
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		var err error
		python, err = exec.LookPath("python3")
		if err != nil {
			t.Skip("Python3 is required for the embedded preparation protocol")
		}
	}
	manifest, err := filepath.Abs(filepath.Join("..", "..", "..", "updater", "upgrade-readiness.json"))
	if err != nil {
		t.Fatal(err)
	}
	program := ReadinessScript + `
import sys
with open(sys.argv[1], 'rb') as stream:
    raw = stream.read(MAX_BYTES + 1)
versions = dict(target_version='8.0.5', source_version='7.7.7', cli_version='7.7.6', docker_version='23.0.0', compose_version='2.0.0')
result = parse_readiness(raw, target_commit='a'*40, **versions)
assert result['state'] == 'pass' and result['account_migration'] == 'included', result
for key, bad in [('source_version','7.7.6'), ('cli_version','7.7.5'), ('docker_version','22.0.0'), ('compose_version','1.29.2')]:
    changed = dict(versions)
    changed[key] = bad
    assert parse_readiness(raw, target_commit='a'*40, **changed)['state'] == 'fail', key
for cli, state in [('7.7.7','pass'), ('8.0.5-rc1','pass'), ('8.0.4-rc1','pass'), ('8.0.3-rc1','pass'), ('8.0.2-rc1','pass'), ('8.0.1-rc1','pass'), ('8.0.0-rc1','pass'), ('8.0.0-alpha1','pass'), ('8.0.0-beta1','pass'), ('7.7.6-rc1','fail'), ('8.0.0-dev','unknown')]:
    changed = dict(versions, cli_version=cli)
    assert parse_readiness(raw, target_commit='a'*40, **changed)['state'] == state, cli
print(json.dumps(json.loads(raw)))
`
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, python, "-I", "-B", "-c", program, manifest).CombinedOutput()
	if err != nil {
		t.Fatalf("embedded shipped-readiness reader failed: %v\n%s", err, out)
	}
	var got map[string]any
	if err := json.Unmarshal(out, &got); err != nil {
		t.Fatal(err)
	}
	expected := `{"schema_version":1,"target_version":"8.0.5","min_source_version":"7.7.7","cli_min_version":"7.7.6","docker_min":"23.0.0","compose_min":"2.0.0","account_migration":{"state":"included","note_id":"account_migration_included"},"notes":[]}`
	var want map[string]any
	if err := json.Unmarshal([]byte(expected), &want); err != nil {
		t.Fatal(err)
	}
	gotJSON, _ := json.Marshal(got)
	wantJSON, _ := json.Marshal(want)
	if string(gotJSON) != string(wantJSON) {
		t.Fatalf("shipped readiness contract differs: %s", gotJSON)
	}
}
