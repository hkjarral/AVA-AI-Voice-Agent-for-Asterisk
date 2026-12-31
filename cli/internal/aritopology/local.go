// Package aritopology classifies ARI endpoints for diagnostics only.
package aritopology

import (
	"bufio"
	"context"
	"io"
	"net"
	"net/netip"
	"os"
	"strings"
	"time"
)

// Local mirrors Admin's advisory check. Never grant helper access from this result.
func Local(host string) bool {
	host = strings.ToLower(strings.TrimSpace(host))
	if host == "" || host == "localhost" || host == "localhost." || host == "[::1]" {
		return true
	}
	if addr, err := netip.ParseAddr(host); err == nil {
		return addr.IsLoopback()
	}
	f, err := os.Open("/etc/hosts")
	if err != nil {
		return false
	}
	defer f.Close()
	return pinned(host, f, net.DefaultResolver.LookupNetIP)
}

func normalize(name string) string {
	return strings.TrimSuffix(strings.ToLower(strings.TrimSpace(name)), ".")
}

func pinned(host string, entries io.Reader, lookup func(context.Context, string, string) ([]netip.Addr, error)) bool {
	matched := false
	scanner := bufio.NewScanner(entries)
	for scanner.Scan() {
		line, _, _ := strings.Cut(scanner.Text(), "#")
		fields := strings.Fields(line)
		if len(fields) < 2 {
			continue
		}
		for _, alias := range fields[1:] {
			if normalize(alias) != normalize(host) {
				continue
			}
			addr, err := netip.ParseAddr(fields[0])
			if err != nil || !addr.IsLoopback() {
				return false
			}
			matched = true
		}
	}
	if !matched || scanner.Err() != nil {
		return false
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	ips, err := lookup(ctx, "ip", host)
	if err != nil || len(ips) == 0 {
		return false
	}
	for _, ip := range ips {
		if !ip.IsLoopback() {
			return false
		}
	}
	return true
}
