package wizard

import (
	"fmt"
	"os/exec"
	"strings"
)

// RebuildContainers rebuilds and recreates containers
func RebuildContainers(pipeline string, actions ...ComposeActions) error {
	if len(actions) != 1 || actions[0].Rebuild == nil {
		return fmt.Errorf("cannot rebuild without verified installation settings; run agent setup from the installation folder")
	}
	return actions[0].Rebuild(pipeline)
}

// GetContainerStatus checks if container is running
func GetContainerStatus(name string) (bool, error) {
	cmd := exec.Command("docker", "ps", "--format", "{{.Names}}\t{{.Status}}", "--filter", "name="+name)
	output, err := cmd.Output()
	if err != nil {
		return false, err
	}

	status := strings.TrimSpace(string(output))
	if status == "" {
		return false, nil
	}

	// Container exists and is running if output is not empty
	return strings.Contains(status, "Up"), nil
}
