package main

import (
	"bytes"
	"context"
	"strings"
	"testing"
)

type fixtureClient struct{ report connectionReport }

func (f fixtureClient) DoJSON(ctx context.Context, method, path string, in, out any) error {
	if method != "GET" || path != "/api/system/connection-check" {
		panic("unexpected request")
	}
	*out.(*connectionReport) = f.report
	return nil
}

func TestConnectionCheckUsesServerReportOrExplicitOfflineHeading(t *testing.T) {
	r := connectionReport{Checks: []connectionRow{{ID: "rtp_listening", Title: "RTP", Status: "unknown", Detail: "No observation", Source: "Engine"}}, Ports: []connectionPort{{ID: "rtp", Purpose: "RTP media", Protocol: "UDP", Port: 18100, EndPort: 18107}}}
	for _, jsonMode := range []bool{true, false} {
		var buf bytes.Buffer
		code, online := printConnectionReport(context.Background(), fixtureClient{r}, &buf, jsonMode)
		if !online || code != 0 || !strings.Contains(buf.String(), "18107") || !strings.Contains(buf.String(), "unknown") {
			t.Fatalf("%v %d %s", online, code, buf.String())
		}
		if jsonMode && !strings.HasPrefix(buf.String(), "{") {
			t.Fatal("non-JSON preamble")
		}
		buf.Reset()
		if _, online := printConnectionReport(context.Background(), fixtureClient{}, &buf, jsonMode); online {
			t.Fatal("empty response accepted")
		}
		if jsonMode && buf.Len() != 0 || !jsonMode && !strings.Contains(buf.String(), "Offline checks") {
			t.Fatalf("%q", buf.String())
		}
	}
}
