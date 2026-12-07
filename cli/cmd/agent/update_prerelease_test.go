package main

import (
	"os"
	"testing"
)

func TestNormalizePrereleaseUpdateRefs(t *testing.T) {
	for _, x := range []struct{ ref, tag string }{
		{"v8.0.0-rc1", "v8.0.0-rc1"}, {"8.0.0-rc1", "v8.0.0-rc1"},
		{"v8.0.0-alpha1", "v8.0.0-alpha1"}, {"v8.0.0-beta2", "v8.0.0-beta2"},
		{"v7.7.7", "v7.7.7"}, {"7.7.7", "v7.7.7"}, {"feature/x", ""}, {"v8.0.0-rc1/x", ""},
		{"v8.0.0-dev", ""}, {"v8.0.0-rc1+build", ""}, {"--tags", ""}, {"v8.0.0-rc1 other", ""}, {"", ""},
	} {
		t.Run(x.ref, func(t *testing.T) {
			tag, ok := normalizeSemverTagRef(x.ref)
			if tag != x.tag || ok != (x.tag != "") {
				t.Fatalf("normalize(%q)=%q,%v; want %q", x.ref, tag, ok, x.tag)
			}
		})
	}
}

func TestGitFetchAnnotatedPrereleaseAndBranchRefs(t *testing.T) {
	initDiscardLocalChangesRepo(t)
	root, _ := os.Getwd()
	target, err := gitRevParse("HEAD")
	if err != nil {
		t.Fatal(err)
	}
	for _, tag := range []string{"v8.0.0-rc1", "v7.7.7"} {
		runLocalGit(t, "tag", "-a", tag, "-m", "Synthetic local annotated tag")
	}
	for _, branch := range []string{"feature/x", "v8.0.0-rc1/x"} {
		runLocalGit(t, "branch", branch)
	}
	origin := t.TempDir()
	runLocalGit(t, "clone", "--bare", "--no-local", root, origin)
	runLocalGit(t, "remote", "add", "origin", origin)
	for _, ref := range []string{"v8.0.0-rc1", "8.0.0-rc1", "v7.7.7"} {
		tag := ref
		if tag[0] != 'v' {
			tag = "v" + tag
		}
		runLocalGit(t, "tag", "-d", tag)
		if err := gitFetch("origin", ref); err != nil {
			t.Fatalf("fetch %q: %v", ref, err)
		}
		kind, err := runGitCmd("cat-file", "-t", "refs/tags/"+tag)
		if err != nil || kind != "tag" {
			t.Fatalf("annotation missing: %q %v", kind, err)
		}
		got, err := gitRevParse("refs/tags/" + tag + "^{commit}")
		if err != nil || got != target {
			t.Fatalf("wrong peeled commit: %q %v", got, err)
		}
		if _, err := runGitCmd("show-ref", "--verify", "--quiet", "refs/remotes/origin/"+tag); err == nil {
			t.Fatal("tag fetched as remote branch")
		}
	}
	for _, branch := range []string{"feature/x", "v8.0.0-rc1/x"} {
		if err := gitFetch("origin", branch); err != nil {
			t.Fatal(err)
		}
		got, err := gitRevParse("refs/remotes/origin/" + branch)
		if err != nil || got != target {
			t.Fatalf("branch changed classification: %q %v", got, err)
		}
	}
}

func TestGitFetchPrereleaseKeepsOptionInjectionRefusals(t *testing.T) {
	for _, x := range []struct{ remote, ref string }{{"--upload-pack=unexpected", "v8.0.0-rc1"}, {"origin other", "v8.0.0-rc1"}, {"origin", "--tags"}, {"origin", "v8.0.0-rc1\nother"}, {"origin", ""}} {
		if err := gitFetch(x.remote, x.ref); err == nil {
			t.Fatalf("accepted unsafe fetch: %#v", x)
		}
	}
}
