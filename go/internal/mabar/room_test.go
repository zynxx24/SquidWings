package mabar

import (
	"encoding/json"
	"math"
	"testing"
)

const dt = 1.0 / tickRate

// player is a client without a socket: the test reads what the room would send.
type player struct {
	c    *client
	t    *testing.T
	last map[string]map[string]any // newest message of each kind
	evs  map[string]int
}

func newPlayer(t *testing.T, h *Hub) *player {
	return &player{c: &client{hub: h, out: make(chan frame, 4096), stop: func() {}}, t: t, last: map[string]map[string]any{}, evs: map[string]int{}}
}

func (p *player) read() {
	p.t.Helper()
	for {
		select {
		case f := <-p.c.out:
			if f.binary {
				continue
			}
			var m map[string]any
			if err := json.Unmarshal(f.data, &m); err != nil {
				p.t.Fatal(err)
			}
			p.last[m["t"].(string)] = m
			if m["t"] == "ev" {
				for _, e := range m["e"].([]any) {
					p.evs[e.([]any)[0].(string)]++
				}
			}
		default:
			return
		}
	}
}

func testRoom(mode string) *room {
	r := newRoom(NewHub(), 1, mode, seedFor(mode), rules{diff: 1, target: 50, size: maxSize(mode), squad: true})
	r.setup()
	return r
}

func seedFor(mode string) uint32 {
	if mode == "dm" {
		return 1500
	}
	return 1000
}

func (r *room) enter(p *player, name string) *ent {
	r.hub.mu.Lock()
	r.humans++
	r.hub.mu.Unlock()
	p.c.room.Store(r)
	r.handle(command{cl: p.c, name: name, join: true})
	return r.find(p.c)
}

func (r *room) bots() (n int) {
	for _, e := range r.ents {
		if !e.human() {
			n++
		}
	}
	return n
}

func (r *room) run4(sec float64, each func()) {
	for range int(sec * tickRate) {
		r.everyone(func(e *ent) { e.p.lastInput = r.time })
		r.step(dt)
		if each != nil {
			each()
		}
	}
}

func TestBotsMakeRoomForPeople(t *testing.T) {
	r := testRoom("dm")
	if r.bots() != dmPlayers {
		t.Fatalf("%d bots in an empty room", r.bots())
	}
	var ps []*player
	for i := range 3 {
		ps = append(ps, newPlayer(t, r.hub))
		e := r.enter(ps[i], "Orang")
		if e == nil || !e.alive || !e.targetable() {
			t.Fatalf("person %d did not enter: %+v", i, e)
		}
	}
	if r.bots() != dmPlayers-3 || len(r.ents) != dmPlayers {
		t.Fatalf("3 people, %d bots, %d slots", r.bots(), len(r.ents))
	}
	r.run4(0.2, nil)
	ps[0].read()
	if ps[0].last["room"] == nil || ps[0].last["pos"] == nil || ps[0].last["me"] == nil || ps[0].last["ent"] == nil {
		t.Fatalf("missing messages: %v", ps[0].last)
	}
	r.handle(command{cl: ps[1].c, leave: true})
	if r.bots() != dmPlayers-2 || r.find(ps[1].c) != nil {
		t.Fatalf("after one left: %d bots", r.bots())
	}
	for i := 2; i < dmPlayers; i++ {
		r.enter(newPlayer(t, r.hub), "Lain")
	}
	if r.bots() != 0 {
		t.Fatalf("full room still has %d bots", r.bots())
	}
	late := newPlayer(t, r.hub)
	r.enter(late, "Telat")
	late.read()
	if late.last["no"] == nil {
		t.Fatal("17th person was not refused")
	}
}

func TestLobbyStartsSquadTogether(t *testing.T) {
	r := testRoom("br")
	a, b := newPlayer(t, r.hub), newPlayer(t, r.hub)
	ea := r.enter(a, "A")
	r.run4(1, nil)
	if r.phase != "lobby" {
		t.Fatal("started without waiting")
	}
	eb := r.enter(b, "B")
	r.handle(command{cl: a.c, m: &message{T: "go"}})
	r.run4(0.2, nil)
	if r.phase != "lobby" {
		t.Fatal("one ready person started the round for both")
	}
	r.handle(command{cl: b.c, m: &message{T: "go"}})
	r.run4(0.2, nil)
	if r.phase != "play" || ea.team != eb.team || r.bots() != brPlayers-2 || len(r.ents) != brPlayers {
		t.Fatalf("phase %s teams %d %d bots %d", r.phase, ea.team, eb.team, r.bots())
	}
	late := newPlayer(t, r.hub)
	r.enter(late, "Telat")
	late.read()
	if late.last["no"] == nil {
		t.Fatal("joined a round in flight")
	}
}

// duel puts two people face to face in the open and every bot out of the way.
func duel(t *testing.T, mode string) (*room, *player, *ent, *player, *ent) {
	t.Helper()
	r := testRoom(mode)
	a, b := newPlayer(t, r.hub), newPlayer(t, r.hub)
	ea, eb := r.enter(a, "A"), r.enter(b, "B")
	if mode == "br" {
		r.startBR()
	}
	for _, e := range r.ents {
		if !e.human() {
			e.alive, e.deadT = false, -1e9
		}
	}
	for _, e := range []*ent{ea, eb} {
		e.p.phase, e.p.safeUntil, e.y, e.hp, e.vest = playing, 0, 0, 100, gear{}
		e.p.own[ar], e.wid = true, ar
	}
	for range 4000 {
		p := r.arena.openPoint(r.arena.R*0.8, 1)
		// The town is random: the line to a target that stepped aside must be free too, down to chest height.
		if r.arena.los(p.x, 1.4, p.z, p.x, 1.4, p.z-10) && r.arena.los(p.x, 1.62, p.z, p.x, 1, p.z-10) &&
			r.arena.los(p.x, 1.62, p.z, p.x+0.6, 1, p.z-10) && !r.arena.blockedAt(p.x, p.z-10, 1, 0, 3) {
			ea.x, ea.z, eb.x, eb.z = p.x, p.z, p.x, p.z-10
			return r, a, ea, b, eb
		}
	}
	t.Fatal("no open ground")
	return nil, nil, nil, nil, nil
}

func fire(r *room, p *player, e *ent, n int, d ...float64) {
	r.handle(command{cl: p.c, m: &message{T: "s", N: n, W: e.wid, At: r.time * 1000, O: []float64{e.x, e.y + 1.62, e.z}, D: d}})
}

func TestShotsAreJudgedByTheServer(t *testing.T) {
	r, a, ea, b, eb := duel(t, "dm")
	low := []float64{0, -0.06, -1}
	fire(r, a, ea, 1, low...)
	if want := 100 - damageAt(ar, 10, false); math.Abs(eb.hp-want) > 0.5 || ea.p.mag[ar] != 29 {
		t.Fatalf("hp %v (want %v), magazine %d", eb.hp, want, ea.p.mag[ar])
	}
	hp := eb.hp
	for n := 2; n < 40; n++ { // a machine gun without a trigger limit
		fire(r, a, ea, n, low...)
	}
	if fired := 29 - ea.p.mag[ar]; fired > 7 {
		t.Errorf("%d shots in one instant", fired)
	}
	if eb.hp >= hp {
		t.Error("shots that came together after a stall did not count at all")
	}
	eb.hp, ea.p.nextFire = 100, 0
	for name, m := range map[string]*message{
		"weapon not owned": {W: amr, D: low}, "weapon not in hand": {W: pistol, D: low}, "bad weapon": {W: 99, D: low}, "negative weapon": {W: -1, D: low},
		"too many pellets": {W: ar, D: append(low, low...)}, "no direction": {W: ar, D: []float64{0, 0, 0}}, "not a number": {W: ar, D: []float64{math.NaN(), 0, -1}}, "nothing": {W: ar},
	} {
		m.T, m.At = "s", r.time*1000
		if m.O == nil {
			m.O = []float64{ea.x, 1.62, ea.z}
		}
		r.handle(command{cl: a.c, m: m})
		if eb.hp != 100 {
			t.Errorf("%s: did damage", name)
			eb.hp = 100
		}
	}
	// a gun that claims to stand next to the victim still fires from where the player is
	eb.x += 30
	ea.p.nextFire = 0
	r.handle(command{cl: a.c, m: &message{T: "s", W: ar, At: r.time * 1000, O: []float64{eb.x, 1.62, eb.z + 2}, D: low}})
	if eb.hp != 100 {
		t.Error("shot from a place the player is not at")
	}
	ea.p.mag[ar], ea.p.nextFire = 0, 0
	eb.x -= 30
	fire(r, a, ea, 99, low...)
	if eb.hp != 100 {
		t.Error("shot without ammunition")
	}
	r.run4(0.1, nil)
	b.read()
	a.read()
	if a.evs["h"] == 0 || b.evs["u"] == 0 || b.evs["s"] == 0 {
		t.Errorf("events: shooter %v, victim %v", a.evs, b.evs)
	}
}

func TestShotLooksBackAtWhatTheShooterSaw(t *testing.T) {
	r, a, ea, _, eb := duel(t, "dm")
	x := eb.x
	r.run4(0.3, func() { eb.x += 6 * dt })
	seen := (r.time - 0.2) * 1000
	dir := []float64{x + 6*0.1 - ea.x, -0.6, eb.z - ea.z}
	l := math.Sqrt(dir[0]*dir[0] + dir[1]*dir[1] + dir[2]*dir[2])
	r.handle(command{cl: a.c, m: &message{T: "s", W: ar, At: seen, O: []float64{ea.x, 1.62, ea.z}, D: []float64{dir[0] / l, dir[1] / l, dir[2] / l}}})
	if eb.hp == 100 {
		t.Fatal("a shot at where the runner was 200 ms ago missed")
	}
}

func TestSquadHasNoFriendlyFire(t *testing.T) {
	r, a, ea, _, eb := duel(t, "br")
	fire(r, a, ea, 1, 0, -0.06, -1)
	if eb.hp != 100 {
		t.Fatal("hurt a teammate")
	}
	eb.team = 77
	ea.p.nextFire = 0
	fire(r, a, ea, 2, 0, -0.06, -1)
	if eb.hp == 100 {
		t.Fatal("cannot hurt another squad")
	}
}

func move(r *room, p *player, e *ent, x, y, z float64) {
	r.handle(command{cl: p.c, in: &input{tp: e.p.tp, wid: e.wid, x: x, y: y, z: z}})
}

// clearRun finds a spot with nothing in the way for length metres towards -z.
func clearRun(a *arena, length float64) (float64, float64) {
next:
	for {
		p := a.openPoint(a.half*0.7, 1)
		for d := 0.0; d <= length; d += 0.25 {
			if a.blockedAt(p.x, p.z-d, 0.6, 0, 2) {
				continue next
			}
		}
		return p.x, p.z
	}
}

func TestImpossibleMovesAreRefused(t *testing.T) {
	r, a, ea, _, _ := duel(t, "dm")
	ea.p.budget = 1
	ea.x, ea.z = clearRun(r.arena, 8)
	x0, z0 := ea.x, ea.z
	r.run4(1, func() { move(r, a, ea, ea.x, 0, ea.z-6.4*dt) })
	if d := z0 - ea.z; math.Abs(d-6.4) > 0.2 {
		t.Fatalf("running at 6.4 m/s moved %.2f m in a second", d)
	}
	ea.x, ea.z = x0, z0
	move(r, a, ea, x0+40, 0, z0)
	if ea.x != x0 {
		t.Error("teleport accepted")
	}
	a.read()
	if a.last["pos"]["why"] != "fix" {
		t.Error("no correction sent")
	}
	r.run4(3, func() { move(r, a, ea, ea.x, ea.y+0.05, ea.z) })
	if ea.y > 1.7 {
		t.Errorf("flew to %.1f m", ea.y)
	}
	ea.y = 0
	b := r.arena.buildings[0]
	var wall solid
	for _, s := range r.arena.solids {
		if s.kind == "wall" && s.y0 == 0 && s.y1 >= floorH && s.x1-s.x0 > 2 && math.Abs(s.z0-b.cz) < b.d && math.Abs(s.x0-b.cx) < b.w {
			wall = s
			break
		}
	}
	ea.x, ea.z, ea.p.budget = (wall.x0+wall.x1)/2, wall.z1+0.4, 5
	before := ea.z
	move(r, a, ea, ea.x, 0, wall.z0-0.4)
	if ea.z != before {
		t.Error("walked through a wall")
	}
	move(r, a, ea, ea.x, 0, (wall.z0+wall.z1)/2)
	if ea.z != before {
		t.Error("stands inside a wall")
	}
}

func TestDeathmatchRunsToTheTarget(t *testing.T) {
	r := testRoom("dm")
	p := newPlayer(t, r.hub)
	e := r.enter(p, "Diam")
	r.rules.target = 12
	for range 900 * tickRate {
		e.p.lastInput = r.time
		r.step(dt)
		p.read()
		if r.phase == "over" {
			break
		}
	}
	if r.phase != "over" || p.last["end"] == nil || p.last["end"]["win"] != false {
		t.Fatalf("phase %s after %.0f s, end %v", r.phase, r.time, p.last["end"])
	}
	if p.evs["d"] == 0 || p.evs["s"] == 0 || e.deaths == 0 {
		t.Errorf("a standing person was never shot: events %v deaths %d", p.evs, e.deaths)
	}
	r.run4(7, nil)
	if r.phase != "play" || e.p != nil && r.find(p.c).kills != 0 {
		t.Error("no new round")
	}
}

func TestBattleRoyaleEnds(t *testing.T) {
	r := testRoom("br")
	p := newPlayer(t, r.hub)
	e := r.enter(p, "Diam")
	r.handle(command{cl: p.c, m: &message{T: "go"}})
	for range 900 * tickRate {
		e.p.lastInput = r.time
		r.step(dt)
		p.read()
		if e.p.phase == inDrop { // fall straight down
			move(r, p, e, e.x, max(r.arena.floorAt(e.x, e.z, 0.35, e.y+1), e.y-9*dt), e.z)
		}
		if r.phase == "over" {
			break
		}
	}
	if r.phase != "over" || p.last["end"] == nil {
		t.Fatalf("phase %s after %.0f s, zone %+v", r.phase, r.time, r.zone)
	}
	if place := p.last["end"]["place"].(float64); place < 1 || place > brPlayers {
		t.Errorf("place %v", place)
	}
	if p.last["land"] == nil || p.last["zone"] == nil || p.last["drop"] == nil {
		t.Errorf("messages missing: land %v zone %v drop %v", p.last["land"], p.last["zone"], p.last["drop"])
	}
	t.Logf("round of %.0f s", r.time)
}

func TestPickupsAndReload(t *testing.T) {
	r, a, ea, _, _ := duel(t, "dm")
	r.items = nil
	r.addItem(itAmr, ea.x, 0, ea.z, 0)
	r.addItem(itVest3, ea.x, 0, ea.z, 0)
	ea.p.mag[ar], ea.p.res[ar] = 3, 10
	r.handle(command{cl: a.c, m: &message{T: "r", W: ar}})
	r.run4(0.1, nil)
	if !ea.p.own[amr] || ea.vest.lv != 3 || len(r.items) != 0 {
		t.Errorf("pickup: own %v vest %v items %d", ea.p.own, ea.vest, len(r.items))
	}
	if ea.p.mag[ar] != 3 {
		t.Error("reloaded at once")
	}
	r.run4(2, nil)
	if ea.p.mag[ar] != 13 || ea.p.res[ar] != 0 {
		t.Errorf("after reload %d + %d", ea.p.mag[ar], ea.p.res[ar])
	}
}

func BenchmarkTickBR(b *testing.B) {
	r := testRoom("br")
	t := &testing.T{}
	p := newPlayer(t, r.hub)
	r.enter(p, "x")
	r.startBR()
	for range 20 * tickRate {
		r.step(dt)
		p.read()
	}
	for n := 0; b.Loop(); n++ {
		if n%(60*tickRate) == 0 && n > 0 { // always measure the first, busiest minute
			b.StopTimer()
			r = testRoom("br")
			r.enter(p, "x")
			r.startBR()
			b.StartTimer()
		}
		r.everyone(func(e *ent) { e.p.lastInput = r.time })
		r.step(dt)
		p.read()
	}
}
