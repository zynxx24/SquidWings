package mabar

import (
	"context"
	"encoding/json"
	"log"
	"net"
	"net/http"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode"

	"github.com/coder/websocket"
)

const (
	protocol     = 1 // net.js sends the same number; an old page is asked to reload
	maxClients   = 256
	maxPerIP     = 40 // a school or an office shares one address
	maxRooms     = 24
	minPlayers   = 2
	maxMessage   = 2048
	msgPerSecond = 120
	msgBurst     = 360 // a stalled connection delivers everything at once
	outQueue     = 128
	maxName      = 16
)

// Hub holds the open rooms and everybody connected, playing or not.
type Hub struct {
	mu      sync.Mutex
	rooms   []*room
	clients map[*client]struct{}
	perIP   map[string]int
	nextID  int
	telling bool
}

func NewHub() *Hub {
	return &Hub{clients: make(map[*client]struct{}), perIP: make(map[string]int)}
}

type client struct {
	hub  *Hub
	conn *websocket.Conn
	ip   string
	out  chan frame
	stop context.CancelFunc
	room atomic.Pointer[room]

	joined time.Time
}

type frame struct {
	data   []byte
	binary bool
}

// send queues a frame. A snapshot is dropped when the line is slow; anything else must arrive, so a
// browser that cannot keep up is disconnected instead of drifting out of sync.
func (c *client) send(data []byte, binary bool) {
	select {
	case c.out <- frame{data, binary}:
	default:
		if !binary {
			c.close("slow")
		}
	}
}

func (c *client) say(m any) {
	raw, err := json.Marshal(m)
	if err != nil {
		log.Printf("[mabar] message not sent: %v", err)
		return
	}
	c.send(raw, false)
}

func (c *client) close(why string) {
	log.Printf("[mabar] connection closed: %s", why)
	c.stop()
}

// ClientIP is the visitor's address: Cloudflare's header when the tunnel on this machine relayed the request.
func clientIP(r *http.Request) string {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	if ip := net.ParseIP(host); ip != nil && ip.IsLoopback() {
		if cf := net.ParseIP(r.Header.Get("Cf-Connecting-Ip")); cf != nil {
			return cf.String()
		}
	}
	return host
}

// ServeHTTP is the game's WebSocket. The library refuses a page from another origin.
func (h *Hub) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	c := &client{hub: h, ip: clientIP(r), out: make(chan frame, outQueue)}
	if !h.enter(c) {
		http.Error(w, "Server mabar sedang penuh. Coba lagi sebentar lagi.", http.StatusServiceUnavailable)
		return
	}
	defer h.exit(c)
	conn, err := websocket.Accept(w, r, nil)
	if err != nil {
		return // Accept has answered
	}
	c.conn = conn
	conn.SetReadLimit(maxMessage)
	ctx, cancel := context.WithCancel(context.Background())
	h.mu.Lock()
	c.stop = cancel
	h.clients[c] = struct{}{}
	h.mu.Unlock()
	defer conn.CloseNow()
	defer cancel()
	go c.write(ctx)
	h.announce()
	c.read(ctx)
}

func (c *client) write(ctx context.Context) {
	defer c.stop()
	for {
		select {
		case <-ctx.Done():
			return
		case f := <-c.out:
			kind := websocket.MessageText
			if f.binary {
				kind = websocket.MessageBinary
			}
			wctx, cancel := context.WithTimeout(ctx, 8*time.Second)
			err := c.conn.Write(wctx, kind, f.data)
			cancel()
			if err != nil {
				return
			}
		}
	}
}

func (c *client) read(ctx context.Context) {
	tokens, last := float64(msgBurst), time.Now()
	for {
		rctx, cancel := context.WithTimeout(ctx, 100*time.Second)
		kind, data, err := c.conn.Read(rctx)
		cancel()
		if err != nil {
			return
		}
		now := time.Now()
		tokens = min(msgBurst, tokens+now.Sub(last).Seconds()*msgPerSecond)
		last = now
		if tokens--; tokens < 0 {
			c.close("too many messages")
			return
		}
		if kind == websocket.MessageBinary {
			if in, ok := parseInput(data); ok {
				c.toRoom(command{cl: c, in: in})
			}
			continue
		}
		var m message
		if json.Unmarshal(data, &m) == nil {
			c.handle(&m)
		}
	}
}

func (c *client) handle(m *message) {
	switch m.T {
	case "ping":
		c.say(map[string]any{"t": "pong", "c": m.C})
	case "hi":
		if m.N != protocol {
			c.say(map[string]any{"t": "no", "why": "old"})
		}
	case "join":
		c.hub.join(c, m)
	case "leave":
		c.leaveRoom()
	case "go", "s", "r", "h", "j":
		c.toRoom(command{cl: c, m: m})
	}
}

func (c *client) toRoom(cmd command) {
	if r := c.room.Load(); r != nil {
		r.post(cmd)
	}
}

func (r *room) post(cmd command) {
	select {
	case r.cmds <- cmd:
	case <-r.done:
	}
}

func (c *client) leaveRoom() {
	if r := c.room.Swap(nil); r != nil {
		r.post(command{cl: c, leave: true})
	}
}

// cleanName keeps letters, digits, spaces and a few signs; the page shows names as text, never as HTML.
func cleanName(s string) string {
	var b strings.Builder
	n := 0
	for _, ch := range strings.Join(strings.Fields(s), " ") {
		if n == maxName {
			break
		}
		if unicode.IsLetter(ch) || unicode.IsDigit(ch) || strings.ContainsRune(" _-.", ch) {
			b.WriteRune(ch)
			n++
		}
	}
	if name := strings.TrimSpace(b.String()); name != "" {
		return name
	}
	return "Pemain"
}

func (h *Hub) enter(c *client) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	total := 0
	for _, n := range h.perIP {
		total += n
	}
	if total >= maxClients || h.perIP[c.ip] >= maxPerIP {
		return false
	}
	h.perIP[c.ip]++
	return true
}

func (h *Hub) exit(c *client) {
	c.leaveRoom()
	h.mu.Lock()
	delete(h.clients, c)
	if h.perIP[c.ip]--; h.perIP[c.ip] <= 0 {
		delete(h.perIP, c.ip)
	}
	h.mu.Unlock()
	h.announce()
}

// daySeed is the map of the day. net.js uses the same rule, so the map it built while loading is the right one.
func daySeed(mode string, now time.Time) uint32 {
	s := uint32(1000 + now.Unix()/86400%16)
	if mode == "dm" {
		s += 500
	}
	return s
}

// join puts a client in the room it named, in a new one it asked for, or in the fullest one with a place left.
func (h *Hub) join(c *client, m *message) {
	if m.Mode != "dm" && m.Mode != "br" || time.Since(c.joined) < 300*time.Millisecond {
		return
	}
	c.joined = time.Now()
	c.leaveRoom()
	name := cleanName(m.Name)
	h.mu.Lock()
	var best *room
	why := "busy"
	if m.Room > 0 {
		why = "gone"
		if i := slices.IndexFunc(h.rooms, func(r *room) bool { return r.id == m.Room }); i >= 0 && h.rooms[i].open {
			if best = h.rooms[i]; best.humans >= best.rules.places() {
				best, why = nil, "taken"
			}
		}
	} else {
		if !m.Make {
			best = h.fullest(m)
		}
		if best == nil && len(h.rooms) < maxRooms {
			best = h.openRoom(m, name)
		}
	}
	if best != nil {
		best.humans++
	}
	h.mu.Unlock()
	if best == nil {
		c.say(map[string]any{"t": "no", "why": why})
		return
	}
	c.room.Store(best)
	best.post(command{cl: c, name: name, join: true})
	h.announce()
}

// fullest is called with the lock held. A size asks for the same kind of room again, so that a group that
// plays another round ends up together.
func (h *Hub) fullest(m *message) *room {
	var best *room
	for _, r := range h.rooms {
		if r.mode != m.Mode || !r.open || r.humans >= r.rules.places() || m.Size > 0 && (r.rules.size != m.Size || r.rules.squad != m.Squad) {
			continue
		}
		if best == nil || r.humans > best.humans {
			best = r
		}
	}
	return best
}

// openRoom is called with the lock held.
func (h *Hub) openRoom(m *message, name string) *room {
	ru := rules{diff: clampi(m.Diff, 0, len(difficulties)-1), target: clampi(m.Target, 10, 200), size: maxSize(m.Mode), squad: m.Squad && m.Mode == "br"}
	if m.Size > 0 {
		ru.size = clampi(m.Size, minPlayers, ru.size)
	}
	if m.Make {
		ru.owner = name
	}
	h.nextID++
	r := newRoom(h, h.nextID, m.Mode, daySeed(m.Mode, time.Now()), ru)
	h.rooms = append(h.rooms, r)
	go r.run()
	return r
}

func (h *Hub) left(r *room) {
	h.mu.Lock()
	r.humans--
	h.mu.Unlock()
	h.announce()
}

func (h *Hub) humansIn(r *room) int {
	h.mu.Lock()
	defer h.mu.Unlock()
	return r.humans
}

func (h *Hub) setOpen(r *room, open bool) {
	h.mu.Lock()
	r.open = open
	h.mu.Unlock()
	h.announce()
}

// closeIfEmpty takes the room off the list unless somebody is on the way in.
func (h *Hub) closeIfEmpty(r *room) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	if r.humans > 0 {
		return false
	}
	r.open = false
	return true
}

func (h *Hub) drop(r *room) {
	h.mu.Lock()
	r.open = false
	h.rooms = slices.DeleteFunc(h.rooms, func(o *room) bool { return o == r })
	h.mu.Unlock()
}

type roomInfo struct {
	ID     int    `json:"id"`
	Mode   string `json:"mode"`
	Owner  string `json:"owner"`
	Humans int    `json:"n"`
	Places int    `json:"max"`
	Size   int    `json:"size"`
	Squad  bool   `json:"sq"`
}

// announce tells everyone how many people are online and which rooms can be joined, at most three times a second.
func (h *Hub) announce() {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.telling {
		return
	}
	h.telling = true
	time.AfterFunc(300*time.Millisecond, func() {
		h.mu.Lock()
		h.telling = false
		n := map[string]int{"dm": 0, "br": 0}
		rooms := []roomInfo{}
		for _, r := range h.rooms {
			n[r.mode] += r.humans
			if r.open && r.humans > 0 {
				rooms = append(rooms, roomInfo{r.id, r.mode, r.rules.owner, r.humans, r.rules.places(), r.rules.size, r.rules.squad})
			}
		}
		all := make([]*client, 0, len(h.clients))
		for c := range h.clients {
			all = append(all, c)
		}
		h.mu.Unlock()
		raw, err := json.Marshal(map[string]any{"t": "on", "n": len(all), "dm": n["dm"], "br": n["br"], "rooms": rooms})
		if err != nil {
			log.Printf("[mabar] %v", err)
			return
		}
		for _, c := range all {
			c.send(raw, false)
		}
	})
}
