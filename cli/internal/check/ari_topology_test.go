package check

import (
	"encoding/json"
	"os/exec"
	"strings"
	"testing"
)

// Exercise the exact embedded env probe with a simulated engine namespace.
func TestARIPlacementAdvisory(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is required for the embedded engine probe")
	}
	const entry = "127.0.0.1 localhost PBX.example. # comment\n"
	for _, tc := range []struct {
		name, host, entries, answers string
		local                        bool
	}{
		{"literal", "::1", "", "", true},
		{"localhost", "LOCALHOST.", "", "", true},
		{"local", "pbx.example", entry + "::1 pbx.example", "127.0.0.1 ::1", true},
		{"remote in engine", "pbx.example", "192.0.2.4 pbx.example", "192.0.2.4", false},
		{"mixed", "pbx.example", entry, "127.0.0.1 192.0.2.4", false},
		{"conflict", "pbx.example", entry + "192.0.2.4 pbx.example", "127.0.0.1", false},
		{"DNS only", "pbx.example", "# pbx.example", "127.0.0.1", false},
		{"no answers", "pbx.example", entry, "", false},
		{"invalid", "pbx.example", "bad pbx.example", "127.0.0.1", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			const fixture = `
import io, os, socket, sys
os.environ.clear()
os.environ["ASTERISK_HOST"] = sys.argv[1]
open = lambda *args, **kwargs: io.StringIO(sys.argv[2])
socket.getaddrinfo = lambda *args, **kwargs: [(0, 0, 0, "", (ip, 0)) for ip in sys.argv[3].split()]
`
			cmd := exec.Command(python, "-I", "-", tc.host, tc.entries, tc.answers)
			cmd.Stdin = strings.NewReader(fixture + envProbeScript(nil))
			raw, err := cmd.CombinedOutput()
			if err != nil {
				t.Fatal(err)
			}
			var env envSummary
			if err := json.Unmarshal(raw, &env); err != nil || env.AsteriskHost != tc.host || env.ARILocal != tc.local {
				t.Fatalf("unexpected engine placement, local=%v, err=%v", env.ARILocal, err)
			}
			cfg := &configSummary{AudioTransport: "externalmedia"}
			cfg.ExternalMedia.RTPHost = "127.0.0.1"
			ci := &containerInspect{}
			ci.HostConfig.NetworkMode = "bridge"
			item := new(Runner).checkAdvertiseHosts(cfg, &env, ci)
			if tc.local {
				if item.Status != StatusPass {
					t.Fatal("unexpected warning for local PBX")
				}
			} else if item.Status != StatusWarn || !strings.Contains(item.Details, "EXTERNAL_MEDIA_ADVERTISE_HOST") || !strings.Contains(item.Details, "rtp_host") {
				t.Fatal("missing remote media warnings")
			}
		})
	}
}
