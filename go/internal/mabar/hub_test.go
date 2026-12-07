package mabar

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
)

func dial(t *testing.T, url string, h http.Header) (*websocket.Conn, *http.Response, error) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	c, resp, err := websocket.Dial(ctx, "ws"+strings.TrimPrefix(url, "http"), &websocket.DialOptions{HTTPHeader: h})
	if err == nil {
		c.SetReadLimit(1 << 20)
	}
	return c, resp, err
}

func write(t *testing.T, c *websocket.Conn, m string) {
	t.Helper()
	if err := c.Write(t.Context(), websocket.MessageText, []byte(m)); err != nil {
		t.Fatal(err)
	}
}

// wait reads until a message of this kind arrives.
func wait(t *testing.T, c *websocket.Conn, kind string) map[string]any {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	for {
		typ, data, err := c.Read(ctx)
		if err != nil {
			t.Fatalf("waiting for %q: %v", kind, err)
		}
		if typ == websocket.MessageBinary {
			if kind == "snapshot" {
				return map[string]any{"len": len(data)}
			}
			continue
		}
		var m map[string]any
		if err := json.Unmarshal(data, &m); err != nil {
			t.Fatal(err)
		}
		if m["t"] == kind {
			return m
		}
	}
}

func TestTwoVisitorsMeetByThemselves(t *testing.T) {
	srv := httptest.NewServer(NewHub())
	defer srv.Close()
	a, _, err := dial(t, srv.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer a.CloseNow()
	b, _, err := dial(t, srv.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer b.CloseNow()
	write(t, a, `{"t":"join","mode":"dm","name":"<b>Ayu</b>","diff":9,"target":-4}`)
	room := wait(t, a, "room")
	if room["target"].(float64) != 10 || room["diff"].(float64) != 2 {
		t.Errorf("settings not limited: %v %v", room["target"], room["diff"])
	}
	if n := wait(t, a, "snapshot")["len"].(int); n != 6+entSize*dmPlayers {
		t.Errorf("snapshot of %d bytes", n)
	}
	write(t, b, `{"t":"join","mode":"dm","name":"Budi"}`)
	humans := []string{}
	for _, e := range wait(t, b, "room")["ents"].([]any) {
		if m := e.(map[string]any); m["h"] == true {
			humans = append(humans, m["n"].(string))
		}
	}
	if len(humans) != 2 || !strings.Contains(strings.Join(humans, ","), "bAyub") {
		t.Errorf("humans in the room: %v", humans)
	}
	if e := wait(t, a, "ent"); e["joined"] != true {
		t.Errorf("A was not told: %v", e)
	}
	b.CloseNow()
	if e := wait(t, a, "ent"); e["left"] != "Budi" {
		t.Errorf("A was not told that B left: %v", e)
	}
}

func TestForeignPageIsRefused(t *testing.T) {
	srv := httptest.NewServer(NewHub())
	defer srv.Close()
	_, resp, err := dial(t, srv.URL, http.Header{"Origin": {"https://jahat.example"}})
	if err == nil || resp == nil || resp.StatusCode != http.StatusForbidden {
		t.Fatalf("another site may open the game socket: %v %v", resp, err)
	}
}

func TestBadTrafficDoesNotHurtTheServer(t *testing.T) {
	h := NewHub()
	srv := httptest.NewServer(h)
	defer srv.Close()
	c, _, err := dial(t, srv.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, m := range []string{`{`, `[]`, `null`, `{"t":"s","w":-5}`, `{"t":"join","mode":"admin"}`, `{"t":"r","w":999}`, `{"t":"join","mode":"dm"}`, `{"t":"s","w":1e300,"d":[1]}`, `{"t":"r","w":-1}`, `{"t":"h","on":true}`, `{"t":"j"}`} {
		write(t, c, m)
	}
	_ = c.Write(t.Context(), websocket.MessageBinary, []byte{1, 2, 3})
	_ = c.Write(t.Context(), websocket.MessageBinary, append([]byte{1, 0, 0, 1}, []byte(strings.Repeat("\xff", 20))...))
	wait(t, c, "room")
	wait(t, c, "snapshot")
	_ = c.Write(t.Context(), websocket.MessageText, []byte(`{"t":"`+strings.Repeat("x", 5000)+`"}`))
	if !gone(t, c) {
		t.Error("an oversized message was accepted")
	}
	f, _, err := dial(t, srv.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	for range msgBurst * 3 {
		if f.Write(t.Context(), websocket.MessageText, []byte(`{"t":"x"}`)) != nil {
			break
		}
	}
	if !gone(t, f) {
		t.Error("a flood was accepted")
	}
	deadline := time.Now().Add(10 * time.Second)
	for {
		h.mu.Lock()
		rooms, clients, ips := len(h.rooms), len(h.clients), len(h.perIP)
		h.mu.Unlock()
		if rooms+clients+ips == 0 {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("left behind: %d rooms, %d clients, %d addresses", rooms, clients, ips)
		}
		time.Sleep(50 * time.Millisecond)
	}
}

func gone(t *testing.T, c *websocket.Conn) bool {
	ctx, cancel := context.WithTimeout(t.Context(), 4*time.Second)
	defer cancel()
	for {
		if _, _, err := c.Read(ctx); err != nil {
			return ctx.Err() == nil
		}
	}
}

func TestTooManyFromOneAddress(t *testing.T) {
	h := NewHub()
	for range maxPerIP {
		if !h.enter(&client{ip: "1.2.3.4"}) {
			t.Fatal("refused too early")
		}
	}
	if h.enter(&client{ip: "1.2.3.4"}) {
		t.Error("no limit per address")
	}
	if !h.enter(&client{ip: "5.6.7.8"}) {
		t.Error("one address blocks another")
	}
}

func TestNames(t *testing.T) {
	for in, want := range map[string]string{"": "Pemain", "  Ni   Luh ": "Ni Luh", "<img src=x>": "img srcx", "абвгд": "абвгд", "aaaaaaaaaaaaaaaaaaaaaaaa": "aaaaaaaaaaaaaaaa", "‮evil": "evil", "!!!": "Pemain"} {
		if got := cleanName(in); got != want {
			t.Errorf("%q became %q, want %q", in, got, want)
		}
	}
}
