// Package adminapi calls the operator-selected Admin UI using an existing session.
package adminapi

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"runtime"
	"strings"
	"time"
)

const maxResponse = 1 << 20

// DefaultTimeout bounds interactive lookups. Callers may supply their own deadline for batch operations.
const DefaultTimeout = 3 * time.Second

type Client struct {
	origin string
	token  string
	http   *http.Client
}

func FromEnvironment() (*Client, error) {
	origin := os.Getenv("AAVA_ADMIN_URL")
	if origin == "" {
		origin = "http://127.0.0.1:3003"
	}
	u, err := url.Parse(origin)
	if err != nil || u.Hostname() == "" || u.User != nil || (u.Path != "" && u.Path != "/") || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" ||
		(u.Scheme != "https" && !(u.Scheme == "http" && net.ParseIP(u.Hostname()).IsLoopback())) {
		return nil, errors.New("AAVA_ADMIN_URL must be an HTTPS origin or a loopback HTTP origin")
	}
	token := os.Getenv("AAVA_ADMIN_TOKEN")
	if path := os.Getenv("AAVA_ADMIN_TOKEN_FILE"); path != "" {
		if token != "" {
			return nil, errors.New("set only one Admin session token source")
		}
		info, err := os.Stat(path)
		if err != nil || !info.Mode().IsRegular() || (runtime.GOOS != "windows" && info.Mode().Perm()&0077 != 0) || info.Size() > 16384 {
			return nil, errors.New("AAVA_ADMIN_TOKEN_FILE must be a small private regular file")
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return nil, errors.New("cannot read Admin session token file")
		}
		token = strings.TrimSpace(string(data))
	}
	if token == "" || len(token) > 16384 || strings.ContainsAny(token, " \r\n\t") {
		return nil, errors.New("set AAVA_ADMIN_TOKEN or AAVA_ADMIN_TOKEN_FILE to a current Admin session token")
	}
	return &Client{origin: u.Scheme + "://" + u.Host, token: token, http: &http.Client{
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}, nil
}

// DoJSON sends a bounded request to one API path. Errors never contain response
// bodies, headers or underlying URLs, which may include private operator data.
func (c *Client) DoJSON(ctx context.Context, method, path string, input, output any) error {
	if _, ok := ctx.Deadline(); !ok {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, DefaultTimeout)
		defer cancel()
	}
	u, err := url.ParseRequestURI(path)
	if err != nil || !strings.HasPrefix(path, "/api/") || u.IsAbs() || u.Host != "" || strings.ContainsAny(u.Path, "\\\r\n") {
		return errors.New("invalid Admin API path")
	}
	for _, segment := range strings.Split(u.Path, "/") {
		if segment == "." || segment == ".." {
			return errors.New("invalid Admin API path")
		}
	}
	var body io.Reader
	if input != nil {
		data, err := json.Marshal(input)
		if err != nil {
			return errors.New("cannot encode Admin API request")
		}
		body = bytes.NewReader(data)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.origin+path, body)
	if err != nil {
		return errors.New("invalid Admin API request")
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Accept", "application/json")
	if input != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		if err := ctx.Err(); err != nil {
			return err
		}
		return errors.New("Admin API unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("Admin API returned HTTP %d", resp.StatusCode)
	}
	if output == nil {
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxResponse+1))
	if err != nil || len(data) > maxResponse || json.Unmarshal(data, output) != nil {
		return errors.New("invalid Admin API response")
	}
	return nil
}
