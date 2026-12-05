package main

import (
	"fmt"
	"io"
	"os"
	"strings"
	"testing"
)

// Release tags are annotated, so `git rev-parse <tag>` names the tag object,
// not the commit the update must check out and verify.
func TestGitRevParseCommitPeelsAnnotatedTag(t *testing.T) {
	initDiscardLocalChangesRepo(t)
	head, err := gitRevParse("HEAD")
	if err != nil {
		t.Fatal(err)
	}
	runLocalGit(t, "tag", "-a", "v9.9.9", "-m", "release")
	runLocalGit(t, "tag", "lightweight")
	runLocalGit(t, "branch", "-M", "main")

	tagObject, err := gitRevParse("v9.9.9")
	if err != nil {
		t.Fatal(err)
	}
	if tagObject == head {
		t.Fatal("fixture tag is not annotated")
	}
	for _, ref := range []string{"v9.9.9", "lightweight", "main", head} {
		commit, err := gitRevParseCommit(ref)
		if err != nil {
			t.Fatalf("%s: %v", ref, err)
		}
		if commit != head {
			t.Fatalf("%s resolved to %s, want commit %s", ref, commit, head)
		}
	}
}

func TestUpdateToAnnotatedTagResolvesCommit(t *testing.T) {
	_, base, target := initRecoveryUpdateRepo(t)
	runLocalGit(t, "tag", "-a", "v7.7.6", "-m", "release", target)
	runLocalGit(t, "push", "origin", "v7.7.6")
	if tagObject, _ := gitRevParse("v7.7.6"); tagObject == target {
		t.Fatal("fixture tag is not annotated")
	}
	withDockerActionState(t, "ai_engine\n", map[string]bool{})
	preflightTarget := ""
	oldPreflight := checkUpdateResources
	checkUpdateResources = func(_ string, _ []string, _ string, newSHA string, _ bool, _ *resourcePreflightReport) error {
		if newSHA != "" {
			preflightTarget = newSHA
		}
		return nil
	}
	t.Cleanup(func() { checkUpdateResources = oldPreflight })
	updateRef, updateBackupID = "v7.7.6", "annotated-tag"

	stdout := os.Stdout
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	os.Stdout = writer
	runErr := runUpdate()
	os.Stdout = stdout
	writer.Close()
	output, _ := io.ReadAll(reader)
	reader.Close()
	if runErr != nil {
		t.Fatalf("%v\n%s", runErr, output)
	}
	if preflightTarget != target {
		t.Fatalf("preflight received %q, want commit %s", preflightTarget, target)
	}
	if head, _ := gitRevParse("HEAD"); head != target {
		t.Fatalf("HEAD is %s, want %s", head, target)
	}
	summary := fmt.Sprintf("Updated: %s -> %s", shortSHA(base), shortSHA(target))
	if !strings.Contains(string(output), summary) {
		t.Fatalf("summary missing %q:\n%s", summary, output)
	}
}
