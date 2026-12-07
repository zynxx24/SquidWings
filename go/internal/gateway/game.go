package gateway

import (
	"context"
	"net/http"
	"path"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// The game add-on online (internal/mabar). Two doors lead to the same rooms:
//   - the app itself: /game/ws, open to whoever Python lets load the game (add-on on, access PIN passed);
//   - GameOnly: a second port with the game and nothing else, so a friend can get a link to play
//     without a link to the agent, its chats and its terminal.

const (
	gameSocket = "/game/ws"
	gameProbe  = "/static/game/index.html" // Python serves it only while the add-on is on
)

// gamePermissions mirrors GAME_PERMISSIONS in web/server.py: the game's own tab may read the phone's tilt.
const gamePermissions = "accelerometer=(self), gyroscope=(self), magnetometer=(self), camera=(), geolocation=(), microphone=(), payment=(), usb=()"

// statusOnly is a ResponseWriter that keeps the status and throws the body away.
type statusOnly struct {
	header http.Header
	code   int
}

func (s *statusOnly) Header() http.Header         { return s.header }
func (s *statusOnly) WriteHeader(code int)        { s.code = code }
func (s *statusOnly) Write(b []byte) (int, error) { return len(b), nil }

// mayPlay asks Python whether this visitor could load the game, with the visitor's own headers, so the
// access PIN, the Host check and the add-on switch decide about the socket too.
func (g *Gateway) mayPlay(r *http.Request) bool {
	ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
	defer cancel()
	ask := r.Clone(ctx)
	ask.Method, ask.URL.Path, ask.URL.RawPath, ask.URL.RawQuery = http.MethodHead, gameProbe, "", ""
	for name := range ask.Header {
		if name == "Upgrade" || name == "Connection" || strings.HasPrefix(name, "Sec-Websocket-") || strings.HasPrefix(name, "If-") {
			ask.Header.Del(name)
		}
	}
	answer := &statusOnly{header: http.Header{}, code: http.StatusOK}
	g.proxy.ServeHTTP(answer, ask)
	return answer.code == http.StatusOK
}

func (g *Gateway) serveGameSocket(w http.ResponseWriter, r *http.Request) {
	if !g.mayPlay(r) {
		setSecurityHeaders(w.Header())
		http.Error(w, "Game belum aktif, atau halaman ini belum boleh dibuka dari perangkatmu.", http.StatusForbidden)
		return
	}
	g.rooms.ServeHTTP(w, r)
}

// gameOnly serves the game's page, files and socket from dir and answers 404 to everything else.
type gameOnly struct {
	g   *Gateway
	dir string
	on  onceIn
}

// GameOnly is the handler for the game's own port; dir is addons/game/web/static.
func (g *Gateway) GameOnly(dir string) http.Handler { return &gameOnly{g: g, dir: dir} }

func (o *gameOnly) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	setSecurityHeaders(w.Header())
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		http.Error(w, "Metode tidak didukung.", http.StatusMethodNotAllowed)
		return
	}
	switch p := path.Clean(r.URL.Path); {
	case p == "/":
		http.Redirect(w, r, "/game/play", http.StatusFound)
	case p == gameSocket || p == "/game/play":
		if !o.on.get(o.addonOn) {
			http.Error(w, "Game belum aktif di komputer ini.", http.StatusNotFound)
			return
		}
		if p == gameSocket {
			o.g.rooms.ServeHTTP(w, r)
			return
		}
		w.Header().Set("Permissions-Policy", gamePermissions)
		o.g.serveFile(w, r, filepath.Join(o.dir, "index.html"))
	case p == "/static/game/game.js":
		o.g.serveFile(w, r, filepath.Join(o.dir, "game.js"))
	default:
		http.NotFound(w, r)
	}
}

// addonOn asks Python as this machine: the visitor needs no PIN here, but the owner's switch still counts.
func (o *gameOnly) addonOn() bool {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	r, err := http.NewRequestWithContext(ctx, http.MethodHead, o.g.backend.JoinPath(gameProbe).String(), nil)
	if err != nil {
		return false
	}
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		return false
	}
	resp.Body.Close()
	return resp.StatusCode == http.StatusOK
}

// onceIn keeps an answer for a few seconds, so many visitors cost Python one question.
type onceIn struct {
	mu    sync.Mutex
	until time.Time
	value bool
}

func (c *onceIn) get(ask func() bool) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	if time.Now().After(c.until) {
		c.value, c.until = ask(), time.Now().Add(5*time.Second)
	}
	return c.value
}
