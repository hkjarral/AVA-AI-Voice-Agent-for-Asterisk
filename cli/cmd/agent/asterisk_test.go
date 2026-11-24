package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestAsteriskCommandsOnlyInvokeFixedLocalModule(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("POSIX executable fixture")
	}
	directory := t.TempDir()
	if err := os.WriteFile(filepath.Join(directory, "docker"), []byte("#!/bin/sh\nprintf '%s\\n' \"$@\"\ncat\n"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", directory+string(os.PathListSeparator)+os.Getenv("PATH"))
	for _, tc := range []struct {
		args   []string
		suffix string
	}{
		{[]string{"setup", "--test-extension", "0091", "--agent", "desk"}, "setup --test-extension=0091 --agent=desk"},
		{[]string{"setup", "--remove-test-extension"}, "setup --remove-test-extension"},
		{[]string{"status"}, "status"}, {[]string{"setup", "--yes"}, "setup --yes"}, {[]string{"undo"}, "undo"},
	} {
		c := newAsteriskCommand()
		var stdout bytes.Buffer
		c.SetIn(strings.NewReader("fixture input\n"))
		c.SetOut(&stdout)
		c.SetErr(&stdout)
		c.SetArgs(tc.args)
		if err := c.ExecuteContext(context.Background()); err != nil {
			t.Fatal(err)
		}
		got := strings.Join(strings.Fields(stdout.String()), " ")
		want := "exec -i -u appuser admin_ui python -m services.pbx_console " + tc.suffix + " fixture input"
		if got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
	cmd := newAsteriskCommand()
	cmd.SetArgs([]string{"setup", "unexpected"})
	if err := cmd.Execute(); err == nil {
		t.Fatal("unexpected argument accepted")
	}
}
