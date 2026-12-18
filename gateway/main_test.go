package main

import (
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func testGateway() *gateway {
	return &gateway{c: Config{Prefix: "vs-abcdef", Bind: "127.0.0.1", Panel: 8780, Apps: map[string]int{"dockge": 5001}, Secret: "s"}, client: http.DefaultClient}
}

func TestHostExactAndSiblingRejected(t *testing.T) {
	g := testGateway()
	for _, tc := range []struct {
		host string
		ok   bool
	}{{"vs-abcdef.local:9443", true}, {"vs-abcdef-dockge.local:9443", true}, {"other-vs-abcdef.local:9443", false}, {"vs-abcdef.local.evil:9443", false}} {
		r := httptest.NewRequest("GET", "https://"+tc.host+"/", nil)
		r.TLS.ServerName = r.URL.Hostname()
		r.Host = tc.host
		_, ok := g.host(r)
		if ok != tc.ok {
			t.Errorf("host %q: got %v", tc.host, ok)
		}
	}
}

func TestAppRejectsMissingAndCrossOrigin(t *testing.T) {
	g := testGateway()
	for _, r := range []*http.Request{
		httptest.NewRequest("GET", "https://vs-abcdef-dockge.local/", nil),
		httptest.NewRequest("GET", "https://vs-abcdef-dockge.local/", strings.NewReader("")),
	} {
		r.TLS.ServerName = r.URL.Hostname()
		r.Host = "vs-abcdef-dockge.local:9443"
		rr := httptest.NewRecorder()
		g.ServeHTTP(rr, r)
		if rr.Code != http.StatusUnauthorized {
			t.Fatalf("missing cookie status %d", rr.Code)
		}
	}
	r := httptest.NewRequest("GET", "https://vs-abcdef-dockge.local/", nil)
	r.TLS.ServerName = r.URL.Hostname()
	r.Host = "vs-abcdef-dockge.local:9443"
	r.Header.Set("Origin", "https://vs-abcdef.local:9443")
	rr := httptest.NewRecorder()
	g.ServeHTTP(rr, r)
	if rr.Code != http.StatusForbidden {
		t.Fatalf("cross origin status %d", rr.Code)
	}
}

func TestAppProxyStripsSensitiveHeadersAndCookies(t *testing.T) {
	g := testGateway()
	p := g.proxy("dockge")
	r := httptest.NewRequest("GET", "https://vs-abcdef-dockge.local/", nil)
	r.TLS.ServerName = r.URL.Hostname()
	r.Host = "vs-abcdef-dockge.local:9443"
	r.Header.Set("X-VesselStack-Gateway", "attacker")
	r.Header.Set("X-Forwarded-For", "attacker")
	r.Header.Set("Origin", "https://vs-abcdef-dockge.local:9443")
	p.Rewrite(&httputil.ProxyRequest{In: r.Clone(r.Context()), Out: r})
	if r.Header.Get("X-VesselStack-Gateway") != "" || r.Header.Get("X-Forwarded-For") != "" || r.Host != "127.0.0.1:5001" {
		t.Fatal("sensitive request data was forwarded")
	}
	if r.Header.Get("Origin") != "http://127.0.0.1:5001" || r.Header.Get("X-Forwarded-Proto") != "" || r.Header.Get("X-Forwarded-Host") != "" {
		t.Fatalf("upstream origin does not match its loopback host: origin=%q proto=%q host=%q", r.Header.Get("Origin"), r.Header.Get("X-Forwarded-Proto"), r.Header.Get("X-Forwarded-Host"))
	}
	resp := &http.Response{Header: http.Header{"Set-Cookie": {"a=b; Path=/", "__Host-vs-access=x; Path=/", "c=d; Domain=.example"}}}
	if e := p.ModifyResponse(resp); e != nil {
		t.Fatal(e)
	}
	if got := resp.Header.Values("Set-Cookie"); len(got) != 1 || got[0] != "a=b; Path=/; Secure" {
		t.Fatalf("cookies %v", got)
	}
}

func TestExpiredSessionIsHelpfulAndLinksToPanel(t *testing.T) {
	g := testGateway()
	w := httptest.NewRecorder()
	g.sessionError(w, http.StatusForbidden, "Your app session ended.")
	if w.Code != http.StatusForbidden || !strings.Contains(w.Body.String(), "Sign in again") || !strings.Contains(w.Body.String(), "https://vs-abcdef.local:9443/") {
		t.Fatalf("unhelpful expired-session page: status=%d body=%q", w.Code, w.Body.String())
	}
}

func TestRejectMismatchedTLSAndWebsocketOrigin(t *testing.T) {
	g := testGateway()
	req := httptest.NewRequest("GET", "https://vs-abcdef-dockge.local:9443/", nil)
	req.TLS.ServerName = "vs-abcdef.local"
	w := httptest.NewRecorder()
	g.ServeHTTP(w, req)
	if w.Code != 421 {
		t.Fatal("expected mismatched TLS name to fail")
	}
	req.TLS.ServerName = req.URL.Hostname()
	req.Header.Set("Upgrade", "websocket")
	w = httptest.NewRecorder()
	g.ServeHTTP(w, req)
	if w.Code != 403 {
		t.Fatal("expected WebSocket without origin to fail")
	}
}

func TestSetupServesOnlyPublicFiles(t *testing.T) {
	h := bootstrap(t.TempDir(), testGateway().c)
	for _, path := range []string{"/", "/ca.key", "/config.json", "/server.key", "/api/apps"} {
		w := httptest.NewRecorder()
		h.ServeHTTP(w, httptest.NewRequest("GET", path, nil))
		if path == "/" {
			if w.Code != 200 || !strings.Contains(w.Body.String(), "https://vs-abcdef.local:9443/") {
				t.Fatal("missing secure panel address")
			}
		} else if w.Code != 404 {
			t.Fatal("unexpected setup route", path)
		}
	}
}

func TestPrivateGatewayTargets(t *testing.T) {
	dir := t.TempDir()
	c := Config{PrivateOnly: true, Bind: net.IPv4(192, 168, 1, 2).String(), Panel: 8780, Prefix: "vs-demo",
		Secret: strings.Repeat("x", 32), Apps: map[string]int{"dockge": 5001, "uptime-kuma": 3001}}
	check := func(ok bool) {
		t.Helper()
		b, _ := json.Marshal(c)
		if err := os.WriteFile(filepath.Join(dir, "config.json"), b, 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := loadConfig(dir); (err == nil) != ok {
			t.Fatalf("want valid=%t, error=%v", ok, err)
		}
	}
	check(true)
	c.Apps["extra"] = 9090
	check(false)
	delete(c.Apps, "extra")
	c.Apps["dockge"] = 9000
	check(false)
	c.Apps["dockge"] = 5001
	c.Panel = 5001
	check(false)
	c.Panel = 8780
	c.Bind = "203.0.113.12"
	check(false)
}
