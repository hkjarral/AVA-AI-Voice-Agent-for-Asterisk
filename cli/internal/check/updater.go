package check

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

var updaterImageID = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)

// This probe exercises Docker's default bridge, used by web update operations.
// It never mounts installation data or the Docker socket and never pulls an image.
func (r *Runner) checkWebUpdater() Item {
	target, err := verifiedUpdaterDockerTarget()
	if err != nil {
		return Item{Name: "Web updater startup", Status: StatusSkip, Message: "Updater daemon identity is unverified; startup was not tested", Remediation: "Run agent doctor on the installation host with its local Docker socket and checkout."}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, err := updaterDockerCommand(ctx, target, "image", "ls", "--no-trunc", "--format", "{{.ID}}", "asterisk-ai-voice-agent-updater").Output()
	if err != nil {
		return Item{Name: "Web updater startup", Status: StatusWarn, Message: "Could not inspect installed updater images", Remediation: "Check Docker access. Voice service health is reported separately."}
	}
	images := strings.Fields(string(out))
	if len(images) == 0 {
		return Item{Name: "Web updater startup", Status: StatusSkip, Message: "No installed updater image; startup was not tested", Remediation: "Prepare the updater image in Updates and rerun agent doctor."}
	}
	return probeWebUpdaterAt(target, images[0])
}

func probeWebUpdaterAt(target, image string) Item {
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
		_ = updaterDockerCommand(ctx, target, "rm", "-f", name).Run()
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	err := updaterDockerCommand(ctx, target, "run", "--rm", "--pull=never", "--name", name,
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

// Pin all probe operations to the verified socket. Environment context/TLS flags
// must not redirect a later operation after the selected context was inspected.
func updaterDockerCommand(ctx context.Context, target string, args ...string) *exec.Cmd {
	cmd := exec.CommandContext(ctx, "docker", append([]string{"--host", target}, args...)...)
	for _, entry := range os.Environ() {
		key := strings.SplitN(entry, "=", 2)[0]
		switch key {
		case "DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH":
			continue
		}
		cmd.Env = append(cmd.Env, entry)
	}
	return cmd
}

func verifiedUpdaterDockerTarget() (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	target := os.Getenv("DOCKER_HOST")
	selected := os.Getenv("DOCKER_CONTEXT")
	if selected != "" || target == "" {
		args := []string{"context", "inspect", "--format", "{{.Endpoints.docker.Host}}"}
		if selected != "" {
			args = append(args, selected)
		}
		out, err := exec.CommandContext(ctx, "docker", args...).Output()
		if err != nil {
			return "", err
		}
		target = strings.TrimSpace(string(out))
	}
	if !strings.HasPrefix(target, "unix:///") {
		return "", errors.New("requires a local unix socket")
	}
	socket, err := filepath.EvalSymlinks(strings.TrimPrefix(target, "unix://"))
	if err != nil {
		return "", err
	}
	// Resolve the checkout from the command's working directory. Do not infer
	// installation identity solely from the presence of a container named admin_ui.
	root, err := os.Getwd()
	if err != nil {
		return "", err
	}
	for {
		if _, e := os.Stat(filepath.Join(root, "admin_ui", "backend", "main.py")); e == nil {
			break
		}
		parent := filepath.Dir(root)
		if parent == root {
			return "", errors.New("installation checkout unavailable")
		}
		root = parent
	}
	root, err = filepath.EvalSymlinks(root)
	if err != nil {
		return "", err
	}
	out, err := updaterDockerCommand(ctx, target, "inspect", "admin_ui").Output()
	if err != nil {
		return "", err
	}
	var rows []struct {
		Config struct{ Labels map[string]string }
		Mounts []struct{ Source, Destination string }
	}
	if err = json.Unmarshal(out, &rows); err != nil || len(rows) != 1 {
		return "", errors.New("Admin identity unavailable")
	}
	wd, err := filepath.EvalSymlinks(rows[0].Config.Labels["com.docker.compose.project.working_dir"])
	if err != nil || wd != root || rows[0].Config.Labels["com.docker.compose.service"] != "admin_ui" {
		return "", errors.New("Admin belongs to another installation")
	}
	projectMatch, socketMatch := false, false
	for _, mount := range rows[0].Mounts {
		source, e := filepath.EvalSymlinks(mount.Source)
		if e != nil {
			continue
		}
		if mount.Destination == "/app/project" && source == root {
			projectMatch = true
		}
		if mount.Destination == "/var/run/docker.sock" && source == socket {
			socketMatch = true
		}
	}
	if !projectMatch || !socketMatch {
		return "", errors.New("Admin project or socket does not match")
	}
	return "unix://" + socket, nil
}
