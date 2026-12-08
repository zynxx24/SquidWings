package mabar

import (
	"encoding/binary"
	"encoding/json"
	"log"
	"math"
	"slices"
)

// message is what a browser may send as JSON. Binary frames carry its position (parseInput).
type message struct {
	T      string    `json:"t"`
	Name   string    `json:"name"`
	Mode   string    `json:"mode"`
	Diff   int       `json:"diff"`
	Target int       `json:"target"`
	Make   bool      `json:"make"` // open a new room
	Room   int       `json:"room"` // join this one
	Size   int       `json:"size"` // people and bots together; 0 takes any room
	Squad  bool      `json:"sq"`
	C      float64   `json:"c"`  // ping: the browser's clock, sent back
	N      int       `json:"n"`  // shot number, or door
	W      int       `json:"w"`  // weapon slot; with a door, the way it swings
	At     float64   `json:"at"` // room time in ms the shooter was looking at
	O      []float64 `json:"o"`  // where the shot starts
	D      []float64 `json:"d"`  // x, y, z per pellet
	On     bool      `json:"on"`
}

type input struct {
	tp, flags  uint8
	wid        int
	x, y, z    float64
	yaw, pitch float64
}

const (
	inputSize = 24
	entSize   = 12
)

// parseInput reads: kind(1) tp flags weapon, then x y z yaw pitch as float32, little endian.
func parseInput(b []byte) (*input, bool) {
	if len(b) != inputSize || b[0] != 1 {
		return nil, false
	}
	var v [5]float64
	for i := range v {
		f := float64(math.Float32frombits(binary.LittleEndian.Uint32(b[4+i*4:])))
		if math.IsNaN(f) || math.Abs(f) > 1e5 {
			return nil, false
		}
		v[i] = f
	}
	return &input{tp: b[1], flags: b[2], wid: int(b[3]), x: v[0], y: v[1], z: v[2], yaw: math.Mod(v[3], twoPi), pitch: clamp(v[4], -1.55, 1.55)}, true
}

// Snapshot flags, as net.js reads them.
const (
	fAlive = 1 << iota
	fCrouch
	fAim
	fFire
	fHurt
	fReload
	fAir
	fHidden
)

// snapshot packs every entity: kind(1), room time in ms, count, then 12 bytes each.
func (r *room) snapshot() []byte {
	b := make([]byte, 6, 6+entSize*len(r.ents))
	b[0] = 1
	binary.LittleEndian.PutUint32(b[1:], uint32(r.time*1000))
	b[5] = byte(len(r.ents))
	for _, e := range r.ents {
		var f byte
		set := func(on bool, bit byte) {
			if on {
				f |= bit
			}
		}
		set(e.alive, fAlive)
		set(e.crouch > 0.5, fCrouch)
		set(e.fireT > 0, fFire)
		set(e.hurtT > 0, fHurt)
		yaw := e.yaw
		if e.human() {
			set(e.p.aiming, fAim)
			set(e.p.reloadAt > 0, fReload)
			set(e.p.phase == inDrop, fAir)
			set(e.p.phase == inPlane, fHidden)
		} else {
			set(e.brain.state == stEngage, fAim)
			set(e.brain.reloadT > 0, fReload)
			set(e.air > 0, fAir)
		}
		b = append(b, byte(e.slot), f)
		b = binary.LittleEndian.AppendUint16(b, uint16(int16(clamp(math.Round(e.x*70), -32768, 32767))))
		b = binary.LittleEndian.AppendUint16(b, uint16(int16(clamp(math.Round(e.z*70), -32768, 32767))))
		b = binary.LittleEndian.AppendUint16(b, uint16(clamp(math.Round(e.y*100), 0, 65535)))
		turn := yaw/twoPi - math.Floor(yaw/twoPi)
		b = binary.LittleEndian.AppendUint16(b, uint16(int(turn*65536)&0xffff))
		b = append(b, byte(int8(clamp(math.Round(e.pitch*80), -127, 127))), byte(e.wid|e.vest.lv<<3|e.helm.lv<<5))
	}
	return b
}

func r2(v float64) float64 { return math.Round(v*100) / 100 }

func ms(sec float64) int { return int(sec * 1000) }

// entInfo is what does not change every tick.
type entInfo struct {
	Slot   int    `json:"s"`
	Name   string `json:"n"`
	Human  bool   `json:"h"`
	Team   int    `json:"tm"`
	Look   int    `json:"l"`
	Kills  int    `json:"k"`
	Deaths int    `json:"d"`
	Alive  bool   `json:"a"`
}

func (r *room) describe(e *ent) entInfo {
	return entInfo{e.slot, e.name, e.human(), e.team, e.look, e.kills, e.deaths, e.alive}
}

func (r *room) zoneInfo() map[string]any {
	z := &r.zone
	c := func(c circle) []float64 { return []float64{r2(c.cx), r2(c.cz), r2(c.r)} }
	return map[string]any{"i": z.idx, "st": z.state, "t": r2(z.t), "c": c(z.circle), "f": c(z.from), "n": c(z.next)}
}

func (r *room) sendRoom(e *ent) {
	ents := make([]entInfo, len(r.ents))
	for i, o := range r.ents {
		ents[i] = r.describe(o)
	}
	doors := make([]int, 0, len(r.arena.openDoors)*2) // the open ones: number, direction
	for _, id := range r.arena.openDoors {
		doors = append(doors, id, r.arena.doors[id].open)
	}
	m := map[string]any{"t": "room", "mode": r.mode, "seed": r.seed, "sum": r.arena.checksum(), "time": ms(r.time), "you": e.slot,
		"diff": r.rules.diff, "target": r.rules.target, "sq": r.rules.squad, "owner": r.rules.owner, "ents": ents, "items": flatItems(r.items), "doors": doors}
	if r.mode == "br" {
		p := r.plane
		m["zone"] = r.zoneInfo()
		m["plane"] = []float64{p.x, p.z, p.dx, p.dz, p.length, r.planeDist()}
	}
	e.p.cl.say(m)
}

func flatItems(items []*item) []float64 {
	flat := make([]float64, 0, len(items)*5)
	for _, it := range items {
		flat = append(flat, float64(it.id), float64(it.kind), r2(it.x), r2(it.y), r2(it.z))
	}
	return flat
}

func (r *room) sayItems(items ...*item) {
	if len(items) == 0 {
		return
	}
	flat := flatItems(items)
	r.everyone(func(e *ent) { e.p.event("i+", flat) })
}

func (r *room) sayLobby() {
	names := make([]string, len(r.waiting))
	ready := 0
	for i, e := range r.waiting {
		names[i] = e.name
		if e.p.ready {
			ready++
		}
	}
	for i, e := range r.waiting {
		e.p.cl.say(map[string]any{"t": "lobby", "seed": r.seed, "names": names, "you": i, "ready": ready, "go": e.p.ready, "left": math.Ceil(r.phaseT), "total": r.rules.size, "sq": r.rules.squad, "owner": r.rules.owner})
	}
}

func (r *room) tellAll(m any) { r.tell(nil, m) }

func (r *room) tell(except *ent, m any) {
	raw, err := json.Marshal(m)
	if err != nil {
		log.Printf("[mabar] message not sent: %v", err)
		return
	}
	r.everyone(func(e *ent) {
		if e != except {
			e.p.cl.send(raw, false)
		}
	})
}

// event queues something small that goes out with the next snapshot.
func (p *person) event(kind string, args ...any) {
	if len(p.events) < 400 {
		p.events = append(p.events, append([]any{kind}, args...))
	}
}

type shotEnd struct {
	x, y, z float64
	body    bool
}

// sayShot tells everyone within earshot where a shot went.
func (r *room) sayShot(b *ent, ends []shotEnd) {
	flat := make([]float64, 0, len(ends)*4)
	for _, e := range ends {
		body := 0.0
		if e.body {
			body = 1
		}
		flat = append(flat, r2(e.x), r2(e.y), r2(e.z), body)
	}
	b.fireT = 0.15
	r.everyone(func(e *ent) {
		if e != b && e.dist(b) < view+30 {
			e.p.event("s", b.slot, b.wid, flat)
		}
	})
}

// flush sends the snapshot, the events and changed stats.
func (r *room) flush() {
	snap := r.snapshot()
	r.everyone(func(e *ent) {
		r.flushOne(e)
		e.p.cl.send(snap, true)
	})
}

func (r *room) flushOne(e *ent) {
	p := e.p
	if len(p.events) > 0 {
		p.cl.say(map[string]any{"t": "ev", "k": ms(r.time), "e": p.events})
		p.events = nil
	}
	if !p.dirty {
		return
	}
	m := map[string]any{"t": "me", "hp": r2(e.hp), "v": []float64{float64(e.vest.lv), math.Round(e.vest.dur)}, "h": []float64{float64(e.helm.lv), math.Round(e.helm.dur)},
		"m": p.meds, "k": e.kills, "d": e.deaths}
	if p.ammo { // left out otherwise: the browser counts its own shots and reloads ahead of us
		m["o"], m["mag"], m["res"], m["n"] = p.own, p.mag, p.res, p.seq
	}
	p.dirty, p.ammo = false, false
	p.cl.say(m)
}

// board is the ranking: most kills first, fewer deaths breaks a tie.
func (r *room) board() []entInfo {
	rows := make([]entInfo, len(r.ents))
	for i, e := range r.ents {
		rows[i] = r.describe(e)
	}
	slices.SortStableFunc(rows, func(a, b entInfo) int {
		if a.Kills != b.Kills {
			return b.Kills - a.Kills
		}
		return a.Deaths - b.Deaths
	})
	return rows
}

func (r *room) sendEnd(e *ent, win bool, place int, rows []entInfo) {
	p := e.p
	m := map[string]any{"t": "end", "win": win, "place": place, "by": p.killedBy, "kills": e.kills, "deaths": e.deaths, "head": p.heads, "streak": p.best,
		"far": p.longest, "dealt": math.Round(p.dealt), "taken": math.Round(p.taken), "drops": p.drops, "shots": p.shots, "hits": p.hits, "total": r.rules.size}
	if rows != nil {
		m["board"] = rows
		m["winner"] = r.winner.slot
	}
	p.cl.say(m)
}
