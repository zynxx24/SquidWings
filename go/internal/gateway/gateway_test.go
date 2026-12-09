package gateway

import (
	"bufio"
	"compress/gzip"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// fakePython answers every proxied request with what it saw, so tests can check the forwarding rules.
func fakePython(t *testing.T) (*httptest.Server, *url.URL) {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-Seen-Host", r.Host)
		w.Header().Set("X-Seen-Xff", r.Header.Get("X-Forwarded-For"))
		w.Header().Set("X-Seen-Cf", r.Header.Get("Cf-Connecting-Ip"))
		_, _ = io.WriteString(w, "python:"+r.URL.Path)
	}))
	t.Cleanup(srv.Close)
	u, _ := url.Parse(srv.URL)
	return srv, u
}

func staticDir(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	must(t, os.MkdirAll(filepath.Join(dir, "css"), 0o755))
	must(t, os.WriteFile(filepath.Join(dir, "css", "app.css"), []byte(strings.Repeat("body { color: red; }\n", 200)), 0o644))
	must(t, os.WriteFile(filepath.Join(dir, "small.js"), []byte("let a = 1;"), 0o644))
	must(t, os.WriteFile(filepath.Join(dir, ".env"), []byte("SECRET=1"), 0o644))
	must(t, os.WriteFile(filepath.Join(filepath.Dir(dir), "outside.txt"), []byte("outside"), 0o644))
	return dir
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func request(g *Gateway, method, target, remote string, headers map[string]string) *httptest.ResponseRecorder {
	r := httptest.NewRequest(method, target, nil)
	r.RemoteAddr = remote
	for k, v := range headers {
		r.Header.Set(k, v)
	}
	w := httptest.NewRecorder()
	g.ServeHTTP(w, r)
	return w
}

func TestLocalStaticIsServedByGoWithSecurityHeaders(t *testing.T) {
	_, backend := fakePython(t)
	g := New(backend, staticDir(t))
	w := request(g, "GET", "/static/small.js", "127.0.0.1:5000", nil)
	if w.Code != 200 || w.Body.String() != "let a = 1;" {
		t.Fatalf("got %d %q", w.Code, w.Body.String())
	}
	for key, value := range SecurityHeaders {
		if got := w.Header().Get(key); got != value {
			t.Errorf("%s = %q, want %q", key, got, value)
		}
	}
	if w.Header().Get("Cache-Control") != "no-cache" {
		t.Error("static files must be revalidated so edits show without a restart")
	}
}

func TestFingerprintedStaticIsKeptButOthersAreAskedAgain(t *testing.T) {
	_, backend := fakePython(t)
	g := New(backend, staticDir(t))
	cases := map[string]string{
		"/static/small.js?v=3f9a1c07d2":   "private, max-age=31536000, immutable",
		"/static/small.js":                "no-cache",
		"/static/small.js?v=":             "no-cache",
		"/static/small.js?v=../../etc":    "no-cache",
		"/static/small.js?v=NOTHEX123456": "no-cache",
	}
	for url, want := range cases {
		w := request(g, "GET", url, "127.0.0.1:5000", nil)
		if w.Code != 200 || w.Header().Get("Cache-Control") != want {
			t.Errorf("%s: got %d %q, want %q", url, w.Code, w.Header().Get("Cache-Control"), want)
		}
	}
}

func TestRemoteAndRelayedStaticGoThroughPython(t *testing.T) {
	_, backend := fakePython(t)
	g := New(backend, staticDir(t))
	cases := map[string]struct {
		remote  string
		headers map[string]string
	}{
		"phone on the LAN":      {"192.168.1.20:4000", nil},
		"tunnel from loopback":  {"127.0.0.1:4000", map[string]string{"Cf-Connecting-Ip": "203.0.113.9"}},
		"proxy from loopback":   {"127.0.0.1:4000", map[string]string{"X-Forwarded-For": "203.0.113.9"}},
		"forwarded from loopbk": {"[::1]:4000", map[string]string{"Forwarded": "for=203.0.113.9"}},
	}
	for name, c := range cases {
		w := request(g, "GET", "/static/small.js", c.remote, c.headers)
		if !strings.HasPrefix(w.Body.String(), "python:") {
			t.Errorf("%s: served by Go, so the access PIN was skipped", name)
		}
	}
}

func TestForwardingRulesKeepRemoteClientsRemote(t *testing.T) {
	_, backend := fakePython(t)
	g := New(backend, staticDir(t))

	local := request(g, "GET", "/api/health", "127.0.0.1:5000", nil)
	if local.Header().Get("X-Seen-Xff") != "" {
		t.Errorf("a browser on this machine must reach Python unmarked, got XFF %q", local.Header().Get("X-Seen-Xff"))
	}
	if local.Header().Get("X-Seen-Host") != "example.com" {
		t.Errorf("Host must be kept for Python's host check, got %q", local.Header().Get("X-Seen-Host"))
	}

	remote := request(g, "GET", "/api/health", "192.168.1.20:4000", nil)
	if !strings.Contains(remote.Header().Get("X-Seen-Xff"), "192.168.1.20") {
		t.Errorf("a remote client must reach Python marked as forwarded, got XFF %q", remote.Header().Get("X-Seen-Xff"))
	}

	tunnel := request(g, "GET", "/api/health", "127.0.0.1:4000", map[string]string{"Cf-Connecting-Ip": "203.0.113.9", "X-Forwarded-For": "203.0.113.9"})
	if tunnel.Header().Get("X-Seen-Cf") != "203.0.113.9" || !strings.Contains(tunnel.Header().Get("X-Seen-Xff"), "203.0.113.9") {
		t.Errorf("tunnel headers must reach Python: cf=%q xff=%q", tunnel.Header().Get("X-Seen-Cf"), tunnel.Header().Get("X-Seen-Xff"))
	}
}

func TestStaticRefusesDotfilesAndEscapes(t *testing.T) {
	_, backend := fakePython(t)
	g := New(backend, staticDir(t))
	for _, target := range []string{"/static/.env", "/static/../outside.txt", "/static/%2e%2e/outside.txt", "/static/css/../../outside.txt", "/static/css"} {
		w := request(g, "GET", target, "127.0.0.1:5000", nil)
		if w.Code == 200 && !strings.HasPrefix(w.Body.String(), "python:") {
			t.Errorf("%s served %q", target, w.Body.String())
		}
	}
}

func TestAddonStaticAndWritesGoToPython(t *testing.T) {
	_, backend := fakePython(t)
	g := New(backend, staticDir(t))
	for _, c := range []struct{ method, target string }{{"GET", "/static/studio/app.js"}, {"POST", "/static/small.js"}, {"GET", "/"}} {
		if w := request(g, c.method, c.target, "127.0.0.1:5000", nil); !strings.HasPrefix(w.Body.String(), "python:") {
			t.Errorf("%s %s should go to Python", c.method, c.target)
		}
	}
}

func TestMissingStaticFileGoesToPython(t *testing.T) {
	_, backend := fakePython(t)
	g := New(backend, staticDir(t))
	if w := request(g, "GET", "/static/wifi/wifi.js", "127.0.0.1:5000", nil); !strings.HasPrefix(w.Body.String(), "python:") {
		t.Errorf("an add-on page's file (not in web/static) should come from Python, got %d %q", w.Code, w.Body.String())
	}
}

func TestGzipForLargeTextOnly(t *testing.T) {
	_, backend := fakePython(t)
	g := New(backend, staticDir(t))
	w := request(g, "GET", "/static/css/app.css", "127.0.0.1:5000", map[string]string{"Accept-Encoding": "br, gzip"})
	if w.Header().Get("Content-Encoding") != "gzip" {
		t.Fatal("large CSS should be gzipped")
	}
	compressedLen := w.Body.Len()
	zr, err := gzip.NewReader(w.Body)
	must(t, err)
	plain, _ := io.ReadAll(zr)
	if !strings.HasPrefix(string(plain), "body { color: red; }") || w.Header().Get("Content-Type") != "text/css; charset=utf-8" {
		t.Errorf("bad gzip body or type %q", w.Header().Get("Content-Type"))
	}
	if again := request(g, "GET", "/static/css/app.css", "127.0.0.1:5000", map[string]string{"Accept-Encoding": "gzip"}); again.Body.Len() != compressedLen {
		t.Error("cached gzip body differs")
	}
	if small := request(g, "GET", "/static/small.js", "127.0.0.1:5000", map[string]string{"Accept-Encoding": "gzip"}); small.Header().Get("Content-Encoding") != "" {
		t.Error("tiny files are not worth compressing")
	}
	if plainReq := request(g, "GET", "/static/css/app.css", "127.0.0.1:5000", nil); plainReq.Header().Get("Content-Encoding") != "" {
		t.Error("no gzip without Accept-Encoding")
	}
}

func TestPythonDownGivesAHelpfulError(t *testing.T) {
	dead, _ := url.Parse("http://127.0.0.1:1")
	g := New(dead, staticDir(t))
	w := request(g, "GET", "/api/health", "127.0.0.1:5000", nil)
	if w.Code != http.StatusBadGateway || !strings.Contains(w.Body.String(), "Server Python belum menjawab") {
		t.Fatalf("got %d %q", w.Code, w.Body.String())
	}
	if w.Header().Get("X-Frame-Options") != "DENY" {
		t.Error("the error page needs the security headers too")
	}
}

// A WebSocket upgrade passes through both ways (the chat page talks over /ws/chat).
func TestWebSocketUpgradeIsProxied(t *testing.T) {
	python := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Upgrade") != "websocket" {
			http.Error(w, "no upgrade", 400)
			return
		}
		conn, rw, err := w.(http.Hijacker).Hijack()
		if err != nil {
			return
		}
		defer conn.Close()
		_, _ = rw.WriteString("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
		_ = rw.Flush()
		line, _ := rw.ReadString('\n')
		_, _ = rw.WriteString("echo:" + line)
		_ = rw.Flush()
	}))
	defer python.Close()
	backend, _ := url.Parse(python.URL)
	front := httptest.NewServer(New(backend, t.TempDir()))
	defer front.Close()

	conn, err := net.Dial("tcp", strings.TrimPrefix(front.URL, "http://"))
	must(t, err)
	defer conn.Close()
	_, _ = io.WriteString(conn, "GET /ws/chat HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
	reader := bufio.NewReader(conn)
	status, _ := reader.ReadString('\n')
	if !strings.Contains(status, "101") {
		t.Fatalf("upgrade not passed through: %q", status)
	}
	for line, _ := reader.ReadString('\n'); line != "\r\n" && line != ""; line, _ = reader.ReadString('\n') {
	}
	_, _ = io.WriteString(conn, "halo\n")
	reply, _ := reader.ReadString('\n')
	if reply != "echo:halo\n" {
		t.Fatalf("frames not relayed: %q", reply)
	}
}
