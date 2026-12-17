package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"testing"
)

func TestGatewayLaunchFormSessionAndInvalidation(t *testing.T) {
	var mu sync.Mutex
	validTickets := map[string]bool{"launch-ticket": true}
	validSessions := map[string]bool{}
	panel := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body struct {
			App     string `json:"app"`
			Ticket  string `json:"ticket"`
			Session string `json:"session"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil || r.URL.Path != "/api/gateway/check" || r.Header.Get("X-VesselStack-Check") != "gateway-secret" {
			http.Error(w, "denied", http.StatusForbidden)
			return
		}
		mu.Lock()
		defer mu.Unlock()
		if body.Ticket != "" && validTickets[body.Ticket] && body.App == "dockge" {
			delete(validTickets, body.Ticket)
			validSessions["session-cookie"] = true
			_ = json.NewEncoder(w).Encode(map[string]any{"session": "session-cookie", "ttl": 600})
			return
		}
		if body.Session != "" && body.App == "dockge" && validSessions[body.Session] {
			_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
			return
		}
		http.Error(w, "denied", http.StatusForbidden)
	}))
	defer panel.Close()
	panelURL, _ := url.Parse(panel.URL)
	panelPort, _ := strconv.Atoi(panelURL.Port())

	app := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/" {
			http.NotFound(w, r)
			return
		}
		w.WriteHeader(http.StatusOK)
		_, _ = io.WriteString(w, "dockge reached")
	}))
	defer app.Close()
	appURL, _ := url.Parse(app.URL)
	appPort, _ := strconv.Atoi(appURL.Port())

	g := &gateway{c: Config{Prefix: "vs-demo", Panel: panelPort, Apps: map[string]int{"dockge": appPort}, Secret: "gateway-secret"}, client: http.DefaultClient}
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		g.ServeHTTP(w, r)
	}))
	server.StartTLS()
	defer server.Close()
	actual := server.Listener.Addr().String()
	transport := &http.Transport{
		Proxy:           nil,
		TLSClientConfig: &tls.Config{InsecureSkipVerify: true, ServerName: "vs-demo-dockge.local"},
		DialContext: func(_ctx context.Context, _network, _address string) (net.Conn, error) {
			return net.Dial("tcp", actual)
		},
	}
	g.client = &http.Client{Transport: &http.Transport{Proxy: nil}}

	form := url.Values{"ticket": {"launch-ticket"}}
	req, err := http.NewRequest(http.MethodPost, "https://vs-demo-dockge.local:9443/__vs/open", strings.NewReader(form.Encode()))
	if err != nil {
		t.Fatal(err)
	}
	req.Host = "vs-demo-dockge.local:9443"
	req.Header.Set("Origin", "https://vs-demo.local:9443")
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	client := &http.Client{Transport: transport, CheckRedirect: func(_ *http.Request, _ []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusSeeOther {
		body, _ := io.ReadAll(resp.Body)
		t.Fatalf("launch status = %d, want %d, body=%q", resp.StatusCode, http.StatusSeeOther, body)
	}
	cookies := resp.Cookies()
	if len(cookies) != 1 || cookies[0].Name != "__Host-vs-access" || cookies[0].Value != "session-cookie" {
		t.Fatalf("launch cookies = %#v", cookies)
	}

	get, _ := http.NewRequest(http.MethodGet, "https://vs-demo-dockge.local:9443/", nil)
	get.Host = "vs-demo-dockge.local:9443"
	get.Header.Set("Origin", "https://vs-demo-dockge.local:9443")
	get.AddCookie(cookies[0])
	resp, err = client.Do(get)
	if err != nil {
		t.Fatal(err)
	}
	if resp.StatusCode != http.StatusOK {
		resp.Body.Close()
		t.Fatalf("app status = %d, want 200", resp.StatusCode)
	}
	resp.Body.Close()

	mu.Lock()
	validSessions["session-cookie"] = false
	mu.Unlock()
	resp, err = client.Do(get)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("invalidated session status = %d, want 403", resp.StatusCode)
	}
}
