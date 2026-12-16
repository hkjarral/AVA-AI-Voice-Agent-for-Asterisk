package check

import (
	"context"
	"crypto/rand"
	"fmt"
	"os/exec"
	"regexp"
	"strings"
	"time"
)

var updaterImageID = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)

// This probe exercises Docker's default bridge, used by web update operations.
// It never mounts installation data or the Docker socket and never pulls an image.
func (r *Runner) checkWebUpdater() Item {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "docker", "image", "ls", "--no-trunc", "--format", "{{.ID}}", "asterisk-ai-voice-agent-updater").Output()
	if err != nil {
		return Item{Name: "Web updater startup", Status: StatusWarn, Message: "Could not inspect installed updater images", Remediation: "Check Docker access. Voice service health is reported separately."}
	}
	images := strings.Fields(string(out))
	if len(images) == 0 {
		return Item{Name: "Web updater startup", Status: StatusSkip, Message: "No installed updater image; startup was not tested", Remediation: "Prepare the updater image in Updates and rerun agent doctor."}
	}
	return probeWebUpdater(images[0])
}

func probeWebUpdater(image string) Item {
	item := Item{Name: "Web updater startup"}
	if !updaterImageID.MatchString(image) {
		item.Status, item.Message = StatusWarn, "Installed updater image identity is unavailable"
		return item
	}
	var nonce [12]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		item.Status, item.Message = StatusWarn, "Could not allocate updater probe identity"
		return item
	}
	name := fmt.Sprintf("aava-doctor-updater-%x", nonce)
	// Cleanup has its own deadline, including when run timed out after creation.
	defer func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = exec.CommandContext(ctx, "docker", "rm", "-f", name).Run()
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	err := exec.CommandContext(ctx, "docker", "run", "--rm", "--pull=never", "--name", name,
		"--network", "bridge", "--memory", "32m", "--cpus", "0.25", "--pids-limit", "16", "--read-only", "--cap-drop=ALL", "--security-opt", "no-new-privileges",
		"--entrypoint", "/bin/true", image).Run()
	if err != nil {
		item.Status, item.Message = StatusWarn, "Web updater startup probe failed"
		item.Remediation = "Inspect Docker container-start errors, bridge availability and the installed image entrypoint. Do not restart Docker during active calls. Voice service health is reported separately."
		if ctx.Err() != nil {
			item.Message = "Web updater startup probe timed out"
		}
		return item
	}
	item.Status, item.Message = StatusPass, "Installed updater image starts on the Docker bridge"
	item.Details = "Startup only; release discovery, mounts and update authorization are checked by Admin."
	return item
}
