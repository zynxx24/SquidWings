package gateway

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
)

// gamePython serves the game's file when the add-on is on, and refuses forwarded visitors like the access PIN does.
func gamePython(t *testing.T, on *bool) *url.URL {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Header.Get("Cf-Connecting-Ip") != "" && r.Header.Get("Cookie") != "pin=ok":
			http.Error(w, "PIN", http.StatusUnauthorized)
		case r.URL.Path == gameProbe && r.Method == http.MethodHead && *on && r.Header.Get("Upgrade") == "":
			w.WriteHeader(http.StatusOK)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(srv.Close)
	u, _ := url.Parse(srv.URL)
	return u
}

func join(t *testing.T, base string, h http.Header) (*websocket.Conn, int) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	c, resp, err := websocket.Dial(ctx, "ws"+strings.TrimPrefix(base, "http")+gameSocket, &websocket.DialOptions{HTTPHeader: h})
	if err != nil {
		if resp == nil {
			t.Fatal(err)
		}
		return nil, resp.StatusCode
	}
	t.Cleanup(func() { c.CloseNow() })
	return c, http.StatusSwitchingProtocols
}

func TestGameSocketFollowsTheGate(t *testing.T) {
	on := true
	srv := httptest.NewServer(New(gamePython(t, &on), staticDir(t)))
	defer srv.Close()
	if _, code := join(t, srv.URL, nil); code != http.StatusSwitchingProtocols {
		t.Errorf("local player: %d", code)
	}
	if _, code := join(t, srv.URL, http.Header{"Cf-Connecting-Ip": {"9.9.9.9"}}); code != http.StatusForbidden {
		t.Errorf("remote player without the PIN: %d", code)
	}
	if _, code := join(t, srv.URL, http.Header{"Cf-Connecting-Ip": {"9.9.9.9"}, "Cookie": {"pin=ok"}}); code != http.StatusSwitchingProtocols {
		t.Errorf("remote player with the PIN: %d", code)
	}
	on = false
	if _, code := join(t, srv.URL, nil); code != http.StatusForbidden {
		t.Errorf("add-on off: %d", code)
	}
}

func TestGamePortHoldsOnlyTheGame(t *testing.T) {
	on := true
	dir := t.TempDir()
	must(t, os.WriteFile(filepath.Join(dir, "index.html"), []byte("<title>game</title>"), 0o644))
	must(t, os.WriteFile(filepath.Join(dir, "game.js"), []byte(strings.Repeat("play();", 400)), 0o644))
	must(t, os.WriteFile(filepath.Join(dir, "secret.txt"), []byte("no"), 0o644))
	g := New(gamePython(t, &on), staticDir(t))
	srv := httptest.NewServer(g.GameOnly(dir))
	defer srv.Close()
	get := func(method, p string) *http.Response {
		t.Helper()
		r, err := http.NewRequestWithContext(t.Context(), method, srv.URL+p, nil)
		must(t, err)
		resp, err := http.DefaultClient.Do(r)
		must(t, err)
		resp.Body.Close()
		return resp
	}
	for _, p := range []string{"/", "/game/play", "/static/game/game.js"} {
		if resp := get("GET", p); resp.StatusCode != http.StatusOK || resp.Header.Get("Content-Security-Policy") == "" {
			t.Errorf("%s: %d %v", p, resp.StatusCode, resp.Header)
		}
	}
	for _, p := range []string{"/chat", "/api/cache", "/ws", "/static/css/app.css", "/static/game/secret.txt", "/static/game/../../.env", "/static/game/%2e%2e/%2e%2e/.env", "/game", "/ide"} {
		if resp := get("GET", p); resp.StatusCode != http.StatusNotFound {
			t.Errorf("%s is open on the game port: %d", p, resp.StatusCode)
		}
	}
	if resp := get("POST", "/game/play"); resp.StatusCode != http.StatusMethodNotAllowed {
		t.Errorf("POST: %d", resp.StatusCode)
	}
	// a friend through a tunnel needs no PIN here, and lands in the same rooms as the app
	if _, code := join(t, srv.URL, http.Header{"Cf-Connecting-Ip": {"9.9.9.9"}}); code != http.StatusSwitchingProtocols {
		t.Errorf("friend on the game port: %d", code)
	}
}

func TestGameOnFollowsTheOwnersSwitch(t *testing.T) {
	on := false
	g := New(gamePython(t, &on), staticDir(t))
	if g.GameOn() {
		t.Error("add-on off: no game port")
	}
	on = true
	if !g.GameOn() {
		t.Error("add-on on: the game port opens")
	}
}
