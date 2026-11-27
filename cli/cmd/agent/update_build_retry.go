package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"github.com/spf13/cobra"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"regexp"
	"strings"
	"time"
)

type buildRetryBinding struct {
	SourceJobID     string   `json:"source_job_id"`
	TargetSHA       string   `json:"target_sha"`
	CheckoutSHA     string   `json:"checkout_sha"`
	PendingSHA256   string   `json:"pending_sha256"`
	ServicesRebuild []string `json:"services_rebuild"`
	ServicesRestart []string `json:"services_restart"`
}
type buildRetryJob struct {
	JobID        string             `json:"job_id"`
	Type         string             `json:"type"`
	Status       string             `json:"status"`
	StartedAt    string             `json:"started_at"`
	Ref          string             `json:"ref"`
	BuildFailure *buildRetryBinding `json:"build_failure"`
	Retry        *buildRetryBinding `json:"retry"`
	Plan         struct {
		NewSHA string `json:"new_sha"`
	} `json:"plan"`
}

var retryJobID = regexp.MustCompile(`^[0-9a-f]{32}$`)
var retryHash = regexp.MustCompile(`^[0-9a-f]{64}$`)
var resolveBuildRetryTarget = queryBuildRetryTarget

func retryDigest(raw []byte) string { sum := sha256.Sum256(raw); return hex.EncodeToString(sum[:]) }
func retryBindingFromEnv() (*buildRetryBinding, error) {
	raw := os.Getenv("AAVA_UPDATE_RETRY_BINDING")
	if raw == "" {
		return nil, nil
	}
	if len(raw) > 4096 {
		return nil, errors.New("retry binding exceeds limit")
	}
	var b buildRetryBinding
	decoder := json.NewDecoder(strings.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&b); err != nil {
		return nil, errors.New("invalid failed-build retry binding")
	}
	if !retryJobID.MatchString(b.SourceJobID) || !validUpdateSHA(b.TargetSHA) || !validUpdateSHA(b.CheckoutSHA) || !retryHash.MatchString(b.PendingSHA256) || b.ServicesRestart == nil || len(b.ServicesRebuild) == 0 || len(b.ServicesRebuild) > 3 || len(b.ServicesRestart) > 3 {
		return nil, errors.New("incomplete failed-build retry binding")
	}
	seen := map[string]bool{}
	for _, s := range append(append([]string{}, b.ServicesRebuild...), b.ServicesRestart...) {
		if seen[s] || (s != "ai_engine" && s != "admin_ui" && s != "local_ai_server") {
			return nil, errors.New("ambiguous failed-build retry components")
		}
		seen[s] = true
	}
	return &b, nil
}
func readBuildRetryFile(path string, limit int64) ([]byte, error) {
	f, err := openPendingDockerJournal(path)
	if err != nil {
		return nil, errors.New("failed-build retry evidence unavailable")
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Size() > limit {
		return nil, errors.New("failed-build retry evidence is not bounded regular data")
	}
	raw, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil || int64(len(raw)) > limit {
		return nil, errors.New("failed-build retry evidence exceeds bound")
	}
	return raw, nil
}

type retryRuntimeService struct {
	Container string `json:"container"`
	Image     string `json:"image"`
	Health    string `json:"health"`
}

const retryHealthProbe = "\nimport http.client, json, os, sys\nport = int(os.environ.get(sys.argv[1]) or sys.argv[2])\nconn = http.client.HTTPConnection('127.0.0.1', port, timeout=2)\nconn.request('GET', '/health')\nresponse = conn.getresponse()\npayload = json.loads(response.read(131073))\nprint('healthy' if response.status == 200 and payload.get('status') == 'healthy' else 'unhealthy')\n"

var checkRetryRuntime = verifyRetryRuntime

func verifyRetryRuntime(root string, expected map[string]*retryRuntimeService) error {
	if expected["ai_engine"] == nil || len(expected) > 3 {
		return errors.New("retry refused: prior runtime identity unavailable")
	}
	bound, err := resolveComposeForUpdate(root)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	read := func(args ...string) (string, error) {
		cmd := exec.CommandContext(ctx, "docker", args...)
		cmd.Dir = root
		out, err := cmd.Output()
		if len(out) > 4096 {
			return "", errors.New("runtime observation exceeds limit")
		}
		return strings.TrimSpace(string(out)), err
	}
	composeRead := func(args ...string) (string, error) {
		argv, err := composeArgsForUpdate(bound, args...)
		if err != nil {
			return "", err
		}
		return read(argv...)
	}
	names, err := composeRead("ps", "--status", "running", "--services")
	if err != nil {
		return errors.New("retry refused: running services cannot be verified")
	}
	present := map[string]bool{}
	for _, name := range strings.Fields(names) {
		if name == "ai_engine" || name == "admin_ui" || name == "local_ai_server" {
			present[name] = true
		}
	}
	if len(present) != len(expected) {
		return errors.New("retry refused: running service set changed")
	}
	for name, want := range expected {
		if !present[name] || want == nil || !retryHash.MatchString(want.Container) || !regexp.MustCompile(`^sha256:[0-9a-f]{64}$`).MatchString(want.Image) || want.Health != "healthy" {
			return errors.New("retry refused: prior runtime was not verified healthy")
		}
		id, e := composeRead("ps", "-q", name)
		if e != nil || id != want.Container {
			return errors.New("retry refused: running container changed")
		}
		actual, e := read("inspect", "--format", `{{.Image}} {{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}unknown{{end}}`, id)
		if e == nil && actual == want.Image+" true unknown" && (name == "ai_engine" || name == "admin_ui") {
			envName, defaultPort := "HEALTH_BIND_PORT", "15000"
			if name == "admin_ui" {
				envName, defaultPort = "UVICORN_PORT", "3003"
			}
			health, probeErr := read("exec", id, "python3", "-c", retryHealthProbe, envName, defaultPort)
			if probeErr == nil && health == "healthy" {
				actual = want.Image + " true healthy"
			}
		}
		if e != nil || actual != want.Image+" true healthy" {
			return errors.New("retry refused: image or health changed or is unknown; inspect recovery")
		}
	}
	return nil
}
func validateBuildRetry(root string, b *buildRetryBinding, head, ref, currentJobID string) error {
	if b == nil {
		return nil
	}
	if head != b.CheckoutSHA || head != b.TargetSHA {
		return errors.New("retry refused: checkout differs from failed build target")
	}
	if _, tag := normalizeSemverTagRef(ref); !tag {
		branch, err := gitCurrentBranch()
		if err != nil || branch != ref {
			return errors.New("retry refused: checkout branch changed")
		}
	}
	jobs := filepath.Join(root, ".agent", "updates", "jobs")
	raw, err := readBuildRetryFile(filepath.Join(jobs, b.SourceJobID+".json"), 256*1024)
	if err != nil {
		return err
	}
	var job buildRetryJob
	if json.Unmarshal(raw, &job) != nil || job.JobID != b.SourceJobID || job.Type != "update" || job.Status != "failed" || job.BuildFailure == nil || job.Ref != ref || job.Plan.NewSHA != b.TargetSHA {
		return errors.New("retry refused: source is not the recorded failed image build")
	}
	// Decode positive runtime evidence separately from the exact public binding.
	var recorded struct {
		BuildFailure struct {
			OldHealthy    bool `json:"old_services_healthy"`
			SettingsMatch bool `json:"settings_match"`
			TargetOnDisk  bool `json:"target_on_disk"`
		} `json:"build_failure"`
	}
	if json.Unmarshal(raw, &recorded) != nil || !recorded.BuildFailure.OldHealthy || !recorded.BuildFailure.SettingsMatch || !recorded.BuildFailure.TargetOnDisk {
		return errors.New("retry refused: unchanged healthy installation was not verified; inspect recovery")
	}
	ancestor := job
	visited := map[string]bool{b.SourceJobID: true}
	for failed := 1; ancestor.Retry != nil; failed++ {
		if failed >= 3 {
			return errors.New("Three failed build retries have been recorded. Stop retrying; inspect the log and use Rollback only if its saved source is available")
		}
		prior := *ancestor.Retry
		if !retryJobID.MatchString(prior.SourceJobID) || visited[prior.SourceJobID] {
			return errors.New("retry refused: ambiguous retry lineage")
		}
		visited[prior.SourceJobID] = true
		identity := prior.SourceJobID
		prior.SourceJobID = b.SourceJobID
		if !reflect.DeepEqual(prior, *b) {
			return errors.New("retry refused: changed retry lineage")
		}
		previous, err := readBuildRetryFile(filepath.Join(jobs, identity+".json"), 256*1024)
		if err != nil {
			return err
		}
		ancestor = buildRetryJob{}
		if json.Unmarshal(previous, &ancestor) != nil || ancestor.JobID != identity || ancestor.Type != "update" || ancestor.Status != "failed" {
			return errors.New("retry refused: missing failed ancestor")
		}
		if ancestor.BuildFailure == nil {
			return errors.New("retry refused: ancestor build evidence unavailable")
		}
		priorEvidence := *ancestor.BuildFailure
		priorEvidence.SourceJobID = b.SourceJobID
		if !reflect.DeepEqual(priorEvidence, *b) {
			return errors.New("retry refused: ancestor build evidence changed")
		}
	}
	var runtime struct {
		BuildFailure struct {
			After struct {
				Services map[string]*retryRuntimeService `json:"services"`
			} `json:"after"`
		} `json:"build_failure"`
	}
	if json.Unmarshal(raw, &runtime) != nil {
		return errors.New("retry refused: runtime evidence unavailable")
	}
	if err := checkRetryRuntime(root, runtime.BuildFailure.After.Services); err != nil {
		return err
	}
	evidence := *job.BuildFailure
	evidence.SourceJobID = b.SourceJobID
	if !reflect.DeepEqual(evidence, *b) {
		return errors.New("retry refused: reviewed failure binding changed")
	}
	raw, err = readBuildRetryFile(pendingDockerPath(root), 16384)
	if err != nil {
		return err
	}
	pending, err := readPendingDockerActions(root)
	if err != nil || pending == nil || retryDigest(raw) != b.PendingSHA256 || pending.TargetSHA != b.TargetSHA || !reflect.DeepEqual(pending.Rebuild, b.ServicesRebuild) || !reflect.DeepEqual(pending.Restart, b.ServicesRestart) {
		return errors.New("retry refused: pending build journal was superseded or completed")
	}
	started, err := time.Parse(time.RFC3339, job.StartedAt)
	if err != nil {
		return errors.New("retry refused: source job chronology unknown")
	}
	directory, err := os.Open(jobs)
	if err != nil {
		return err
	}
	defer directory.Close()
	entries, err := directory.ReadDir(1001)
	if (err != nil && err != io.EOF) || len(entries) > 1000 {
		return errors.New("retry refused: update history exceeds bounded verification")
	}
	ownFound := currentJobID == ""
	for _, entry := range entries {
		if !strings.HasSuffix(entry.Name(), ".json") || entry.Name() == b.SourceJobID+".json" {
			continue
		}
		raw, err := readBuildRetryFile(filepath.Join(jobs, entry.Name()), 256*1024)
		if err != nil {
			return err
		}
		var other buildRetryJob
		if json.Unmarshal(raw, &other) != nil {
			return errors.New("retry refused: update history is ambiguous")
		}
		if currentJobID != "" && entry.Name() == currentJobID+".json" {
			if other.JobID != currentJobID || other.Retry == nil || !reflect.DeepEqual(*other.Retry, *b) || (other.Status != "starting" && other.Status != "running") {
				return errors.New("retry refused: reservation changed")
			}
			ownFound = true
			continue
		}
		when, err := time.Parse(time.RFC3339, other.StartedAt)
		if err != nil || !when.Before(started) {
			return errors.New("retry refused: a newer update or rollback supersedes this failure")
		}
	}
	if !ownFound {
		return errors.New("retry refused: reservation missing")
	}
	return nil
}
func validateBuildRetryPlan(ctx *updateContext, b *buildRetryBinding) error {
	if b == nil {
		return nil
	}
	if ctx.oldSHA != b.CheckoutSHA || ctx.newSHA != b.TargetSHA || !reflect.DeepEqual(sortedKeys(ctx.servicesToRebuild), b.ServicesRebuild) || !reflect.DeepEqual(sortedKeys(ctx.servicesToRestart), b.ServicesRestart) {
		return errors.New("retry refused: target or planned components changed")
	}
	return nil
}
func createBuildRetryAnchor(b *buildRetryBinding) error {
	id := os.Getenv("AAVA_UPDATE_JOB_ID")
	if id == "" {
		return nil
	}
	if !retryJobID.MatchString(id) {
		return errors.New("invalid retry reservation identity")
	}
	branch := "aava-pre-update-" + id
	if exists, err := gitLocalBranchExists(branch); err != nil {
		return err
	} else if exists {
		sha, err := gitRevParse("refs/heads/" + branch)
		if err != nil || sha != b.CheckoutSHA {
			return errors.New("retry recovery anchor already belongs to another source")
		}
		return nil
	}
	_, err := runGitCmd("branch", branch, b.CheckoutSHA)
	return err
}

func queryBuildRetryTarget(remote, ref string) (string, error) {
	full := "refs/heads/" + ref
	if tag, ok := normalizeSemverTagRef(ref); ok {
		full = "refs/tags/" + tag
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, "git", "-c", "safe.directory="+gitSafeDirectory, "ls-remote", "--exit-code", remote, full, full+"^{}")
	command.Env = append(os.Environ(), "GIT_TERMINAL_PROMPT=0")
	out, err := command.Output()
	if err != nil {
		return "", errors.New("retry refused: current remote target cannot be verified")
	}
	found := ""
	peeled := ""
	count := 0
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		fields := strings.Fields(line)
		if len(fields) != 2 || !validUpdateSHA(fields[0]) {
			return "", errors.New("retry refused: ambiguous remote target")
		}
		count++
		switch fields[1] {
		case full:
			found = fields[0]
		case full + "^{}":
			peeled = fields[0]
		default:
			return "", errors.New("retry refused: ambiguous remote target")
		}
	}
	if count > 2 || found == "" {
		return "", errors.New("retry refused: remote target unavailable")
	}
	if peeled != "" {
		found = peeled
	}
	return found, nil
}
func checkBuildRetryRemote(b *buildRetryBinding, remote, ref string) error {
	if b == nil {
		return nil
	}
	sha, err := resolveBuildRetryTarget(remote, ref)
	if err != nil {
		return err
	}
	if sha != b.TargetSHA {
		return errors.New("retry refused: requested ref moved since the failed build; use a new update preview")
	}
	return nil
}
func init() {
	rootCmd.AddCommand(&cobra.Command{Use: "update-retry-check", Hidden: true, RunE: func(cmd *cobra.Command, args []string) error {
		b, err := retryBindingFromEnv()
		if err != nil {
			return err
		}
		if b == nil {
			return errors.New("a failed-build retry binding is required")
		}
		root, err := gitShowTopLevel()
		if err != nil {
			return err
		}
		head, err := gitRevParse("HEAD")
		if err != nil {
			return err
		}
		ref := os.Getenv("AAVA_UPDATE_REF")
		remote := os.Getenv("AAVA_UPDATE_REMOTE")
		if remote == "" {
			remote = "origin"
		}
		if err := validateBuildRetry(root, b, head, ref, os.Getenv("AAVA_UPDATE_JOB_ID")); err != nil {
			return err
		}
		return checkBuildRetryRemote(b, remote, ref)
	}})
}
