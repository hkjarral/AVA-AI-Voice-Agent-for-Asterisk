package main

import (
	"fmt"
	"os/exec"
	"strings"

	"gopkg.in/yaml.v3"
)

const engineTrustTarget = "/var/lib/ava-engine-trust"

var readComposeForPairingUpdate = func(root, rev string) (string, error) {
	if !validUpdateSHA(rev) {
		return "", fmt.Errorf("invalid update revision")
	}
	// Git 1.8.3 on supported older hosts has no -C option. Keep cwd local
	// to this command; changing the process directory would race other work.
	command := exec.Command("git", "show", rev+":docker-compose.yml")
	command.Dir = root
	output, err := command.Output()
	return strings.TrimSpace(string(output)), err
}

// Check the versioned Compose manifests, not the operator's arbitrary host paths.
// A paired upgrade is needed exactly once when the two trust mounts first appear.
func pairingFeatures(contents string) (uint8, error) {
	var compose struct {
		Services map[string]struct{ Volumes []any }
	}
	if err := yaml.Unmarshal([]byte(contents), &compose); err != nil {
		return 0, fmt.Errorf("cannot inspect pairing volumes in the update's Compose file")
	}
	mounted := func(svc, source, target string) bool {
		for _, entry := range compose.Services[svc].Volumes {
			switch v := entry.(type) {
			case string:
				parts := strings.Split(v, ":")
				if len(parts) >= 2 && parts[0] == source && parts[1] == target {
					return true
				}
			case map[string]any:
				if v["source"] == source && v["target"] == target {
					return true
				}
			}
		}
		return false
	}
	var result uint8
	if mounted("admin_ui", "engine_trust", engineTrustTarget) && mounted("ai_engine", "engine_trust", engineTrustTarget) {
		result |= 1
	}
	if mounted("admin_ui", "phone_trust", "/var/lib/ava-phone-trust") && mounted("ai_engine", "phone_trust", "/var/lib/ava-phone-trust") && mounted("ai_engine", "engine_phone_private", "/var/lib/ava-engine-private") {
		result |= 2
	}
	return result, nil
}

func detectPairingTransition(root, base, target string) (bool, error) {
	features := func(revision string) (uint8, error) {
		text, err := readComposeForPairingUpdate(root, revision)
		if err != nil {
			return 0, fmt.Errorf("could not inspect pairing mounts at the selected revision")
		}
		return pairingFeatures(text)
	}
	after, err := features(target)
	if after == 0 || err != nil {
		return false, err
	}
	before, err := features(base)
	return after&^before != 0, err
}

func (ctx *updateContext) includesAdmin() bool {
	return updateIncludeUI || ctx.pairingTransition
}
