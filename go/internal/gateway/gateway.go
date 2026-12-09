// Package gateway is the Go front of SquidWings during the move from Python (docs/GO_MIGRATION.md).
//
// It answers what is already written in Go and passes everything else, WebSockets and
// Server-Sent Events included, to the Python server on an internal loopback port.
//
// Security rule carried over from brain/security/web_access.py (is_local_request): a request
// counts as "this machine" only when it comes from loopback and no proxy or tunnel relayed it.
// Anything else reaches Python marked as forwarded, so the access PIN still applies to it.
package gateway

import (
	"bytes"
	"compress/gzip"
	"fmt"
	"io/fs"
	"log"
	"mime"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/zynxx24/SquidWings/go/internal/mabar"
)

// DefaultCSP and SecurityHeaders mirror brain/security/headers.py (DEFAULT_CSP, DEFAULT_HEADERS).
const DefaultCSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; " +
	"img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ws: wss:; media-src 'self' blob:; " +
	"object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"

var SecurityHeaders = map[string]string{
	"X-Content-Type-Options":       "nosniff",
	"X-Frame-Options":              "DENY",
	"X-XSS-Protection":             "0",
	"Referrer-Policy":              "no-referrer",
	"Permissions-Policy":           "accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), microphone=(self), payment=(), usb=()",
	"Cross-Origin-Opener-Policy":   "same-origin",
	"Cross-Origin-Resource-Policy": "same-origin",
	"Content-Security-Policy":      DefaultCSP,
}

// forwardedHeaders mirrors FORWARDED_HEADERS in brain/security/web_access.py.
var forwardedHeaders = []string{"Cf-Connecting-Ip", "Cf-Ray", "X-Forwarded-For", "X-Forwarded-Host", "Forwarded", "X-Real-Ip"}

// addonStatic are served by Python only while the add-on is switched on (web/server.py app.mount).
// Other add-ons' pages (addon.json "page") mount their own /static/<name>/ in Python; a file that is not
// in staticDir goes to Python too, so those work without a gateway change.
var addonStatic = []string{"/static/trading/", "/static/studio/", "/static/ide/"}

// compressible content types get gzip; images, fonts (woff2) and media are compressed already.
var compressible = map[string]bool{".css": true, ".js": true, ".html": true, ".svg": true, ".json": true, ".txt": true, ".map": true}

const (
	gzipMinBytes   = 1024
	gzipCacheLimit = 256
)

// Gateway serves the static files itself and proxies the rest to Python.
type Gateway struct {
	staticDir string
	backend   *url.URL
	rooms     *mabar.Hub
	proxy     *httputil.ReverseProxy
	gz        *gzipCache
}

// New makes a gateway for the Python server at backend, with the chat page's files in staticDir
// (web/static in the repo).
func New(backend *url.URL, staticDir string) *Gateway {
	g := &Gateway{staticDir: staticDir, backend: backend, rooms: mabar.NewHub(), gz: newGzipCache(gzipCacheLimit)}
	g.proxy = &httputil.ReverseProxy{
		Rewrite:       func(pr *httputil.ProxyRequest) { rewrite(pr, backend) },
		FlushInterval: -1, // stream SSE and long answers as they come
		ErrorHandler:  backendDown,
	}
	return g
}

func (g *Gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == gameSocket {
		g.serveGameSocket(w, r)
		return
	}
	if g.servesStatic(r) {
		g.serveStatic(w, r)
		return
	}
	g.proxy.ServeHTTP(w, r)
}

// servesStatic: core /static files for a browser on this machine. A remote browser goes through
// Python so the access PIN guards it the same way it guards every other path.
func (g *Gateway) servesStatic(r *http.Request) bool {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		return false
	}
	if !strings.HasPrefix(r.URL.Path, "/static/") {
		return false
	}
	for _, prefix := range addonStatic {
		if strings.HasPrefix(r.URL.Path, prefix) {
			return false
		}
	}
	return IsLocal(r)
}

// IsLocal reports whether a request comes from this machine and was not relayed by a proxy or tunnel.
func IsLocal(r *http.Request) bool {
	if !isLoopback(clientHost(r.RemoteAddr)) {
		return false
	}
	for _, name := range forwardedHeaders {
		if r.Header.Get(name) != "" {
			return false
		}
	}
	return true
}

func clientHost(remoteAddr string) string {
	host, _, err := net.SplitHostPort(remoteAddr)
	if err != nil {
		return remoteAddr
	}
	return host
}

func isLoopback(host string) bool {
	if strings.EqualFold(host, "localhost") {
		return true
	}
	ip := net.ParseIP(strings.Trim(host, "[]"))
	return ip != nil && ip.IsLoopback()
}

// rewrite sends the request to Python unchanged except for where it goes. The Host stays (Python
// checks it), forwarding headers a tunnel added stay, and a client that is not loopback gets
// X-Forwarded-For so Python treats it as remote.
func rewrite(pr *httputil.ProxyRequest, backend *url.URL) {
	pr.SetURL(backend)
	pr.Out.Host = pr.In.Host
	// Rewrite strips X-Forwarded-* and Forwarded from the outgoing request; put back what came in.
	for _, name := range []string{"X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded"} {
		if values := pr.In.Header.Values(name); len(values) > 0 {
			pr.Out.Header[http.CanonicalHeaderKey(name)] = append([]string(nil), values...)
		}
	}
	if !isLoopback(clientHost(pr.In.RemoteAddr)) {
		pr.SetXForwarded()
	}
}

func backendDown(w http.ResponseWriter, r *http.Request, err error) {
	log.Printf("[gateway] %s %s: Python server unreachable: %v", r.Method, r.URL.Path, err)
	setSecurityHeaders(w.Header())
	http.Error(w, "Server Python belum menjawab. Tunggu sebentar lalu muat ulang halaman; bila tetap begini, lihat log gateway.", http.StatusBadGateway)
}

func setSecurityHeaders(h http.Header) {
	for key, value := range SecurityHeaders {
		if h.Get(key) == "" {
			h.Set(key, value)
		}
	}
}

// serveStatic serves one file under staticDir. Dotfiles and paths leaving the folder are refused.
func (g *Gateway) serveStatic(w http.ResponseWriter, r *http.Request) {
	setSecurityHeaders(w.Header())
	relative := path.Clean("/" + strings.TrimPrefix(r.URL.Path, "/static/"))
	for _, part := range strings.Split(relative, "/") {
		if strings.HasPrefix(part, ".") {
			http.NotFound(w, r)
			return
		}
	}
	full := filepath.Join(g.staticDir, filepath.FromSlash(relative))
	if !strings.HasPrefix(full, filepath.Clean(g.staticDir)+string(filepath.Separator)) {
		http.NotFound(w, r)
		return
	}
	if info, err := os.Stat(full); err != nil || info.IsDir() {
		g.proxy.ServeHTTP(w, r)
		return
	}
	g.serveFile(w, r, full)
}

// serveFile sends one file, compressed when the browser takes it.
func (g *Gateway) serveFile(w http.ResponseWriter, r *http.Request, full string) {
	info, err := os.Stat(full)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Cache-Control", staticCache(r))
	ext := strings.ToLower(filepath.Ext(full))
	if ctype := mime.TypeByExtension(ext); ctype != "" {
		w.Header().Set("Content-Type", ctype)
	}
	w.Header().Add("Vary", "Accept-Encoding")
	if compressible[ext] && info.Size() >= gzipMinBytes && acceptsGzip(r) {
		if body, err := g.gz.get(full, info); err == nil {
			w.Header().Set("Content-Encoding", "gzip")
			http.ServeContent(w, r, info.Name(), info.ModTime(), bytes.NewReader(body))
			return
		}
	}
	http.ServeFile(w, r, full)
}

// fingerprint matches the ?v= the Python server stamps on static URLs in its pages (web/asset_version.py).
var fingerprint = regexp.MustCompile(`^[0-9a-f]{6,32}$`)

// staticCache: a fingerprinted URL names one exact file version, so the browser keeps it a year without asking;
// private, so a CDN in front never stores it. Any other URL is asked about again each load and gets a 304.
func staticCache(r *http.Request) string {
	if fingerprint.MatchString(r.URL.Query().Get("v")) {
		return "private, max-age=31536000, immutable"
	}
	return "no-cache"
}

func acceptsGzip(r *http.Request) bool {
	for _, part := range strings.Split(r.Header.Get("Accept-Encoding"), ",") {
		if strings.TrimSpace(strings.SplitN(part, ";", 2)[0]) == "gzip" {
			return true
		}
	}
	return false
}

// gzipCache keeps compressed files keyed by path, size and modification time, so an edited file
// is compressed again and an unchanged one costs no CPU. Bounded: the oldest entry goes first.
type gzipCache struct {
	mu      sync.Mutex
	limit   int
	entries map[string]gzipEntry
	order   []string
}

type gzipEntry struct {
	size    int64
	modTime time.Time
	body    []byte
}

func newGzipCache(limit int) *gzipCache {
	return &gzipCache{limit: limit, entries: make(map[string]gzipEntry)}
}

func (c *gzipCache) get(full string, info fs.FileInfo) ([]byte, error) {
	c.mu.Lock()
	entry, ok := c.entries[full]
	c.mu.Unlock()
	if ok && entry.size == info.Size() && entry.modTime.Equal(info.ModTime()) {
		return entry.body, nil
	}
	raw, err := os.ReadFile(full)
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", filepath.Base(full), err)
	}
	var buf bytes.Buffer
	zw, err := gzip.NewWriterLevel(&buf, gzip.BestCompression)
	if err != nil {
		return nil, err
	}
	if _, err := zw.Write(raw); err != nil {
		return nil, err
	}
	if err := zw.Close(); err != nil {
		return nil, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if _, exists := c.entries[full]; !exists {
		c.order = append(c.order, full)
		if len(c.order) > c.limit {
			delete(c.entries, c.order[0])
			c.order = c.order[1:]
		}
	}
	c.entries[full] = gzipEntry{size: info.Size(), modTime: info.ModTime(), body: buf.Bytes()}
	return buf.Bytes(), nil
}
