package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestSharedComposeEnvironmentBindingTable(t *testing.T) {
	var table struct {
		SchemaVersion int `json:"schema_version"`
		Cases         []struct {
			ID       string    `json:"id"`
			Labels   []*string `json:"labels"`
			Dotenv   bool      `json:"dotenv"`
			Accepted bool      `json:"accepted"`
			Selected string    `json:"selected"`
		} `json:"cases"`
	}
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "tests", "fixtures", "compose_environment_binding.json"))
	if err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(raw, &table); err != nil {
		t.Fatal(err)
	}
	if table.SchemaVersion != 1 || len(table.Cases) != 8 {
		t.Fatal("expected shared eight-case contract")
	}
	for _, fixture := range table.Cases {
		t.Run(fixture.ID, func(t *testing.T) {
			root, engine := topologyFixture(t)
			if fixture.Dotenv {
				if err := os.WriteFile(filepath.Join(root, ".env"), []byte("INVENTED_ONLY=yes\n"), 0600); err != nil {
					t.Fatal(err)
				}
			}
			rows := []composeContainer{engine, cloneTopologyRow(engine, "admin_ui")}
			if len(fixture.Labels) != len(rows) {
				t.Fatal("two siblings required")
			}
			for i, label := range fixture.Labels {
				key := "com.docker.compose.project.environment_file"
				if label == nil {
					delete(rows[i].Config.Labels, key)
				} else {
					rows[i].Config.Labels[key] = filepath.Join(root, *label)
				}
			}
			topologyRows(t, rows...)
			bound, err := resolveComposeTopology(root)
			if !fixture.Accepted {
				if err == nil {
					t.Fatal("unsafe or unproven environment accepted")
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if _, err = bound.args("ps", "--services"); err != nil {
				t.Fatal(err)
			}
			if len(bound.envFiles) != 1 || bound.envFiles[0] != filepath.Join(root, fixture.Selected) {
				t.Fatalf("wrong explicit environment: %q", bound.envFiles)
			}
		})
	}
}
func TestFreshInstallWithoutEnvironmentRemainsSupported(t *testing.T) {
	root, _ := topologyFixture(t)
	topologyRows(t)
	bound, err := resolveComposeTopology(root)
	if err != nil {
		t.Fatal(err)
	}
	if len(bound.envFiles) != 0 {
		t.Fatal("invented environment on empty install")
	}
	if _, err = bound.args("config"); err != nil {
		t.Fatal(err)
	}
}
func TestFreshInstallGPUTruthyMatchesBoundPath(t *testing.T) {
	for _, value := range []string{"true", "TRUE", "1", "yes", "on", "false", "0", "no", "off"} {
		t.Run(value, func(t *testing.T) {
			root, _ := topologyFixture(t)
			if err := os.WriteFile(filepath.Join(root, ".env"), []byte("GPU_AVAILABLE="+value+"\n"), 0600); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(root, "docker-compose.gpu.yml"), []byte("services: {}\n"), 0600); err != nil {
				t.Fatal(err)
			}
			topologyRows(t)
			bound, err := resolveComposeTopology(root)
			if err != nil {
				t.Fatal(err)
			}
			got := containsString(bound.files, filepath.Join(root, "docker-compose.gpu.yml"))
			if got != isComposeTruthy(value) {
				t.Fatalf("fresh GPU selection=%v for %q", got, value)
			}
		})
	}
}
