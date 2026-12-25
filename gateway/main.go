package main

import (
	"context"
	"crypto/tls"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"html/template"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/exec"
	"path"
	"regexp"
	"strings"
	"time"
)

type Config struct {
	Prefix string         `json:"prefix"`
	Bind   string         `json:"bind"`
	Panel  int            `json:"panel"`
	Apps   map[string]int `json:"apps"`
	Secret string         `json:"secret"`
}
type gateway struct {
	c      Config
	client *http.Client
	dir    string
}

func loadConfig(dir string) (Config, error) {
	var c Config
	b, e := os.ReadFile(path.Join(dir, "config.json"))
	if e != nil {
		return c, e
	}
	if e = json.Unmarshal(b, &c); e != nil {
		return c, e
	}
	if !regexp.MustCompile(`^[a-z0-9][a-z0-9-]{1,28}[a-z0-9]$`).MatchString(c.Prefix) || net.ParseIP(c.Bind).To4() == nil || c.Panel < 1 || c.Panel > 65535 || len(c.Secret) < 32 {
		return c, errors.New("invalid gateway config")
	}
	for id, p := range c.Apps {
		if !regexp.MustCompile(`^[a-z0-9-]+$`).MatchString(id) || p == c.Panel || p < 1 || p > 65535 {
			return c, fmt.Errorf("invalid app %q", id)
		}
	}
	return c, nil
}
func (g *gateway) host(r *http.Request) (string, bool) {
	if r.TLS == nil || r.Host != r.TLS.ServerName+":9443" {
		return "", false
	}
	if r.Host == g.c.Prefix+".local:9443" {
		return "", true
	}
	for id := range g.c.Apps {
		if r.Host == g.c.Prefix+"-"+id+".local:9443" {
			return id, true
		}
	}
	return "", false
}

func validOrigin(r *http.Request) bool {
	origins := r.Header.Values("Origin")
	if len(origins) > 0 {
		return len(origins) == 1 && origins[0] == "https://"+r.Host
	}
	return r.Header.Get("Upgrade") == "" && (r.Method == "GET" || r.Method == "HEAD" || r.Method == "OPTIONS")
}

func (g *gateway) check(app, ticket, session string) (string, int, error) {
	body := map[string]string{"app": app}
	if ticket != "" {
		body["ticket"] = ticket
	} else {
		body["session"] = session
	}
	b, _ := json.Marshal(body)
	q, _ := http.NewRequest("POST", fmt.Sprintf("http://127.0.0.1:%d/api/gateway/check", g.c.Panel), strings.NewReader(string(b)))
	q.Host = fmt.Sprintf("127.0.0.1:%d", g.c.Panel)
	q.Header.Set("Content-Type", "application/json")
	q.Header.Set("X-VesselStack-Check", g.c.Secret)
	resp, e := g.client.Do(q)
	if e != nil {
		return "", 0, e
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return "", 0, errors.New("check denied")
	}
	var v struct {
		Session string `json:"session"`
		TTL     int    `json:"ttl"`
		OK      bool   `json:"ok"`
	}
	if e = json.NewDecoder(io.LimitReader(resp.Body, 8192)).Decode(&v); e != nil || (ticket == "" && !v.OK) || (ticket != "" && (v.Session == "" || v.TTL < 1)) {
		return "", 0, errors.New("invalid check")
	}
	return v.Session, v.TTL, nil
}
func (g *gateway) proxy(id string) *httputil.ReverseProxy {
	p := g.c.Panel
	if id != "" {
		p = g.c.Apps[id]
	}
	t, _ := url.Parse(fmt.Sprintf("http://127.0.0.1:%d", p))
	x := &httputil.ReverseProxy{Transport: upstream}
	x.Rewrite = func(pr *httputil.ProxyRequest) {
		r := pr.Out
		pr.SetURL(t)
		r.Host = t.Host
		// Homepage compares the literal Host header against the generated list.
		if p == 80 {
			r.Host = "127.0.0.1"
		}
		if r.Header.Get("Origin") != "" {
			r.Header.Set("Origin", "http://"+r.Host)
		}
		for k := range r.Header {
			lower := strings.ToLower(k)
			if strings.HasPrefix(lower, "x-forwarded-") || lower == "forwarded" || lower == "x-real-ip" ||
				(strings.HasPrefix(lower, "x-vesselstack-") && !(id == "" && (lower == "x-vesselstack-device" || lower == "x-vesselstack-token"))) {
				r.Header.Del(k)
			}
		}
		if id == "" {
			r.Header.Set("X-VesselStack-Gateway", g.c.Secret)
			// The panel sees every gateway connection as 127.0.0.1. This tells its sign-in
			// throttle which client it is; the loop above removed any copy the client sent.
			if host, _, err := net.SplitHostPort(pr.In.RemoteAddr); err == nil {
				r.Header.Set("X-VesselStack-Client", host)
			}
			r.Header.Del("Cookie")
		} else {
			cookies := r.Cookies()
			r.Header.Del("Cookie")
			for _, cookie := range cookies {
				if cookie.Name != "__Host-vs-access" {
					r.AddCookie(cookie)
				}
			}
		}
	}
	x.ModifyResponse = func(v *http.Response) error {
		for k := range v.Header {
			if strings.HasPrefix(strings.ToLower(k), "x-vesselstack-") || strings.HasPrefix(strings.ToLower(k), "access-control-") {
				v.Header.Del(k)
			}
		}
		cs := v.Header.Values("Set-Cookie")
		v.Header.Del("Set-Cookie")
		for _, c := range cs {
			l := strings.ToLower(c)
			if strings.Contains(l, "__host-vs-access") || cookieDomain.MatchString(l) {
				continue
			}
			v.Header.Add("Set-Cookie", c+"; Secure")
		}
		v.Header.Set("Cache-Control", "private, no-store")
		v.Header.Set("X-Frame-Options", "SAMEORIGIN")
		if z := v.Header.Get("Location"); z != "" {
			if u, e := url.Parse(z); e == nil && u.IsAbs() && (u.Host == t.Host || u.Hostname() == "127.0.0.1") {
				v.Header.Set("Location", u.RequestURI())
			}
		}
		return nil
	}
	return x
}

func (g *gateway) sessionError(w http.ResponseWriter, status int, message string) {
	panel := "https://" + g.c.Prefix + ".local:9443/"
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.WriteHeader(status)
	fmt.Fprintf(w, `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Sign in again</title><style>body{font:16px system-ui,sans-serif;max-width:38rem;margin:3rem auto;padding:0 1rem;color:#0a2341}a{display:inline-block;padding:.7rem 1rem;background:#005c78;color:#fff;border-radius:.5rem;text-decoration:none}p{line-height:1.5;color:#526778}</style><h1>Sign in again</h1><p>%s</p><p><a href="%s">Open the Control Panel</a></p>`, template.HTMLEscapeString(message), template.HTMLEscapeString(panel))
}

// Only connect to the selected loopback listener, even when the host uses an HTTP proxy.
var upstream = &http.Transport{
	DialContext:           (&net.Dialer{Timeout: 5 * time.Second, KeepAlive: 30 * time.Second}).DialContext,
	ResponseHeaderTimeout: 90 * time.Second, IdleConnTimeout: 60 * time.Second,
	MaxIdleConnsPerHost: 8, MaxConnsPerHost: 64,
}

var cookieDomain = regexp.MustCompile(`(?i);[[:space:]]*domain[[:space:]]*=`)
var slots = make(chan struct{}, 128)

func (g *gateway) open(w http.ResponseWriter, r *http.Request, app string) {
	if r.Method != "POST" || len(r.Header.Values("Origin")) != 1 || r.Header.Get("Origin") != "https://"+g.c.Prefix+".local:9443" || r.URL.RawQuery != "" {
		http.Error(w, "Open this app from the Control Panel.", 403)
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 2048)
	if r.ParseForm() != nil {
		http.Error(w, "Invalid request", 400)
		return
	}
	t := r.PostForm.Get("ticket")
	if t == "" || len(t) > 2048 {
		http.Error(w, "bad ticket", 400)
		return
	}
	s, ttl, e := g.check(app, t, "")
	if e != nil {
		http.Error(w, "This link expired. Open the app again from the Control Panel.", 403)
		return
	}
	http.SetCookie(w, &http.Cookie{Name: "__Host-vs-access", Value: s, Path: "/", Secure: true, HttpOnly: true, SameSite: http.SameSiteLaxMode, MaxAge: ttl})
	http.Redirect(w, r, "/", 303)
}
func (g *gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if strings.HasPrefix(r.URL.Path, "/api/gateway/") {
		http.NotFound(w, r)
		return
	}
	id, ok := g.host(r)
	if !ok {
		http.Error(w, "Use the address in the Control Panel.", http.StatusMisdirectedRequest)
		return
	}
	select {
	case slots <- struct{}{}:
		defer func() { <-slots }()
	default:
		http.Error(w, "Busy. Try again.", 503)
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	r.Body = http.MaxBytesReader(w, r.Body, 64<<20)
	if r.URL.Path == "/__vs/open" && id != "" {
		g.open(w, r, id)
		return
	}
	if u := r.Header.Get("Upgrade"); u != "" && (id == "" || !strings.EqualFold(u, "websocket")) {
		http.Error(w, "Unsupported upgrade", 400)
		return
	}
	if id == "" {
		if !validOrigin(r) {
			http.Error(w, "origin rejected", 403)
			return
		}
		if r.URL.Path == "/ca.crt" {
			http.ServeFile(w, r, path.Join(g.dir, "ca.crt"))
			return
		}
		g.proxy("").ServeHTTP(w, r)
		return
	}
	if !validOrigin(r) {
		http.Error(w, "origin rejected", 403)
		return
	}
	c, e := r.Cookie("__Host-vs-access")
	if e != nil || c.Value == "" {
		g.sessionError(w, http.StatusUnauthorized, "This app session is missing. Open the Control Panel, sign in, and choose Apps to open it again.")
		return
	}
	if _, _, e = g.check(id, "", c.Value); e != nil {
		g.sessionError(w, http.StatusForbidden, "Your app session ended. Open the Control Panel and choose Apps to sign in again.")
		return
	}
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	go func() {
		tick := time.NewTicker(20 * time.Second)
		defer tick.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
				if _, _, err := g.check(id, "", c.Value); err != nil {
					cancel()
					return
				}
			}
		}
	}()
	g.proxy(id).ServeHTTP(w, r.WithContext(ctx))
}

//go:embed setup.html
var setupPage string

func bootstrap(dir string, c Config) http.Handler {
	page := template.Must(template.New("setup").Parse(setupPage))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' https://"+c.Prefix+".local:9443; frame-ancestors 'none'")
		w.Header().Set("Cache-Control", "no-store")
		if r.Method != "GET" && r.Method != "HEAD" {
			http.Error(w, "Method not allowed", 405)
			return
		}
		switch r.URL.Path {
		case "/ca.crt":
			w.Header().Set("Content-Type", "application/x-x509-ca-cert")
			http.ServeFile(w, r, path.Join(dir, "ca.crt"))
		case "/":
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			page.Execute(w, c)
		default:
			http.NotFound(w, r)
		}
	})
}
func serve(dir string) error {
	c, e := loadConfig(dir)
	if e != nil {
		return e
	}
	cert, e := tls.LoadX509KeyPair(path.Join(dir, "server.crt"), path.Join(dir, "server.key"))
	if e != nil {
		return e
	}
	if os.Getenv("CREDENTIALS_DIRECTORY") != "" {
		names := []string{c.Prefix + ".local"}
		for id := range c.Apps {
			names = append(names, c.Prefix+"-"+id+".local")
		}
		for _, name := range names {
			cmd := exec.Command("/usr/bin/avahi-publish", "-a", "-R", name, c.Bind)
			cmd.Stderr = os.Stderr
			if err := cmd.Start(); err != nil {
				return err
			}
			go func() { err := cmd.Wait(); log.Fatalf("Local name registration stopped: %v", err) }()
		}
	}
	g := &gateway{c: c, dir: dir, client: &http.Client{Timeout: 5 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
	tlsSrv := &http.Server{Addr: net.JoinHostPort(c.Bind, "9443"), Handler: g, TLSNextProto: map[string]func(*http.Server, *tls.Conn, http.Handler){}, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 16 << 10, TLSConfig: &tls.Config{Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS12, NextProtos: []string{"http/1.1"}}}
	go func() {
		h := &http.Server{Addr: net.JoinHostPort(c.Bind, "9442"), Handler: bootstrap(dir, c), ReadHeaderTimeout: 5 * time.Second}
		if e := h.ListenAndServe(); e != nil {
			log.Fatal(e)
		}
	}()
	if os.Getenv("NOTIFY_SOCKET") != "" && os.Getenv("CREDENTIALS_DIRECTORY") != "" {
		go func() {
			if e := runGatewayReady(); e != nil {
				log.Fatal(e)
			}
			if e := systemdNotify("READY=1"); e != nil {
				log.Fatal(e)
			}
		}()
	}
	return tlsSrv.ListenAndServeTLS("", "")
}

func systemdNotify(message string) error {
	address := os.Getenv("NOTIFY_SOCKET")
	if address == "" {
		return nil
	}
	if strings.HasPrefix(address, "@") {
		address = "\x00" + address[1:]
	}
	conn, err := net.DialUnix("unixgram", nil, &net.UnixAddr{Name: address, Net: "unixgram"})
	if err != nil {
		return err
	}
	defer conn.Close()
	_, err = conn.Write([]byte(message + "\n"))
	return err
}

func runGatewayReady() error {
	cmd := exec.Command("/usr/local/libexec/vesselstack-gateway-ready")
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("secure gateway readiness failed: %w", err)
	}
	return nil
}
func main() {
	d := os.Getenv("CREDENTIALS_DIRECTORY")
	if d == "" {
		d = os.Getenv("VESSELSTACK_GATEWAY_CONFIG_DIR")
	}
	if d == "" {
		d = "/etc/vesselstack-gateway"
	}
	if e := serve(d); e != nil {
		log.Fatal(e)
	}
}
