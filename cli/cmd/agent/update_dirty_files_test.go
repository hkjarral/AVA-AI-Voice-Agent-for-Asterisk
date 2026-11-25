package main

import (
	"os"
	"os/exec"
	"reflect"
	"sort"
	"strings"
	"testing"
)

func TestGitDirtyFilesRealRepository(t *testing.T) {
	chdirTemp(t)
	git := func(args ...string) []byte {
		t.Helper()
		out, err := exec.Command("git", args...).CombinedOutput()
		if err != nil {
			t.Fatalf("git %q: %v: %s", args, err, out)
		}
		return out
	}
	write := func(name, content string) {
		t.Helper()
		if err := os.WriteFile(name, []byte(content), 0600); err != nil {
			t.Fatal(err)
		}
	}
	git("init", "-q")
	git("config", "user.name", "Fixture")
	git("config", "user.email", "fixture@example.invalid")
	names := []string{"unstaged", "staged", "both", "deleted", "rename source", " leading and trailing ", "tab\tnewline\nquote\"slash\\"}
	for _, name := range names {
		write(name, "original\n")
	}
	write(".gitignore", "ignored\n")
	git("add", "--all")
	git("commit", "-qm", "fixture")
	for _, name := range []string{"unstaged", "staged", "both", " leading and trailing ", "tab\tnewline\nquote\"slash\\"} {
		write(name, "changed\n")
	}
	git("add", "staged", "both")
	write("both", "changed again\n")
	if err := os.Remove("deleted"); err != nil {
		t.Fatal(err)
	}
	git("mv", "rename source", " rename destination \n")
	write("untracked\n name ", "note")
	write("ignored", "private")
	before := git("status", "--porcelain=v1", "-z", "--untracked-files=all")
	want := append(names, " rename destination \n")
	for _, include := range []bool{false, true} {
		expected := append([]string(nil), want...)
		if include {
			expected = append(expected, "untracked\n name ")
		}
		sort.Strings(expected)
		actual, err := gitDirtyFiles(include)
		if err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(actual, expected) {
			t.Errorf("includeUntracked=%v\ngot %q\nwant %q", include, actual, expected)
		}
	}
	after := git("status", "--porcelain=v1", "-z", "--untracked-files=all")
	if string(before) != string(after) {
		t.Fatal("inventory changed index/worktree status")
	}
}

func TestGitDirtyFilesStagedCopy(t *testing.T) {
	chdirTemp(t)
	git := func(args ...string) string {
		t.Helper()
		out, err := exec.Command("git", args...).CombinedOutput()
		if err != nil {
			t.Fatalf("git %q: %v: %s", args, err, out)
		}
		return string(out)
	}
	git("init", "-q")
	git("config", "user.name", "Fixture")
	git("config", "user.email", "fixture@example.invalid")
	git("config", "status.renames", "copies")
	original := "one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\nnine\nten\n"
	for name, content := range map[string]string{"source": original} {
		if err := os.WriteFile(name, []byte(content), 0600); err != nil {
			t.Fatal(err)
		}
	}
	git("add", "source")
	git("commit", "-qm", "fixture")
	if err := os.WriteFile("copy destination", []byte(original), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile("source", []byte(original+"eleven\n"), 0600); err != nil {
		t.Fatal(err)
	}
	git("add", "--all")
	status := git("status", "--porcelain=v1", "-z")
	if !strings.Contains(status, "C  copy destination\x00source\x00") {
		t.Fatalf("fixture did not produce a copy record: %q", status)
	}
	files, err := gitDirtyFiles(false)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(files, []string{"copy destination", "source"}) {
		t.Fatalf("copy paths: %q", files)
	}
	if after := git("status", "--porcelain=v1", "-z"); after != status {
		t.Fatal("inventory changed status")
	}
}
