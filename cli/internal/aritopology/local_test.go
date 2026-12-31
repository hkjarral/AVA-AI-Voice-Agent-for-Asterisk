package aritopology

import (
	"context"
	"net/netip"
	"strings"
	"testing"
)

func TestLocalLiterals(t *testing.T) {
	for host, want := range map[string]bool{"": true, "LOCALHOST.": true, "::1": true, "127.0.0.2": true, "10.0.0.2": false, "0.0.0.0": false, "::": false} {
		if Local(host) != want {
			t.Errorf("unexpected topology for %q", host)
		}
	}
}

func TestPinned(t *testing.T) {
	const entry = "127.0.0.1 localhost PBX.EXAMPLE. # comment\n"
	for _, tc := range []struct {
		name, entries, answers string
		want, resolve          bool
	}{
		{"alias", entry + "::1 pbx.example", "127.0.0.1 ::1", true, true},
		{"mixed resolution", entry, "127.0.0.1 192.0.2.4", false, true},
		{"missing result", entry, "", false, true},
		{"DNS only", "127.0.0.1 local # pbx.example", "127.0.0.1", false, false},
		{"conflict", entry + "10.0.0.2 pbx.example", "127.0.0.1", false, false},
		{"bad mapping", "bad pbx.example", "127.0.0.1", false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			called := false
			got := pinned("pbx.example", strings.NewReader(tc.entries), func(ctx context.Context, network, host string) ([]netip.Addr, error) {
				called = true
				if _, ok := ctx.Deadline(); !ok || host != "pbx.example" || network != "ip" {
					t.Fatal("expected bounded lookup of the alias")
				}
				var ips []netip.Addr
				for _, s := range strings.Fields(tc.answers) {
					ips = append(ips, netip.MustParseAddr(s))
				}
				return ips, nil
			})
			if got != tc.want || called != tc.resolve {
				t.Fatalf("local=%v lookup=%v", got, called)
			}
		})
	}
}
