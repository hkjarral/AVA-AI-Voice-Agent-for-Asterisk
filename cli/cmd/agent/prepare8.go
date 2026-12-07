package main

import (
	"bufio"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/prepare8"
	"github.com/spf13/cobra"
	"gopkg.in/yaml.v3"
)

var preparationCommand = executePreparation
var preparationTarget = readPreparationTargetVersion
var preparationLimit = 65 * time.Second
var preparationSHA = regexp.MustCompile(`^[0-9a-f]{40}$`)
var preparationName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,127}$`)

type preparationOptions struct {
	AcquireLease                       func() (func(), error)
	Root, Operation, Ref, Commit, Mode string
	OwnBackup, SkipPrepare             bool
	JobID, RecordID                    string
	ExitCode                           int
}

type preparationResult struct {
	SchemaVersion int             `json:"schema_version"`
	Kind          string          `json:"kind"`
	OK            bool            `json:"ok"`
	Detail        string          `json:"detail"`
	Value         json.RawMessage `json:"value"`
}

type preparationAdmission struct {
	JobID        string `json:"job_id"`
	RecordID     string `json:"record_id"`
	TargetCommit string `json:"target_commit"`
	SourceCommit string `json:"source_commit"`
	Skipped      bool   `json:"preparation_skipped"`
	BackupState  string `json:"backup_state"`
	HostOwned    bool   `json:"-"`
	ReleaseLease func() `json:"-"`
}

func executePreparation(options preparationOptions) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(context.Background(), preparationLimit)
	defer cancel()
	bundle, err := os.MkdirTemp("", "ava-prepare8-")
	if err != nil {
		return nil, errors.New("preparation is unavailable")
	}
	defer os.RemoveAll(bundle)
	for name, contents := range prepare8.Bundle() {
		if err := os.WriteFile(filepath.Join(bundle, name), []byte(contents), 0600); err != nil {
			return nil, errors.New("preparation is unavailable")
		}
	}
	args := []string{"-I", "-B", filepath.Join(bundle, "host.py"), "--project", options.Root,
		"--operation", options.Operation, "--target-ref", options.Ref,
		"--cli-version", strings.TrimPrefix(version, "v"), "--mode", options.Mode}
	if options.Commit != "" {
		args = append(args, "--target-sha", options.Commit)
	}
	if options.OwnBackup {
		args = append(args, "--own-backup")
	}
	if options.SkipPrepare {
		args = append(args, "--skip-prepare")
	}
	if options.JobID != "" {
		args = append(args, "--job-id", options.JobID)
	}
	if options.RecordID != "" {
		args = append(args, "--record-id", options.RecordID)
	}
	if options.Operation == "finish" {
		args = append(args, "--exit-code", strconv.Itoa(options.ExitCode))
	}
	var inherited *os.File
	if (options.Operation == "admit" || options.Operation == "runner") && options.JobID != "" {
		inherited = inheritedPreparationControl()
		if inherited != nil {
			defer inherited.Close()
			observed, err := inherited.Stat()
			named, namedErr := os.Lstat(filepath.Join(options.Root, ".agent", "updates", "control.lock"))
			if err != nil || namedErr != nil || !observed.Mode().IsRegular() || !os.SameFile(observed, named) {
				return nil, errors.New("cannot verify the update control lease")
			}
			args = append(args, "--control-fd", "3")
		}
	}
	command := exec.CommandContext(ctx, "python3", args...)
	if inherited != nil {
		command.ExtraFiles = []*os.File{inherited}
	}
	stop := configurePreparationProcess(command)
	defer stop()
	command.WaitDelay = time.Second
	stdin, err := command.StdinPipe()
	if err != nil {
		return nil, errors.New("preparation is unavailable")
	}
	stdout, err := command.StdoutPipe()
	if err != nil {
		return nil, errors.New("preparation is unavailable")
	}
	// Adapter messages contain private source bytes; stderr is never surfaced.
	command.Stderr = io.Discard
	if err := command.Start(); err != nil {
		return nil, errors.New("Python 3 is required for Prepare for 8.0")
	}
	finished := false
	defer func() {
		_ = stdin.Close()
		if !finished {
			stop()
			_ = command.Wait()
		}
	}()
	scanner := bufio.NewScanner(stdout)
	scanner.Buffer(make([]byte, 65536), 2*1024*1024)
	var result *preparationResult
	requests := 0
	for scanner.Scan() {
		line := scanner.Bytes()
		var request struct {
			SchemaVersion int    `json:"schema_version"`
			Kind          string `json:"kind"`
		}
		if json.Unmarshal(line, &request) != nil || request.SchemaVersion != 1 {
			return nil, errors.New("preparation is unavailable")
		}
		if request.Kind == "result" {
			if result != nil || len(line) > 32768 {
				return nil, errors.New("preparation is unavailable")
			}
			var parsed preparationResult
			if json.Unmarshal(line, &parsed) != nil {
				return nil, errors.New("preparation is unavailable")
			}
			result = &parsed
			continue
		}
		requests++
		if result != nil || requests > 280 {
			return nil, errors.New("preparation is unavailable")
		}
		var response map[string]any
		var err error
		if request.Kind == "acquire_update_lock" {
			// Deliver a definite refusal before waiting for the child's durable
			// job cleanup. Returning here would kill it and orphan starting.
			granted := false
			if options.AcquireLease != nil {
				_, acquisitionErr := options.AcquireLease()
				granted = acquisitionErr == nil
			}
			response = map[string]any{"ok": granted}
		} else {
			response, err = preparationAdapter(line)
		}
		if err != nil {
			return nil, errors.New("preparation is unavailable")
		}
		encoded, err := json.Marshal(response)
		if err != nil || len(encoded) > 512*1024 {
			return nil, errors.New("preparation is unavailable")
		}
		if _, err := stdin.Write(append(encoded, '\n')); err != nil {
			return nil, errors.New("preparation is unavailable")
		}
	}
	_ = stdin.Close()
	err = command.Wait()
	finished = true
	if ctx.Err() != nil {
		return nil, errors.New("preparation timed out; check the server and try again")
	}
	if scanner.Err() != nil || result == nil {
		return nil, errors.New("preparation is unavailable")
	}
	if !result.OK {
		// Only the canonical child creates fixed operator copy. Bound it before display.
		if len(result.Detail) > 512 || strings.ContainsAny(result.Detail, "\r\n") {
			return nil, errors.New("preparation is unavailable")
		}
		return nil, errors.New(result.Detail)
	}
	if err != nil {
		return nil, errors.New("preparation is unavailable")
	}
	return result.Value, nil
}

func preparationAdapter(raw []byte) (map[string]any, error) {
	var request struct {
		Kind        string             `json:"kind"`
		Source      string             `json:"source"`
		Names       []string           `json:"names"`
		Main        string             `json:"main"`
		Local       string             `json:"local"`
		Environment map[string]*string `json:"environment"`
	}
	if err := json.Unmarshal(raw, &request); err != nil {
		return nil, err
	}
	if request.Kind == "process_presence" {
		if len(request.Names) > 256 || len(request.Environment) > len(request.Names) {
			return nil, errors.New("too many names")
		}
		result := map[string]any{}
		for _, name := range request.Names {
			if !preparationName.MatchString(name) || result[name] != nil {
				return nil, errors.New("invalid name")
			}
			value, found := request.Environment[name]
			state := "unset"
			fact := map[string]any{}
			if found && value != nil {
				state = "empty"
				if *value != "" {
					state = "nonempty"
					fact["nonblank"] = prepare8.ScalarNonblank(*value)
					fact["yaml_value"] = prepare8.YAMLValueClass(*value)
					fact["yaml_quoted_safe"] = prepare8.YAMLQuotedSafe(*value)
					if fact["yaml_value"] == "null" {
						fact["yaml_null"] = true
					}
				}
			}
			fact["state"] = state
			result[name] = fact
		}
		return result, nil
	}
	if request.Kind == "health_listener" {
		return preparationHealthListener(request.Main, request.Local, request.Environment)
	}
	data, err := base64.StdEncoding.DecodeString(request.Source)
	if err != nil || len(data) > 1024*1024 {
		return nil, errors.New("invalid source")
	}
	switch request.Kind {
	case "credential_paths":
		var document map[string]any
		if err := yaml.Unmarshal(data, &document); err != nil {
			return nil, err
		}
		result := map[string]any{}
		providers, _ := document["providers"].(map[string]any)
		if len(providers) > 1000 {
			return nil, errors.New("too many providers")
		}
		for name, entry := range providers {
			fields, _ := entry.(map[string]any)
			selected := map[string]any{}
			for _, field := range []string{"api_key_file", "agent_id_file", "credentials_path"} {
				if value, found := fields[field]; found {
					selected[field] = value
				}
			}
			if len(selected) > 0 {
				result[name] = selected
			}
		}
		return result, nil
	case "yaml_metadata":
		return prepare8.ParseYAMLMetadata(data), nil
	case "context_metadata":
		return prepare8.ParseExternalContextMetadata(data), nil
	case "env_metadata":
		return prepare8.ParseEnvPresenceMetadata(data, request.Names), nil
	default:
		return nil, errors.New("invalid request")
	}
}

func preparationHealthListener(main, local string, environment map[string]*string) (map[string]any, error) {
	merged := map[string]any{}
	for _, encoded := range []string{main, local} {
		raw, err := base64.StdEncoding.DecodeString(encoded)
		if err != nil || len(raw) > 1024*1024 {
			return nil, errors.New("invalid listener source")
		}
		var document map[string]any
		if err := yaml.Unmarshal(raw, &document); err != nil {
			return nil, err
		}
		if block, exists := document["health"]; exists {
			if block == nil {
				merged = map[string]any{}
				continue
			}
			fields, ok := block.(map[string]any)
			if !ok {
				return nil, errors.New("invalid listener")
			}
			for key, value := range fields {
				if value == nil {
					delete(merged, key)
				} else {
					merged[key] = value
				}
			}
		}
	}
	var host any = "127.0.0.1"
	var port any = 15000
	if value, ok := merged["host"]; ok {
		host = value
	}
	if value, ok := merged["port"]; ok {
		port = value
	}
	if value := environment["HEALTH_BIND_HOST"]; value != nil {
		host = *value
	}
	if value := environment["HEALTH_BIND_PORT"]; value != nil {
		port = *value
	}
	if host != "127.0.0.1" && host != "0.0.0.0" {
		return nil, errors.New("unsupported listener")
	}
	number, ok := port.(int)
	if text, stringPort := port.(string); stringPort {
		var err error
		number, err = strconv.Atoi(strings.TrimSpace(text))
		ok = err == nil
	}
	if !ok || number < 1 || number > 65535 {
		return nil, errors.New("invalid listener")
	}
	return map[string]any{"port": number}, nil
}

func readPreparationTargetVersion(root, commit string) (int, error) {
	if !preparationSHA.MatchString(commit) {
		return 0, errors.New("cannot verify update target")
	}
	raw, err := executePreparation(preparationOptions{Root: root, Operation: "target", Ref: "main", Commit: commit, Mode: "advanced"})
	if err != nil {
		return 0, errors.New("cannot verify selected update version")
	}
	var value struct {
		Version string `json:"version"`
	}
	if json.Unmarshal(raw, &value) != nil {
		return 0, errors.New("cannot verify selected update version")
	}
	parts := strings.Split(value.Version, ".")
	if len(parts) != 3 {
		return 0, errors.New("cannot verify selected update version")
	}
	return strconv.Atoi(parts[0])
}

func prepareMajorUpdate(root, ref, commit string) (*preparationAdmission, error) {
	major, err := preparationTarget(root, commit)
	if err != nil {
		return nil, err
	}
	if major < 8 {
		return nil, nil
	}
	if major > 8 {
		return nil, errors.New("this updater does not support the selected future major release")
	}
	if updatePlan {
		return nil, nil
	}
	// The 7.x census is a bridge into 8. Existing 8.x installations retain
	// normal update safety; a future major still requires explicit admission.
	sourceCommand := exec.Command("git", "-c", "safe.directory="+root, "rev-parse", "HEAD")
	sourceCommand.Dir = root
	sourceOutput, sourceErr := sourceCommand.Output()
	if sourceErr != nil {
		return nil, errors.New("cannot verify the current update source")
	}
	sourceMajor, sourceErr := preparationTarget(root, strings.TrimSpace(string(sourceOutput)))
	if sourceErr != nil {
		return nil, errors.New("cannot verify the current update source")
	}
	if sourceMajor == 8 && major == 8 {
		return nil, nil
	}
	if envBool("AAVA_UPDATE_FORCE_ACTIVE_CALLS") {
		return nil, errors.New("the active-call override is not available for major updates")
	}
	options := preparationOptions{Root: root, Operation: "admit", Ref: ref, Commit: commit, Mode: "advanced", OwnBackup: updateOwnBackup, SkipPrepare: updateSkipPrepare}
	if ref == "main" {
		options.Mode = "main"
	}
	options.JobID = strings.TrimSpace(os.Getenv("AAVA_UPDATE_JOB_ID"))
	options.RecordID = strings.TrimSpace(os.Getenv("AAVA_UPDATE_PREP_RECORD_ID"))
	if options.JobID != "" {
		options.Operation = "runner"
		options.Mode = strings.TrimSpace(os.Getenv("AAVA_UPDATE_PREP_MODE"))
		if options.Mode != "stable" && options.Mode != "main" && options.Mode != "advanced" {
			return nil, errors.New("cannot verify the reserved preparation source")
		}
	}
	if options.JobID != "" && options.RecordID == "" {
		return nil, errors.New("run Prepare for 8.0 before this update")
	}
	var lease func()
	options.AcquireLease = func() (func(), error) {
		if lease != nil {
			return nil, errors.New("duplicate lease request")
		}
		var err error
		lease, err = acquireUpdateLock(root)
		return lease, err
	}
	value, err := preparationCommand(options)
	if err != nil {
		if lease != nil {
			lease()
		}
		return nil, err
	}
	var admission preparationAdmission
	if json.Unmarshal(value, &admission) != nil || !preparationSHA.MatchString(admission.TargetCommit) || admission.TargetCommit != commit || !preparationSHA.MatchString(admission.SourceCommit) || !regexp.MustCompile(`^[0-9a-f]{32}$`).MatchString(admission.JobID) || !regexp.MustCompile(`^[0-9a-f]{32}$`).MatchString(admission.RecordID) {
		if lease != nil {
			lease()
		}
		return nil, errors.New("update admission is unconfirmed; check Recent Runs before continuing")
	}
	admission.HostOwned = options.JobID == ""
	admission.ReleaseLease = lease
	return &admission, nil
}

func checkMajorUpdateCalls() error {
	count, reachable, err := queryActiveCallsForUpdate()
	if err != nil || !reachable || count != 0 {
		return errors.New("major update refused: AVA must confirm zero active calls; wait for calls to finish, then check again")
	}
	return nil
}

func init() {
	var ref string
	var jsonOutput bool
	command := &cobra.Command{Use: "prepare-8", Short: "Check this server before an AVA 8.0 upgrade", Args: cobra.NoArgs, RunE: func(cmd *cobra.Command, args []string) error {
		root, err := gitShowTopLevel()
		if err != nil {
			return err
		}
		commit := ""
		normalized, isTag := normalizeSemverTagRef(ref)
		if isTag {
			ref = normalized
		}
		// Resolve the same fetched branch/tag that update will apply, never a
		// possibly stale local branch with the same display name.
		if gitFetch(updateRemote, ref) == nil {
			revision := updateRemote + "/" + ref
			if isTag {
				revision = ref
			}
			commit, _ = gitRevParse(revision + "^{commit}")
		}
		mode := "advanced"
		if ref == "main" {
			mode = "main"
		}
		value, err := preparationCommand(preparationOptions{Root: root, Operation: "report", Ref: ref, Commit: commit, Mode: mode})
		if err != nil {
			return err
		}
		if jsonOutput {
			fmt.Fprintln(cmd.OutOrStdout(), string(value))
			return nil
		}
		var result struct {
			Items []struct {
				ID, State, Reason string
				Actions           []string
			}
			Backup struct {
				State string `json:"state"`
			} `json:"backup"`
			CanRecord bool `json:"can_record"`
		}
		if json.Unmarshal(value, &result) != nil {
			return errors.New("preparation is unavailable")
		}
		fmt.Fprintln(cmd.OutOrStdout(), "Prepare for AVA 8.0")
		titles := map[string]string{"server": "Server", "ownership": "File ownership", "accounts": "Admin accounts", "config_agents": "Agents and settings", "active_calls": "Calls", "backup": "Recovery backup", "target": "AVA 8.0 release"}
		states := map[string]string{"pass": "Ready", "attention": "Needs action", "fail": "Needs action", "not_observed": "Not checked", "not_checked": "Not checked"}
		unavailable := false
		configurationAdvisory := false
		for _, item := range result.Items {
			title, known := titles[item.ID]
			if !known {
				return errors.New("preparation is unavailable")
			}
			state, known := states[item.State]
			if !known {
				return errors.New("preparation is unavailable")
			}
			fmt.Fprintf(cmd.OutOrStdout(), "%s: %s\n", title, state)
			if item.ID == "target" && item.Reason == "target_readiness_unavailable" {
				unavailable = true
			}
			if item.ID == "config_agents" && item.State != "pass" {
				configurationAdvisory = true
			}
			for _, action := range item.Actions {
				if action == "account_migration_included" {
					fmt.Fprintln(cmd.OutOrStdout(), "After the upgrade, sign in with your existing recovery admin account, change its password when prompted, then create and sign in with a named administrator account. No account changes are needed before the upgrade.")
				}
				if action == "account_migration_not_included" {
					fmt.Fprintln(cmd.OutOrStdout(), "8.0 keeps your current admin account; create a named user for each person after the upgrade.")
				}
			}
		}
		if configurationAdvisory {
			fmt.Fprintln(cmd.OutOrStdout(), "Agents and settings is advisory in AVA 8.0.0 and does not block this upgrade. AVA 8.0 validates your settings when it starts; if it cannot, restore with your recovery backup.")
		}
		if result.Backup.State != "verified" {
			fmt.Fprintln(cmd.OutOrStdout(), "AVA full backup requires Python 3.6 or newer with a working SQLite module on the AVA host. AVA cannot verify the host Python prerequisite from this check.")
			fmt.Fprintln(cmd.OutOrStdout(), "Run this read-only command in your SSH session on the AVA host before using AVA backup. If it fails, install host Python with its SQLite module or use your own backup or snapshot; AVA does not verify that alternative.")
			fmt.Fprintln(cmd.OutOrStdout(), `python3 -I -S -B -c 'import sys
sqlite_ok = False
try:
 import sqlite3
 connection = sqlite3.connect(":memory:")
 sqlite_ok = connection.execute("SELECT 1").fetchone() == (1,)
 connection.close()
except Exception:
 pass
ok = sys.version_info >= (3, 6) and sqlite_ok
print("Host Python: " + sys.version.split()[0] + "; SQLite module: " + ("working" if sqlite_ok else "unavailable"))
print("AVA full-backup prerequisite: " + ("met" if ok else "not met"))
sys.exit(0 if ok else 1)'`)
			fmt.Fprintln(cmd.OutOrStdout(), "You have not verified a backup. If the upgrade fails, you may not be able to go back.")
		}
		if unavailable {
			fmt.Fprintln(cmd.OutOrStdout(), "AVA 8.0 is not available yet.")
		} else if !result.CanRecord {
			fmt.Fprintln(cmd.OutOrStdout(), "Resolve the items needing action, then check again.")
		}
		return nil
	}}
	command.Flags().StringVar(&ref, "ref", "v8.0.0", "Exact update source to check")
	command.Flags().BoolVar(&jsonOutput, "json", false, "Print the bounded preparation report as JSON")
	rootCmd.AddCommand(command)
}
