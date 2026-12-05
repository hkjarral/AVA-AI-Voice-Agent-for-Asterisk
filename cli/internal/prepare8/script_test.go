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

func TestEmbeddedCensusUsesCanonicalBytesAndRealReadOnlyProtocol(t *testing.T) {
	source, err := os.ReadFile("report.py")
	if err != nil || string(source) != Script {
		t.Fatal("embedded preparation source differs")
	}
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		python, err = exec.LookPath("python3")
		if err != nil {
			t.Skip("Python3 is required for the embedded worker protocol")
		}
	}
	path := filepath.Join(t.TempDir(), "agents.db")
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	// Fixture setup is separate from the real worker; the worker never creates a
	// schema. Required columns come from the embedded source, not another rule.
	setup := "__name__='fixture'\n" + Script + `
c=sqlite3.connect(sys.argv[1])
columns=','.join(name+(' INTEGER' if name in ('is_active','is_default') else ' TEXT') for name in sorted(REQUIRED_AGENT_COLUMNS))
c.execute('CREATE TABLE agents('+columns+')')
c.execute("INSERT INTO agents(slug,is_active,is_default) VALUES('fixture',1,1)")
c.commit();c.close()
`
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", setup, path)
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	if err := command.Run(); err != nil {
		t.Fatal("synthetic database setup failed", err)
	}
	command = exec.CommandContext(ctx, python, "-I", "-B", "-c", Script,
		"--agents", path, "--checked-at", "2026-11-27T12:00:00Z")
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	output, err := command.Output()
	if err != nil || len(output) > 16384 {
		t.Fatal("embedded worker protocol failed", err)
	}
	var result struct {
		SchemaVersion int `json:"schema_version"`
		Observation   struct {
			State  string         `json:"state"`
			Reason string         `json:"reason"`
			Counts map[string]int `json:"counts"`
		} `json:"observation"`
	}
	if json.Unmarshal(output, &result) != nil || result.SchemaVersion != 1 ||
		result.Observation.State != "pass" || result.Observation.Reason != "agents_readable" ||
		result.Observation.Counts["agents"] != 1 {
		t.Fatal("embedded worker did not report the synthetic census")
	}
}
