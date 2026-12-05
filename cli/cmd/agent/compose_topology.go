package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/composehint"
	"gopkg.in/yaml.v3"
)

// Compose selectors are installation identity, not defaults to rediscover after
// checkout. Only inspect labels/mounts; never print container Env or config.
type composeContainer struct {
	ID     string                             `json:"Id"`
	Config struct{ Labels map[string]string } `json:"Config"`
	State  struct{ Running bool }             `json:"State"`
	Mounts []struct {
		Type, Source, Destination string
		RW                        bool
	} `json:"Mounts"`
}
type composeFileProof struct {
	path string
	info os.FileInfo
	hash [32]byte
}
type composeTopology struct {
	root, hostRoot, project string
	files, envFiles         []string
	proofs                  []composeFileProof
	selectorFiles           []string
}

var composeTopologyCommand = quietComposeMetadata
var composeLocalHostRoot = verifiedComposeHostRoot
var resolveComposeForUpdate = resolveComposeTopology
var composeArgsForUpdate = (*composeTopology).args
var composeProjectPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,199}$`)

func quietComposeMetadata(name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	// inspect output includes only selected public topology metadata. The bound
	// buffer prevents a large daemon response from consuming unbounded memory.
	var out boundedComposeOutput
	cmd.Stdout = &out
	if err := cmd.Run(); err != nil {
		return "", fmt.Errorf("Docker topology inspection failed; check access using this same Docker context")
	}
	if out.over {
		return "", fmt.Errorf("Docker topology inspection exceeded its size limit")
	}
	return strings.TrimSpace(out.String()), nil
}

type boundedComposeOutput struct {
	strings.Builder
	over bool
}

func (b *boundedComposeOutput) Write(p []byte) (int, error) {
	n := len(p)
	if b.Len()+n > 4*1024*1024 {
		b.over = true
		return n, nil
	}
	return b.Builder.Write(p)
}

const composeInspectFormat = `{"Id":{{json .Id}},"Config":{"Labels":{{json .Config.Labels}}},"State":{"Running":{{json .State.Running}}},"Mounts":{{json .Mounts}}}`

func inspectComposeContainers(ids []string) ([]composeContainer, error) {
	if len(ids) > 128 {
		return nil, fmt.Errorf("too many Compose containers to establish one installation")
	}
	if len(ids) == 0 {
		return nil, nil
	}
	for _, id := range ids {
		if !regexp.MustCompile(`^[a-f0-9]{12,64}$`).MatchString(id) {
			return nil, fmt.Errorf("invalid Docker container identity")
		}
	}
	args := append([]string{"inspect", "--format", composeInspectFormat}, ids...)
	raw, err := composeTopologyCommand("docker", args...)
	if err != nil {
		return nil, err
	}
	var rows []composeContainer
	if strings.HasPrefix(raw, "[") {
		err = json.Unmarshal([]byte(raw), &rows)
	} else {
		for _, line := range strings.Split(raw, "\n") {
			var row composeContainer
			if err = json.Unmarshal([]byte(line), &row); err != nil {
				break
			}
			rows = append(rows, row)
		}
	}
	if err != nil || len(rows) != len(ids) {
		return nil, fmt.Errorf("Docker returned incomplete Compose topology")
	}
	return rows, nil
}
func verifiedComposeHostRoot(root string) (string, error) {
	// Host CLI has direct paths. A container CLI must positively bind its own
	// checkout mount before translating daemon-host labels to local paths.
	if _, err := os.Stat("/.dockerenv"); os.IsNotExist(err) {
		return root, nil
	}
	self, err := os.Hostname()
	if err != nil {
		return "", err
	}
	rows, err := inspectComposeContainers([]string{self})
	if err != nil {
		return "", err
	}
	found := ""
	for _, m := range rows[0].Mounts {
		if m.Type == "bind" && filepath.Clean(m.Destination) == root {
			if found != "" || !filepath.IsAbs(m.Source) || filepath.Clean(m.Source) != m.Source {
				return "", fmt.Errorf("ambiguous checkout mount")
			}
			found = m.Source
		}
	}
	if found == "" {
		return "", fmt.Errorf("cannot verify this container's installation bind mount; use the host CLI from the installation folder")
	}
	return found, nil
}

const composeInspectionCommand = composehint.Inspection

func composeRefusal(reason string) error {
	return fmt.Errorf("Compose topology could not be verified: %s. No further Compose action was started. On the installation host, inspect the actual stack with: %s. Restore the recorded files or review that selection before retrying", reason, composeInspectionCommand)
}
func resolveComposeTopology(root string) (*composeTopology, error) {
	if root == "" {
		var err error
		root, err = os.Getwd()
		if err != nil {
			return nil, err
		}
	}
	absolute, err := filepath.Abs(root)
	if err != nil {
		return nil, err
	}
	real, err := filepath.EvalSymlinks(absolute)
	if err != nil || real != absolute {
		return nil, composeRefusal("the checkout path is missing or symlinked")
	}
	host, err := composeLocalHostRoot(real)
	if err != nil {
		return nil, composeRefusal(err.Error())
	}
	raw, err := composeTopologyCommand("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project")
	if err != nil {
		return nil, composeRefusal(err.Error())
	}
	rows, err := inspectComposeContainers(strings.Fields(raw))
	if err != nil {
		return nil, composeRefusal(err.Error())
	}
	rootInfo, e := os.Stat(real)
	if e != nil || !rootInfo.IsDir() || rootInfo.Mode().Perm()&0002 != 0 {
		return nil, composeRefusal("the checkout directory is writable by everyone or unavailable")
	}
	b := &composeTopology{root: real, hostRoot: host}
	var selected map[string]string
	const prefix = "com.docker.compose."
	for _, row := range rows {
		l := row.Config.Labels
		if l[prefix+"project.working_dir"] != host {
			continue
		}
		l, err = normalizedComposeLabels(l, host)
		if err != nil {
			return nil, err
		}
		if err := normalizeDefaultComposeEnvironment(l, real, host); err != nil {
			return nil, err
		}
		if !composeProjectPattern.MatchString(l[prefix+"project"]) || l[prefix+"service"] == "" {
			return nil, composeRefusal("a sibling container has incomplete ownership labels")
		}
		if selected == nil {
			selected = l
			b.project = l[prefix+"project"]
		} else {
			for _, key := range []string{"project", "project.config_files", "project.environment_file"} {
				if l[prefix+key] != selected[prefix+key] {
					return nil, composeRefusal("sibling containers disagree about project, ordered files or environment file")
				}
			}
		}
	}
	if selected != nil {
		for _, row := range rows {
			l := row.Config.Labels
			if l[prefix+"project"] == b.project && l[prefix+"project.working_dir"] != host {
				return nil, composeRefusal("the project is also claimed by another checkout")
			}
		}
		b.files, err = b.recordedPaths(selected[prefix+"project.config_files"], false)
		if err != nil {
			return nil, err
		}
		env := selected[prefix+"project.environment_file"]
		if env != "" {
			b.envFiles, err = b.recordedPaths(env, true)
			if err != nil {
				return nil, err
			}
		}
	} else if err = b.freshSelection(rows); err != nil {
		return nil, err
	}
	if selected != nil && standardComposeFiles(b.files) {
		selectedFiles := []string{}
		for _, file := range b.files {
			if filepath.Base(file) != "docker-compose.gpu.yml" {
				selectedFiles = append(selectedFiles, file)
			}
		}
		gpuValue := b.environmentSelectors()["GPU_AVAILABLE"]
		if strings.Contains(gpuValue, "$") {
			return nil, composeRefusal("GPU_AVAILABLE in the selected environment uses expansion that this CLI cannot verify; use an explicit true or false value in that file before retrying")
		}
		if isComposeTruthy(gpuValue) {
			selectedFiles = append(selectedFiles, filepath.Join(b.root, "docker-compose.gpu.yml"))
		}
		b.files = selectedFiles
	}
	for _, row := range rows {
		if row.Config.Labels[prefix+"project.working_dir"] != host || row.Config.Labels[prefix+"service"] == "admin_ui" {
			continue
		}
		for _, mount := range row.Mounts {
			if mount.Type != "bind" || !mount.RW {
				continue
			}
			for _, file := range append(append([]string{}, b.files...), b.envFiles...) {
				rel, _ := filepath.Rel(b.root, file)
				hostFile := filepath.Join(host, rel)
				delta, e := filepath.Rel(mount.Source, hostFile)
				if e == nil && delta != ".." && !strings.HasPrefix(delta, ".."+string(filepath.Separator)) {
					return nil, composeRefusal("a selected file is writable from a runtime service")
				}
			}
		}
	}
	if err = b.bindFiles(); err != nil {
		return nil, err
	}
	return b, nil
}
func (b *composeTopology) recordedPaths(raw string, env bool) ([]string, error) {
	parts := strings.Split(raw, ",")
	if len(raw) > 16384 || len(parts) > 16 {
		return nil, composeRefusal("too many recorded files")
	}
	seen := map[string]bool{}
	out := []string{}
	for _, path := range parts {
		rel, err := filepath.Rel(b.hostRoot, path)
		if path == "" || strings.ContainsAny(path, "\x00\r\n") || !filepath.IsAbs(path) || filepath.Clean(path) != path || err != nil || (rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator))) || rel == "." || seen[rel] {
			return nil, composeRefusal("a recorded file is missing, duplicated or outside the installation folder")
		}
		switch strings.Split(rel, string(filepath.Separator))[0] {
		case "data", "models", "asterisk_media", "secrets", "logs", "config", "src", "scripts", ".agent":
			return nil, composeRefusal("a selected file is inside a service-writable directory")
		}
		seen[rel] = true
		out = append(out, filepath.Join(b.root, rel))
	}
	return out, nil
}
func dotenvSelectors(path string) map[string]string {
	out := map[string]string{}
	if _, err := readComposeProof(path); err != nil {
		return out
	}
	data, err := os.ReadFile(path)
	if err != nil || len(data) > 2*1024*1024 {
		return out
	}
	for _, line := range strings.Split(string(data), "\n") {
		kv := strings.SplitN(strings.TrimSpace(line), "=", 2)
		if len(kv) == 1 && strings.TrimSpace(strings.TrimPrefix(kv[0], "export ")) == "GPU_AVAILABLE" {
			out["GPU_AVAILABLE"] = ""
		}
		if len(kv) == 2 {
			key := strings.TrimSpace(strings.TrimPrefix(kv[0], "export "))
			switch key {
			case "COMPOSE_PROJECT_NAME", "COMPOSE_FILE", "COMPOSE_ENV_FILES", "GPU_AVAILABLE":
				value := strings.TrimSpace(kv[1])
				if len(value) > 0 && (value[0] == '"' || value[0] == '\'') {
					quote := value[0]
					for i := 1; i < len(value); i++ {
						if value[i] == quote && (quote == '\'' || value[i-1] != '\\') {
							value = value[1:i]
							break
						}
					}
				} else {
					if at := strings.Index(value, " #"); at >= 0 {
						value = strings.TrimSpace(value[:at])
					}
				}

				out[key] = value
			}
		}
	}
	return out
}

// Conventional files are valid only for a fresh installation with nothing
// running for this checkout. Existing stacks must prove their recorded selection.
func (b *composeTopology) freshSelection(rows []composeContainer) error {
	selectors := dotenvSelectors(filepath.Join(b.root, ".env"))
	for _, key := range []string{"COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "COMPOSE_ENV_FILES"} {
		if value := os.Getenv(key); value != "" {
			selectors[key] = value
		}
	}
	if selectors["COMPOSE_FILE"] != "" || selectors["COMPOSE_ENV_FILES"] != "" {
		return composeRefusal("no existing sibling proves the custom Compose selectors; start the stack once with the original explicit command")
	}
	b.files = []string{filepath.Join(b.root, "docker-compose.yml")}
	for _, name := range []string{"docker-compose.override.yml", "docker-compose.override.yaml"} {
		if _, err := os.Lstat(filepath.Join(b.root, name)); err == nil {
			if len(b.files) > 1 {
				return composeRefusal("both conventional override files exist")
			}
			b.files = append(b.files, filepath.Join(b.root, name))
		}
	}
	if isComposeTruthy(selectors["GPU_AVAILABLE"]) {
		b.files = append(b.files, filepath.Join(b.root, "docker-compose.gpu.yml"))
	}
	if _, err := os.Lstat(filepath.Join(b.root, ".env")); err == nil {
		b.envFiles = []string{filepath.Join(b.root, ".env")}
	}
	b.project = selectors["COMPOSE_PROJECT_NAME"]
	if b.project == "" {
		if _, err := readComposeProof(b.files[0]); err != nil {
			return err
		}
		data, err := os.ReadFile(b.files[0])
		if err != nil {
			return composeRefusal("the standard Compose file is missing")
		}
		var model struct {
			Name string `yaml:"name"`
		}
		if len(data) > 2*1024*1024 || yaml.Unmarshal(data, &model) != nil {
			return composeRefusal("the standard Compose project cannot be read")
		}
		b.project = model.Name
		if b.project == "" {
			b.project = strings.ToLower(filepath.Base(b.hostRoot))
		}
	}
	if !composeProjectPattern.MatchString(b.project) {
		return composeRefusal("the fresh-install project name is ambiguous")
	}
	for _, row := range rows {
		if row.Config.Labels["com.docker.compose.project"] == b.project {
			return composeRefusal("the fresh-install project name is already used by another checkout")
		}
	}
	return nil
}
func readComposeProof(path string) (composeFileProof, error) {
	for parent := filepath.Dir(path); parent != filepath.Dir(parent); parent = filepath.Dir(parent) {
		info, err := os.Lstat(parent)
		if err != nil || !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
			return composeFileProof{}, composeRefusal("a selected path has an unavailable or symlinked parent")
		}
	}
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > 2*1024*1024 || info.Mode().Perm()&0002 != 0 {
		return composeFileProof{}, composeRefusal("a selected file is missing, writable by everyone or not a bounded regular file")
	}
	// Reuse the updater's no-follow, non-blocking regular-file opener.
	f, err := openPendingDockerJournal(path)
	if err != nil {
		return composeFileProof{}, composeRefusal("a selected file cannot be read")
	}
	defer f.Close()
	opened, err := f.Stat()
	if err != nil || !os.SameFile(info, opened) {
		return composeFileProof{}, composeRefusal("a selected file changed while opening")
	}
	data, err := io.ReadAll(io.LimitReader(f, 2*1024*1024+1))
	after, e := os.Lstat(path)
	if err != nil || e != nil || !os.SameFile(info, after) || info.Size() != after.Size() || !info.ModTime().Equal(after.ModTime()) || len(data) > 2*1024*1024 {
		return composeFileProof{}, composeRefusal("a selected file changed while being read")
	}
	return composeFileProof{path, info, sha256.Sum256(data)}, nil
}
func (b *composeTopology) bindFiles() error {
	b.proofs = nil
	for _, path := range append(append(append([]string{}, b.files...), b.envFiles...), b.selectorFiles...) {
		p, err := readComposeProof(path)
		if err != nil {
			return err
		}
		b.proofs = append(b.proofs, p)
	}
	return nil
}
func (b *composeTopology) args(command ...string) ([]string, error) {
	if b == nil {
		return nil, composeRefusal("no installation was bound")
	}
	for _, prior := range b.proofs {
		now, err := readComposeProof(prior.path)
		if err != nil {
			return nil, err
		}
		if !os.SameFile(prior.info, now.info) || prior.hash != now.hash || prior.info.Mode() != now.info.Mode() {
			return nil, composeRefusal("a selected file changed after inspection; review it and retry")
		}
	}
	current, err := resolveComposeTopology(b.root)
	if err != nil {
		return nil, err
	}
	if current.hostRoot != b.hostRoot || current.project != b.project || strings.Join(current.files, "\x00") != strings.Join(b.files, "\x00") || strings.Join(current.envFiles, "\x00") != strings.Join(b.envFiles, "\x00") {
		return nil, composeRefusal("the running stack's recorded selection changed; review it and retry")
	}
	args := []string{"compose", "--project-directory", b.root, "-p", b.project}
	for _, file := range b.files {
		args = append(args, "-f", file)
	}
	for _, file := range b.envFiles {
		args = append(args, "--env-file", file)
	}
	return append(args, command...), nil
}

// Tracked Compose files legitimately change at checkout, but a capacity
// profile must retain its environment through that proof refresh. Compare
// bytes, so an identical atomic backup restore does not require a new plan.
func (b *composeTopology) verifyCapacityEnvironment() error {
	selected := map[string]bool{}
	for _, path := range append(append([]string{}, b.envFiles...), b.selectorFiles...) {
		selected[path] = true
	}
	for _, before := range b.proofs {
		if !selected[before.path] {
			continue
		}
		current, err := readComposeProof(before.path)
		if err != nil {
			return err
		}
		if current.hash != before.hash {
			return composeRefusal("the environment changed the capacity profile after measurement; refresh the plan and retry the pending Docker work")
		}
	}
	return nil
}

func (ctx *updateContext) bindCompose() error {
	if ctx.compose == nil {
		b, err := resolveComposeForUpdate(ctx.repoRoot)
		if err != nil {
			return err
		}
		ctx.compose = b
	}
	return nil
}
func (ctx *updateContext) composeCommand(command ...string) (string, error) {
	if err := ctx.bindCompose(); err != nil {
		return "", err
	}
	args, err := composeArgsForUpdate(ctx.compose, command...)
	if err != nil {
		return "", err
	}
	return runDockerCommandForUpdate("docker", args...)
}

func standardComposeFiles(files []string) bool {
	if len(files) == 0 || filepath.Base(files[0]) != "docker-compose.yml" {
		return false
	}
	for _, file := range files {
		switch filepath.Base(file) {
		case "docker-compose.yml", "docker-compose.override.yml", "docker-compose.override.yaml", "docker-compose.gpu.yml":
		default:
			return false
		}
	}
	return true
}

// Recovery's own labelled temporary image/env overlay is not an operator file.
// Accept only the exact closed provenance schema already written by Admin.
func normalizedComposeLabels(original map[string]string, host string) (map[string]string, error) {
	labels := map[string]string{}
	for key, value := range original {
		labels[key] = value
	}
	key := "com.docker.compose.project.config_files"
	files := strings.Split(labels[key], ",")
	if raw, ok := labels["org.ava.recreate-recovery"]; ok {
		var proof struct {
			Version   int      `json:"version"`
			Service   string   `json:"service"`
			Transient string   `json:"transient"`
			Base      []string `json:"base_files"`
		}
		var fields map[string]json.RawMessage
		if len(raw) > 32768 || json.Unmarshal([]byte(raw), &fields) != nil || len(fields) != 4 || json.Unmarshal([]byte(raw), &proof) != nil || proof.Version != 1 || proof.Service != labels["com.docker.compose.service"] || !regexp.MustCompile(`^\.agent/recreate-recovery/recreate-[A-Za-z0-9_-]{8,64}\.yml$`).MatchString(proof.Transient) || len(proof.Base) == 0 || strings.Join(files, ",") != strings.Join(append(append([]string{}, proof.Base...), filepath.Join(host, filepath.FromSlash(proof.Transient))), ",") {
			return nil, composeRefusal("a prior recovery override has unverified provenance")
		}
		for _, name := range []string{"version", "service", "transient", "base_files"} {
			if _, ok := fields[name]; !ok {
				return nil, composeRefusal("a prior recovery override has unknown provenance fields")
			}
		}
		files = proof.Base
	}
	if standardComposeFiles(files) {
		kept := []string{}
		for _, file := range files {
			if filepath.Base(file) != "docker-compose.gpu.yml" {
				kept = append(kept, file)
			}
		}
		files = kept
	}
	labels[key] = strings.Join(files, ",")
	return labels, nil
}

func (b *composeTopology) environmentSelectors() map[string]string {
	values := map[string]string{}
	for _, path := range b.envFiles {
		for key, value := range dotenvSelectors(path) {
			values[key] = value
		}
	}
	return values
}
func isComposeTruthy(value string) bool {
	switch strings.ToLower(value) {
	case "true", "1", "yes", "on":
		return true
	}
	return false
}

func (b *composeTopology) hostCommand(command ...string) string {
	args, err := b.args(command...)
	if err != nil {
		return composeInspectionCommand
	}
	// A runner socket mount need not have the same host path/context. Do not
	// invent that selector for a command printed from inside a container.
	if _, err := os.Stat("/.dockerenv"); err == nil {
		return composeInspectionCommand
	}
	quote := func(value string) string { return "'" + strings.ReplaceAll(value, "'", "'\"'\"'") + "'" }
	words := []string{"docker"}
	for _, arg := range args {
		if arg == b.root || strings.HasPrefix(arg, b.root+string(filepath.Separator)) {
			arg = b.hostRoot + strings.TrimPrefix(arg, b.root)
		}
		words = append(words, quote(arg))
	}
	return "cd " + quote(b.hostRoot) + " && " + strings.Join(words, " ")
}

// Older Compose omitted the default environment label; explicit --env-file
// recreation adds it. Normalize each sibling before comparing labels, using
// only a verified local default and the corresponding daemon-host path.
// The caller passes normalizedComposeLabels' private copy, not raw labels.
func normalizeDefaultComposeEnvironment(labels map[string]string, localRoot, hostRoot string) error {
	const key = "com.docker.compose.project.environment_file"
	if labels[key] != "" {
		return nil
	}
	local := filepath.Join(localRoot, ".env")
	if _, err := os.Lstat(local); err != nil {
		if os.IsNotExist(err) {
			return composeRefusal("an existing stack has no recorded environment file and its default .env is missing; restore the original environment file before retrying")
		}
		return composeRefusal("the default environment file cannot be inspected")
	}
	if _, err := readComposeProof(local); err != nil {
		return err
	}
	labels[key] = filepath.Join(hostRoot, ".env")
	return nil
}
