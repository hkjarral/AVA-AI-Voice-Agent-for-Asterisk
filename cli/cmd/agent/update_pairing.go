package main

import (
	"fmt"
	"strings"

	"gopkg.in/yaml.v3"
)

const engineTrustTarget = "/var/lib/ava-engine-trust"

var readComposeForPairingUpdate = func(root, rev string) (string, error) {
	if !validUpdateSHA(rev) {
		return "", fmt.Errorf("invalid update revision")
	}
	return runCmd("git", "-C", root, "show", rev+":docker-compose.yml")
}

// Check the versioned Compose manifests, not the operator's arbitrary host paths.
// A paired upgrade is needed exactly once when the two trust mounts first appear.
func requiresEngineTrust(contents string) (bool, error) {
	var compose struct {
		Services map[string]struct{ Volumes []any }
	}
	if err := yaml.Unmarshal([]byte(contents), &compose); err != nil {
		return false, fmt.Errorf("cannot inspect engine pairing in the update's Compose file")
	}
	for _, svc := range []string{"admin_ui", "ai_engine"} {
		found := false
		for _, entry := range compose.Services[svc].Volumes {
			switch v := entry.(type) {
			case string:
				parts := strings.Split(v, ":")
				found = len(parts) >= 2 && parts[0] == "engine_trust" && parts[1] == engineTrustTarget
			case map[string]any:
				found = v["source"] == "engine_trust" && v["target"] == engineTrustTarget
			}
			if found {
				break
			}
		}
		if !found {
			return false, nil
		}
	}
	return true, nil
}

func detectPairingTransition(root, base, target string) (bool, error) {
	required := func(revision string) (bool, error) {
		text, err := readComposeForPairingUpdate(root, revision)
		if err != nil {
			return false, fmt.Errorf("could not inspect engine trust mounts at the selected revision")
		}
		return requiresEngineTrust(text)
	}
	after, err := required(target)
	if err != nil || !after {
		return false, err
	}
	before, err := required(base)
	return !before, err
}

func (ctx *updateContext) includesAdmin() bool {
	return updateIncludeUI || ctx.pairingTransition
}
