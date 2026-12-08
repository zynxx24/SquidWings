package mabar

import (
	"log"
	"math"
	"math/rand/v2"
	"slices"
	"time"
)

const (
	tickRate    = 40
	snapEvery   = 2 // ticks per snapshot: 20 a second
	dmPlayers   = 16
	brPlayers   = 50
	maxHumans   = 16
	squadSize   = 4
	lobbyTime   = 15.0
	respawnTime = 4.0
	safeTime    = 2.0  // after a respawn
	idleKick    = 60.0 // seconds without any input
	burst       = 1.2  // seconds of movement that may arrive at once after a network stall
	shotDebt    = 0.5  // shots that arrive together after a stall are still the shots that were fired
	rewindMax   = 0.5  // how far back a shot may look
	histLen     = 24
	planeH      = 150.0
	planeV      = 38.0
)

// humanPhase is where a person is in the round; bots are always "playing".
type humanPhase uint8

const (
	inPlane humanPhase = iota
	inDrop
	playing
)

type past struct{ t, x, y, z, crouch float64 }

// person is the part of an entity only people have.
type person struct {
	cl                                *client
	phase                             humanPhase
	own                               [nWeapons]bool
	mag, res                          [nWeapons]int
	meds, reloadW                     int
	reloadAt, nextFire, healAt        float64
	respawnAt, safeUntil, lastInput   float64
	budget, groundAt, groundY         float64 // what is left to move; when and where they last stood
	jumpedAt                          float64
	tp                                uint8 // number of the last teleport; older inputs are ignored
	lastFix                           float64
	ready, done, dirty, ammo, aiming  bool
	seq                               int // number of the last shot handled
	shots, hits, heads, best, longest int
	dealt, taken                      float64
	drops                             int
	killedBy                          string
	events                            []any
}

// ent is one slot of the round: a bot or a person.
type ent struct {
	slot, team, look int
	name             string
	x, y, z          float64
	vx, vz, speed    float64
	yaw, pitch       float64
	hp, crouch, air  float64
	alive            bool
	wid              int
	vest, helm       gear
	kills, deaths    int
	streak           int
	hurtT, fireT     float64
	deadT            float64
	hist             [histLen]past
	brain            brain
	p                *person
}

func (e *ent) human() bool { return e.p != nil }

func (e *ent) targetable() bool {
	return e.alive && e.air <= 0 && (e.p == nil || e.p.phase == playing)
}

func (e *ent) dist(o *ent) float64 { return math.Hypot(e.x-o.x, e.z-o.z) }

// scale: bots are drawn and hit a little larger; people use the same body so nobody has a smaller target.
func (e *ent) scale() float64 { return bodyScale }

// at is where the entity was at time t, for shots aimed at what the shooter saw.
func (e *ent) at(t float64) past {
	now := past{math.Inf(1), e.x, e.y, e.z, e.crouch}
	after := now
	for i := range e.hist { // newest first
		h := e.hist[i]
		if h.t == 0 {
			break
		}
		if h.t <= t {
			if math.IsInf(after.t, 1) {
				return now
			}
			k := (t - h.t) / max(after.t-h.t, 1e-6)
			return past{t, h.x + (after.x-h.x)*k, h.y + (after.y-h.y)*k, h.z + (after.z-h.z)*k, h.crouch}
		}
		after = h
	}
	return after
}

func (e *ent) remember(t float64) {
	copy(e.hist[1:], e.hist[:histLen-1])
	e.hist[0] = past{t, e.x, e.y, e.z, e.crouch}
}

// measure derives a person's velocity from where they were a few ticks ago; bots use it to lead their shots.
func (e *ent) measure() {
	old := e.hist[6]
	if old.t == 0 || e.hist[0].t <= old.t {
		e.vx, e.vz, e.speed = 0, 0, 0
		return
	}
	dt := e.hist[0].t - old.t
	e.vx, e.vz = (e.x-old.x)/dt, (e.z-old.z)/dt
	if m := math.Hypot(e.vx, e.vz); m > 7 {
		e.vx, e.vz = e.vx/m*7, e.vz/m*7
	}
	e.speed = math.Hypot(e.vx, e.vz)
}

type circle struct{ cx, cz, r float64 }

type zone struct {
	circle
	from, next circle
	idx        int
	state      string // wait, shrink, final
	t          float64
}

type zonePhase struct{ wait, shrink, r, dps float64 }

var zonePhases = []zonePhase{{60, 45, 270, 1}, {45, 40, 170, 2}, {40, 35, 100, 3}, {32, 30, 55, 5}, {25, 25, 28, 7}, {20, 20, 12, 10}, {15, 18, 3, 13}}

var dropTimes = []float64{80, 175, 270, 360}

type supply struct {
	id            int
	x, z, y, at   float64
	landed, taken bool
}

type plane struct{ x, z, dx, dz, length float64 }

// command is one message of a client, handled by the room's own goroutine.
type command struct {
	cl    *client
	name  string // with join
	m     *message
	in    *input
	join  bool
	leave bool
}

type room struct {
	hub     *Hub
	id      int
	done    chan struct{} // closed when the round's goroutine ends
	ticks   int
	mode    string
	seed    uint32
	arena   *arena
	rnd     *rand.Rand
	diff    difficulty
	rules   rules
	cmds    chan command
	ents    []*ent
	waiting []*ent // people in the lobby of a battle royale
	phase   string // lobby, play, over
	time    float64
	phaseT  float64
	zone    zone
	plane   plane
	dropI   int
	drops   []*supply
	items   []*item
	itemID  int
	lootT   float64
	near    []*group
	winner  *ent
	names   []string

	// guarded by hub.mu: the hub picks a room by these
	humans int
	open   bool
}

// rules are what the person who opened the room chose. Places nobody takes are played by bots.
type rules struct {
	diff, target, size int
	squad              bool   // battle royale: people share squads instead of being enemies
	owner              string // empty for a room the game opened by itself
}

func maxSize(mode string) int {
	if mode == "dm" {
		return dmPlayers
	}
	return brPlayers
}

// places is how many people fit.
func (ru rules) places() int { return min(maxHumans, ru.size) }

func newRoom(h *Hub, id int, mode string, seed uint32, ru rules) *room {
	src := rand.NewPCG(uint64(time.Now().UnixNano()), uint64(id))
	return &room{hub: h, id: id, mode: mode, seed: seed, rnd: rand.New(src), diff: difficulties[ru.diff], rules: ru,
		cmds: make(chan command, 256), done: make(chan struct{}), open: true}
}

// setup builds the map and the first round; it runs in the room's goroutine, not in the hub's lock.
func (r *room) setup() {
	r.buildMap()
	if r.mode == "dm" {
		r.startDM()
	} else {
		r.phase, r.phaseT = "lobby", lobbyTime
	}
}

func (r *room) buildMap() {
	r.arena = newArena(r.seed, r.mode)
	r.arena.rnd = rng{r.rnd.Uint32()} // the seed is known to everyone; where people and loot appear is not
}

func (r *room) run() {
	tick := time.NewTicker(time.Second / tickRate)
	defer tick.Stop()
	defer close(r.done)
	defer r.hub.drop(r)
	defer func() {
		if p := recover(); p != nil { // one broken round must not take the whole gateway down
			log.Printf("[mabar] room %d stopped: %v", r.id, p)
			r.everyone(func(e *ent) {
				e.p.cl.room.CompareAndSwap(r, nil)
				e.p.cl.say(map[string]any{"t": "no", "why": "server"})
			})
		}
	}()
	r.setup()
	last := time.Now()
	empty := 0.0
	for {
		select {
		case c := <-r.cmds:
			r.handle(c)
		case now := <-tick.C:
			dt := min(now.Sub(last).Seconds(), 0.1)
			last = now
			r.step(dt)
			if r.hub.humansIn(r) > 0 {
				empty = 0
			} else if empty += dt; empty > 5 || r.phase == "over" {
				if r.hub.closeIfEmpty(r) {
					return
				}
			}
		}
	}
}

func (r *room) everyone(fn func(*ent)) {
	for _, e := range r.ents {
		if e.human() {
			fn(e)
		}
	}
	for _, e := range r.waiting {
		fn(e)
	}
}

func (r *room) find(cl *client) *ent {
	for _, e := range r.ents {
		if e.p != nil && e.p.cl == cl {
			return e
		}
	}
	for _, e := range r.waiting {
		if e.p.cl == cl {
			return e
		}
	}
	return nil
}

// ---------------------------------------------------------------- round setup

func (r *room) shuffleNames() {
	r.names = slices.Clone(botNames)
	r.rnd.Shuffle(len(r.names), func(i, j int) { r.names[i], r.names[j] = r.names[j], r.names[i] })
}

func (r *room) botName(slot int) string { return r.names[slot%len(r.names)] }

func (r *room) startDM() {
	r.phase, r.phaseT, r.time, r.winner = "play", 0, 1, nil
	r.shuffleNames()
	old := r.ents
	if len(old) > 0 { // every round on a new map
		r.seed = newSeed()
		r.buildMap()
	}
	r.ents = make([]*ent, 0, r.rules.size)
	for i := range r.rules.size {
		e := &ent{slot: i, look: i}
		if i < len(old) && old[i].human() && !old[i].p.done {
			e = &ent{slot: i, look: i, name: old[i].name, team: old[i].team, p: &person{cl: old[i].p.cl}}
			r.ents = append(r.ents, e)
			continue
		}
		r.ents = append(r.ents, e)
		r.makeBot(e, r.botName(i), r.spawnPoint(15), -1)
	}
	r.items, r.lootT = nil, 0
	r.scatter(1)
	r.everyone(r.sendRoom)
	r.everyone(r.respawnHuman)
}

func (r *room) startBR() {
	r.phase, r.phaseT, r.time = "play", 0, 1
	r.shuffleNames()
	r.hub.setOpen(r, false)
	R := r.rnd.Float64
	a, side := R()*twoPi, (R()-0.5)*r.arena.R*0.6
	dx, dz := math.Cos(a), math.Sin(a)
	r.plane = plane{-dx*r.arena.R*1.08 - dz*side, -dz*r.arena.R*1.08 + dx*side, dx, dz, r.arena.R * 2.16}
	r.zone = zone{circle: circle{0, 0, r.arena.R + 2}, state: "wait", t: zonePhases[0].wait}
	r.pickNext()
	r.ents = r.ents[:0]
	squads := len(r.waiting) // everyone for themselves
	if r.rules.squad {
		squads = (len(r.waiting) + squadSize - 1) / squadSize
	}
	for i, e := range r.waiting {
		e.slot, e.look, e.team = i, i, i*squads/len(r.waiting)
		e.hp, e.alive = 100, true
		p := e.p
		p.phase, p.meds, p.lastInput = inPlane, 1, r.time
		p.own, e.wid = [nWeapons]bool{fist: true}, fist // guns lie in the houses
		for w := range weapons {
			p.mag[w] = weapons[w].mag
		}
		p.dirty, p.ammo = true, true
		r.ents = append(r.ents, e)
	}
	r.waiting = nil
	used := map[int]bool{}
	for i := len(r.ents); i < r.rules.size; i++ {
		e := &ent{slot: i, look: i}
		r.ents = append(r.ents, e)
		at, bldg := r.landingSpot(used)
		r.makeBot(e, r.botName(i), at, bldg)
	}
	r.items = nil
	r.scatter(1)
	r.everyone(r.sendRoom)
}

// landingSpot is the door of a building far from those already taken.
func (r *room) landingSpot(used map[int]bool) (point, int) {
	bi, bs := r.rnd.IntN(len(r.arena.buildings)), -1.0
	for k := range r.arena.buildings {
		if len(used) == 0 {
			break
		}
		if used[k] && len(used) < len(r.arena.buildings) {
			continue
		}
		md := 1e9
		for u := range used {
			md = min(md, math.Hypot(r.arena.buildings[u].cx-r.arena.buildings[k].cx, r.arena.buildings[u].cz-r.arena.buildings[k].cz))
		}
		if md += r.rnd.Float64() * 14; md > bs {
			bi, bs = k, md
		}
	}
	used[bi] = true
	d := &r.arena.doors[r.arena.buildings[bi].doors[0]]
	p := point{d.ox + (r.rnd.Float64()-0.5)*5, d.oz + (r.rnd.Float64()-0.5)*5}
	if r.arena.blockedAt(p.x, p.z, 0.6, 0, 3.4) {
		return point{d.ox, d.oz}, bi
	}
	return p, bi
}

// spawnPoint is a free spot at least minD away from everyone alive, or the farthest of those tried.
func (r *room) spawnPoint(minD float64) point {
	best, bs := point{}, -1.0
	for range 14 {
		p := r.arena.openPoint(r.arena.R*0.9, 1)
		md := 1e9
		for _, o := range r.ents {
			if o.alive {
				md = min(md, math.Hypot(p.x-o.x, p.z-o.z))
			}
		}
		if md >= minD {
			return p
		}
		if md > bs {
			best, bs = p, md
		}
	}
	return best
}

func (r *room) respawnHuman(e *ent) {
	s := r.spawnPoint(24)
	p := e.p
	e.hp, e.alive, e.y, e.vx, e.vz, e.streak, e.crouch = 100, true, 0, 0, 0, 0, 0
	e.x, e.z, e.yaw = s.x, s.z, math.Atan2(s.x, s.z)
	e.vest, e.helm, e.wid = newGear(1, &vests), gear{}, ar
	p.phase, p.meds, p.own = playing, 1, [nWeapons]bool{pistol: true, ar: true, fist: true}
	for w := range weapons {
		p.mag[w], p.res[w] = weapons[w].mag, 0
	}
	p.res[pistol], p.res[ar] = 36, 120
	p.reloadAt, p.healAt, p.nextFire = 0, 0, 0
	p.safeUntil, p.lastInput, p.dirty, p.ammo = r.time+safeTime, r.time, true, true
	r.teleport(e, "spawn")
}

// teleport puts a person somewhere and ignores their position until they confirm it.
func (r *room) teleport(e *ent, why string) {
	if why == "fix" && e.p.phase == playing { // back on the ground, or a refused climb would become the new ground
		e.y = r.arena.floorAt(e.x, e.z, 0.35, e.y+0.2)
	}
	e.p.tp++
	e.hist = [histLen]past{}
	e.p.budget, e.p.groundAt, e.p.groundY = 1, r.time, e.y
	e.p.cl.say(map[string]any{"t": "pos", "x": r2(e.x), "y": r2(e.y), "z": r2(e.z), "yaw": r2(e.yaw), "n": e.p.tp, "why": why})
}

// ---------------------------------------------------------------- people coming and going

func (r *room) handle(c command) {
	switch {
	case c.join:
		r.join(c.cl, c.name)
		return
	case c.leave:
		r.leave(c.cl)
		return
	}
	e := r.find(c.cl)
	if e == nil {
		return
	}
	e.p.lastInput = r.time
	if c.in != nil {
		r.onInput(e, c.in)
		return
	}
	switch c.m.T {
	case "go":
		e.p.ready = true
		r.sayLobby()
	case "s":
		r.onShot(e, c.m)
	case "r":
		if w := c.m.W; e.alive && w >= 0 && w < nWeapons && e.p.own[w] && e.p.res[w] > 0 && e.p.mag[w] < weapons[w].mag && e.p.reloadAt == 0 {
			e.p.reloadW, e.p.reloadAt = w, r.time+weapons[w].reloadP*0.92
		}
	case "h":
		e.p.healAt = 0
		if c.m.On && e.alive && e.p.meds > 0 && e.hp < 100 && e.p.phase == playing {
			e.p.healAt, e.p.reloadAt = r.time+2.5, 0 // both hands are on the medkit, as in gun.js
		}
	case "p":
		r.onDoor(e, c.m.N, c.m.W)
	case "j":
		if r.phase == "play" && e.p.phase == inPlane && r.overIsland() {
			r.jump(e)
		}
	}
}

func (r *room) join(cl *client, name string) {
	if r.mode == "br" {
		if r.phase != "lobby" {
			r.refuse(cl, "started")
			return
		}
		e := &ent{slot: len(r.waiting), name: name, p: &person{cl: cl, lastInput: r.time}}
		r.waiting = append(r.waiting, e)
		if len(r.waiting) > 1 { // a friend came in: give everyone a moment more
			r.phaseT = max(r.phaseT, 8)
		}
		r.sayLobby()
		return
	}
	// the weakest bot makes room
	var slot *ent
	for _, e := range r.ents {
		if !e.human() && (slot == nil || e.kills < slot.kills) {
			slot = e
		}
	}
	if slot == nil {
		r.refuse(cl, "full")
		return
	}
	*slot = ent{slot: slot.slot, look: slot.look, name: name, team: 1000 + slot.slot, p: &person{cl: cl}}
	r.forget(slot)
	if r.phase == "over" { // nobody wants to look at a finished round
		r.startDM()
		return
	}
	r.sendRoom(slot)
	r.respawnHuman(slot)
	r.tell(slot, map[string]any{"t": "ent", "e": r.describe(slot), "joined": true})
}

func (r *room) refuse(cl *client, why string) {
	cl.room.CompareAndSwap(r, nil)
	r.hub.left(r)
	cl.say(map[string]any{"t": "no", "why": why})
}

func (r *room) leave(cl *client) {
	e := r.find(cl)
	r.hub.left(r)
	if e == nil {
		return
	}
	if i := slices.Index(r.waiting, e); i >= 0 {
		r.waiting = slices.Delete(r.waiting, i, i+1)
		r.sayLobby()
		return
	}
	r.forget(e)
	if r.mode == "br" {
		e.p = nil
		e.name += " (keluar)"
		if e.alive {
			e.alive = false
			r.tellAll(map[string]any{"t": "ent", "e": r.describe(e)})
			r.checkLast()
		}
		return
	}
	name, kills, deaths := e.name, e.kills, e.deaths
	*e = ent{slot: e.slot, look: e.look}
	r.makeBot(e, r.botName(e.slot), r.spawnPoint(15), -1)
	e.kills, e.deaths = kills/2, deaths
	r.tellAll(map[string]any{"t": "ent", "e": r.describe(e), "left": name})
}

// forget makes every bot drop an entity that was replaced.
func (r *room) forget(e *ent) {
	for _, o := range r.ents {
		if o.brain.tgt == e {
			o.brain.tgt = nil
		}
	}
}

// ---------------------------------------------------------------- one tick

func (r *room) step(dt float64) {
	r.time += dt
	switch r.phase {
	case "lobby":
		r.lobbyTick(dt)
		return
	case "over":
		if r.phaseT += dt; r.mode == "dm" && r.phaseT > 6 {
			r.startDM()
		}
		return
	}
	if r.mode == "br" {
		r.zoneTick(dt)
		r.supplyTick(dt)
	}
	for _, e := range r.ents {
		e.hurtT, e.fireT = max(0, e.hurtT-dt), max(0, e.fireT-dt)
		if e.human() {
			r.humanTick(e, dt)
		} else if e.alive {
			r.think(e, dt)
			if e.air <= 0 {
				r.moveBot(e, dt)
			}
		} else if e.deadT += dt; r.mode == "dm" && e.deadT > 4 {
			k, d := e.kills, e.deaths
			r.makeBot(e, e.name, r.spawnPoint(22), -1)
			e.kills, e.deaths = k, d
		}
	}
	if r.phase != "play" {
		return
	}
	r.arena.tickDoors(dt, func(q *door) bool {
		return slices.ContainsFunc(r.ents, func(e *ent) bool { return e.targetable() && e.y < 2 && q.inWay(e.x, e.z) })
	}, r.sayDoor)
	r.separate()
	if r.mode == "br" {
		dps := zonePhases[r.zone.idx].dps * dt
		for _, e := range r.ents {
			if e.targetable() && math.Hypot(e.x-r.zone.cx, e.z-r.zone.cz) > r.zone.r {
				r.damage(e, dps, false, nil, -1)
			}
		}
	}
	for _, e := range r.ents {
		e.remember(r.time)
		if e.human() {
			e.measure()
		}
	}
	r.itemTick(dt)
	if r.ticks++; r.ticks%snapEvery == 0 {
		r.flush()
	}
}

func (r *room) lobbyTick(dt float64) {
	if len(r.waiting) == 0 {
		r.phaseT = lobbyTime
		return
	}
	before := math.Ceil(r.phaseT)
	r.phaseT -= dt
	for _, e := range r.waiting {
		e.p.lastInput = r.time
	}
	if r.phaseT <= 0 || !slices.ContainsFunc(r.waiting, func(e *ent) bool { return !e.p.ready }) {
		r.startBR()
	} else if math.Ceil(r.phaseT) != before {
		r.sayLobby()
	}
}

func (r *room) separate() {
	for i, a := range r.ents {
		if a.human() || !a.targetable() {
			continue
		}
		for _, c := range r.ents[i+1:] {
			if c.human() || !c.targetable() {
				continue
			}
			dx, dz := c.x-a.x, c.z-a.z
			if d2 := dx*dx + dz*dz; d2 < 0.64 && d2 > 1e-6 && math.Abs(c.y-a.y) < 1.2 {
				d := math.Sqrt(d2)
				p := (0.8 - d) * 0.5 / d
				a.x, a.z, c.x, c.z = a.x-dx*p, a.z-dz*p, c.x+dx*p, c.z+dz*p
			}
		}
	}
}

func (r *room) humanTick(e *ent, dt float64) {
	p := e.p
	if r.time-p.lastInput > idleKick {
		p.cl.close("idle")
		return
	}
	p.budget = min(p.budget+dt*speedCap(p.phase), speedCap(p.phase)*burst)
	switch {
	case p.phase == inPlane:
		pl := r.plane
		t := r.planeDist()
		e.x, e.z, e.y = pl.x+pl.dx*t, pl.z+pl.dz*t, planeH
		if t > pl.length*0.5 && !r.overIsland() {
			r.jump(e)
		}
		return
	case p.phase == inDrop && r.time-p.jumpedAt > 40:
		r.land(e) // a parachute never takes this long
	}
	if !e.alive {
		if r.mode == "dm" && r.time >= p.respawnAt {
			r.respawnHuman(e)
		}
		return
	}
	if p.reloadAt > 0 && r.time >= p.reloadAt {
		w := p.reloadW
		n := min(weapons[w].mag-p.mag[w], p.res[w])
		if w == shotgun {
			n = min(n, 1)
		}
		p.mag[w] += n
		p.res[w] -= n
		p.reloadAt, p.dirty, p.ammo = 0, true, true
		if w == shotgun && p.mag[w] < weapons[w].mag && p.res[w] > 0 {
			p.reloadAt = r.time + weapons[w].reloadP*0.96
		}
	}
	if p.healAt > 0 && r.time >= p.healAt {
		p.healAt = 0
		p.meds--
		e.hp = min(100, e.hp+45)
		p.dirty = true
	}
}

// ---------------------------------------------------------------- what people send

func speedCap(ph humanPhase) float64 {
	if ph == inDrop {
		return 30
	}
	return 8.6
}

// onInput accepts a position when a person could really have got there since the last one.
func (r *room) onInput(e *ent, in *input) {
	p := e.p
	e.yaw, e.pitch = in.yaw, in.pitch
	p.aiming = in.flags&2 != 0
	if in.tp != p.tp || !e.alive || p.phase == inPlane || r.phase != "play" {
		return
	}
	if in.wid < nWeapons && p.own[in.wid] && in.wid != e.wid {
		e.wid = in.wid
		p.reloadAt = 0
		p.nextFire = max(p.nextFire, r.time+0.2)
	}
	e.crouch = 0
	if in.flags&1 != 0 {
		e.crouch = 1
	}
	dx, dz := in.x-e.x, in.z-e.z
	d := math.Hypot(dx, dz)
	ok := d <= p.budget+0.15 && math.Hypot(in.x, in.z) <= r.arena.R+26
	if p.phase == inDrop {
		ok = ok && in.y <= e.y+0.5 && in.y >= e.y-12
	} else {
		ok = ok && r.canStand(e, in, d)
	}
	if !ok {
		if r.time-p.lastFix > 0.25 {
			p.lastFix = r.time
			r.teleport(e, "fix")
		}
		return
	}
	p.budget -= d
	if e.speed > 5.2 && r.rnd.Float64() < 0.08 {
		r.noise(in.x, in.y, in.z, 16, e)
	}
	e.x, e.y, e.z = in.x, in.y, in.z
	if p.phase == inDrop && e.y <= r.arena.floorAt(e.x, e.z, 0.35, e.y+1.2)+0.1 {
		r.land(e)
	}
}

// canStand: not inside a wall, not through one, and no higher than a jump allows.
func (r *room) canStand(e *ent, in *input, d float64) bool {
	p := e.p
	if in.y < -0.05 || in.y > 60 || r.arena.blockedAt(in.x, in.z, 0.2, in.y+0.5, in.y+1.5) {
		return false
	}
	if d > 0.5 && !r.arena.clear(e.x, e.y+1.1, e.z, in.x, in.y+1.1, in.z, false) {
		return false
	}
	if in.y <= r.arena.floorAt(in.x, in.z, 0.4, in.y+0.2)+0.12 {
		// standing: a step up, or the end of a jump that could reach it
		if in.y > max(e.y, p.groundY)+1.5 {
			return false
		}
		p.groundAt, p.groundY = r.time, in.y
		return true
	}
	fall := max(0, r.time-p.groundAt-0.36-0.3) // after the top of a jump, with room for a late packet
	return in.y <= p.groundY+1.5-7.25*fall*fall
}

func (r *room) jump(e *ent) {
	e.p.phase, e.p.jumpedAt = inDrop, r.time
	e.y = planeH - 3
	r.teleport(e, "jump")
}

func (r *room) land(e *ent) {
	e.p.phase = playing
	e.y = r.arena.floorAt(e.x, e.z, 0.35, e.y+1.2)
	x, z := r.keepInside(e.x, e.z)
	x, z = r.arena.push(x, z, 0.36, e.y+0.38, e.y+1.7)
	moved := math.Hypot(x-e.x, z-e.z) > 0.5
	e.x, e.z = x, z
	e.p.safeUntil = r.time + 1
	e.p.budget, e.p.groundY, e.p.groundAt = 2, e.y, r.time
	e.p.cl.say(map[string]any{"t": "land"})
	if moved {
		r.teleport(e, "fix")
	}
}

// onShot fires a person's weapon. The directions come from the browser, so what the player sees is
// what is judged; rate, ammunition, cone, origin and the moment in the past are checked here.
func (r *room) onShot(e *ent, m *message) {
	p, w := e.p, m.W
	p.seq = m.N
	refused := true
	defer func() {
		if refused { // the browser already counted this shot: give it the real numbers
			p.dirty, p.ammo = true, true
		}
	}()
	if !e.targetable() || r.phase != "play" || w < 0 || w >= nWeapons || w != e.wid || !p.own[w] || p.mag[w] <= 0 {
		return
	}
	W := &weapons[w]
	if len(m.D) != W.pellets*3 || len(m.O) != 3 || r.time < p.nextFire-shotDebt || !finite(m.D) || !finite(m.O) {
		return
	}
	if w == shotgun {
		p.reloadAt = 0
	} else if p.reloadAt > 0 {
		return
	}
	p.nextFire = max(r.time, p.nextFire) + W.interval*0.97
	refused = false
	if w != fist {
		p.mag[w]--
	}
	p.shots++
	p.healAt, p.safeUntil = 0, 0
	e.fireT = 0.15
	ox, oy, oz := e.x, e.y+1.62-e.crouch*0.5, e.z
	if dx, dy, dz := m.O[0]-ox, m.O[1]-oy, m.O[2]-oz; dx*dx+dy*dy+dz*dz < 1.7 && r.arena.los(ox, oy, oz, m.O[0], m.O[1], m.O[2]) {
		ox, oy, oz = m.O[0], m.O[1], m.O[2]
	}
	when := clamp(m.At/1000, r.time-rewindMax, r.time)
	type tally struct {
		dmg  float64
		head bool
		at   shotEnd
	}
	hits := map[*ent]*tally{}
	var ends []shotEnd
	var ax, ay, az float64
	for i := range W.pellets {
		dx, dy, dz := m.D[i*3], m.D[i*3+1], m.D[i*3+2]
		l := math.Sqrt(dx*dx + dy*dy + dz*dz)
		if l < 0.5 || l > 2 {
			return
		}
		dx, dy, dz = dx/l, dy/l, dz/l
		if i == 0 {
			ax, ay, az = dx, dy, dz
		} else if dx*ax+dy*ay+dz*az < math.Cos(2*W.cone*1.6) { // pellets stay within one cone of each other
			continue
		}
		far := 400.0
		if w == fist {
			far = reach + 0.3 // both have moved a little since
		}
		wall := r.wallDist(ox, oy, oz, dx, dy, dz, far)
		type found struct {
			o    *ent
			t    float64
			head bool
		}
		var fs []found
		for _, o := range r.ents {
			if o == e || o.team == e.team || !o.targetable() {
				continue
			}
			q := o.at(when)
			if t, head, ok := hitBody(q.x, q.y, q.z, q.crouch, o.scale(), ox, oy, oz, dx, dy, dz); ok && t < wall {
				fs = append(fs, found{o, t, head})
			}
		}
		slices.SortFunc(fs, func(a, b found) int {
			if a.t < b.t {
				return -1
			}
			return 1
		})
		end := wall
		for k, f := range fs {
			if k >= W.pen {
				break
			}
			h := hits[f.o]
			if h == nil {
				h = &tally{at: shotEnd{ox + dx*f.t, oy + dy*f.t, oz + dz*f.t, true}}
				hits[f.o] = h
			}
			dealt, _ := r.damage(f.o, damageAt(w, f.t, f.head), f.head, e, w)
			h.dmg += dealt
			h.head = h.head || f.head
			if k == W.pen-1 {
				end = f.t
			}
		}
		if len(ends) < 3 {
			end = min(end, 160)
			ends = append(ends, shotEnd{ox + dx*end, oy + dy*end, oz + dz*end, len(fs) > 0})
		}
	}
	r.sayShot(e, ends)
	r.noise(e.x, e.y, e.z, loud[w], e)
	if len(hits) > 0 {
		p.hits++
	}
	for o, h := range hits {
		p.dealt += h.dmg
		if h.dmg > 0 {
			p.event("h", o.slot, math.Round(h.dmg*10)/10, h.head, !o.alive, r2(h.at.x), r2(h.at.y), r2(h.at.z))
		}
	}
}

func finite(v []float64) bool {
	for _, x := range v {
		if math.IsNaN(x) || math.Abs(x) > 1e4 {
			return false
		}
	}
	return true
}

// onDoor: somebody pushed a door. The browser already moved it, so a refusal sends the real state back.
func (r *room) onDoor(e *ent, id, dir int) {
	if r.phase != "play" || id < 0 || id >= len(r.arena.doors) || dir < -1 || dir > 1 {
		return
	}
	q := &r.arena.doors[id]
	if !e.targetable() || e.y > 2 || math.Hypot(e.x-q.x, e.z-q.z) > q.wd+2 || r.arena.clock-q.at < doorWait/2 || !r.moveDoor(id, dir) {
		e.p.event("o", id, q.open)
	}
}

func (r *room) moveDoor(id, dir int) bool {
	ok := r.arena.setDoor(id, dir)
	if ok {
		r.sayDoor(id)
	}
	return ok
}

func (r *room) sayDoor(id int) {
	r.everyone(func(e *ent) { e.p.event("o", id, r.arena.doors[id].open) })
}

// ---------------------------------------------------------------- damage and death

func (r *room) damage(v *ent, dmg float64, head bool, k *ent, w int) (float64, bool) {
	if !v.alive || (v.human() && r.time < v.p.safeUntil) {
		return 0, false
	}
	if k != nil {
		if head {
			dmg = v.helm.absorb(dmg, &helmets)
		} else {
			dmg = v.vest.absorb(dmg, &vests)
		}
		v.hurtT = 0.14
	}
	dealt := min(dmg, v.hp)
	v.hp -= dmg
	if v.human() {
		p := v.p
		p.dirty = true
		p.taken += dealt
		if k != nil {
			p.healAt = 0
			p.event("u", k.slot, r2(dmg), head, r2(k.x), r2(k.z))
		}
	} else if k != nil {
		B := &v.brain
		B.alertT, B.healT = 6, 0
		if B.tgt == nil && v.wid != fist {
			B.lastSeen, B.hunt = &place{k.x, k.y, k.z}, 5
			v.startHunt()
		}
	}
	if v.hp > 0 {
		return dealt, false
	}
	r.kill(v, k, w, head)
	return dealt, true
}

func (r *room) kill(v, k *ent, w int, head bool) {
	v.hp, v.alive, v.deadT, v.streak = 0, false, 0, 0
	v.deaths++
	killer := -1
	if k != nil {
		killer = k.slot
		k.kills++
		k.streak++
		if k.human() {
			k.p.dirty = true
			k.p.best = max(k.p.best, k.streak)
			k.p.longest = max(k.p.longest, int(k.dist(v)))
			if head {
				k.p.heads++
			}
		}
	}
	r.everyone(func(e *ent) { e.p.event("d", v.slot, killer, w, head) })
	r.dropLoot(v)
	if v.human() {
		v.p.respawnAt, v.p.reloadAt, v.p.healAt = r.time+respawnTime, 0, 0
		v.p.killedBy = ""
		if k != nil {
			v.p.killedBy = k.name
		}
	}
	if r.mode == "br" {
		r.checkLast()
	} else if k != nil && k.kills >= r.rules.target && r.phase == "play" {
		r.finishDM(k)
	}
}

func (r *room) finishDM(winner *ent) {
	r.phase, r.phaseT, r.winner = "over", 0, winner
	r.flush()
	rows := r.board()
	r.everyone(func(e *ent) {
		place := 1 + slices.IndexFunc(rows, func(i entInfo) bool { return i.Slot == e.slot })
		r.sendEnd(e, e == winner, place, rows)
	})
}

// checkLast ends the battle royale for a squad when its last member fell, and for everyone when one team is left.
func (r *room) checkLast() {
	if r.phase != "play" {
		return
	}
	alive := map[int]bool{}
	for _, e := range r.ents {
		if e.alive {
			alive[e.team] = true
		}
	}
	for _, e := range r.ents {
		if e.human() && !e.p.done && !alive[e.team] {
			r.endBR(e, false, len(alive)+1)
		}
	}
	if len(alive) > 1 {
		return
	}
	for _, e := range r.ents {
		if e.human() && !e.p.done && alive[e.team] {
			r.endBR(e, true, 1)
		}
	}
	r.phase, r.phaseT = "over", 0
}

func (r *room) endBR(e *ent, win bool, place int) {
	e.p.done = true
	r.flushOne(e)
	r.sendEnd(e, win, place, nil)
}

// ---------------------------------------------------------------- zone, plane and supplies

func (r *room) zoneSoon() bool { return r.zone.state == "shrink" || r.zone.t < 10 }

func (r *room) pickNext() {
	z, ph := &r.zone, zonePhases[r.zone.idx]
	a, d := r.rnd.Float64()*twoPi, r.rnd.Float64()*max(0, z.r-ph.r)*0.8
	z.next = circle{z.cx + math.Cos(a)*d, z.cz + math.Sin(a)*d, ph.r}
}

func (r *room) zoneTick(dt float64) {
	z := &r.zone
	ph := zonePhases[z.idx]
	if z.state == "final" {
		return
	}
	z.t -= dt
	if z.state == "shrink" {
		k := 1 - max(0, z.t)/ph.shrink
		k = k * k * (3 - 2*k)
		z.circle = circle{z.from.cx + (z.next.cx-z.from.cx)*k, z.from.cz + (z.next.cz-z.from.cz)*k, z.from.r + (z.next.r-z.from.r)*k}
	}
	if z.t > 0 {
		return
	}
	switch {
	case z.state == "wait":
		z.state, z.t, z.from = "shrink", ph.shrink, z.circle
	case z.idx < len(zonePhases)-1:
		z.circle = z.next
		z.idx++
		z.state, z.t = "wait", zonePhases[z.idx].wait
		r.pickNext()
	default:
		z.circle, z.state, z.t = z.next, "final", 0
	}
	r.tellAll(map[string]any{"t": "zone", "z": r.zoneInfo()})
}

func (r *room) planeDist() float64 { return (r.time - 1) * planeV }

func (r *room) overIsland() bool {
	t := r.planeDist()
	return math.Hypot(r.plane.x+r.plane.dx*t, r.plane.z+r.plane.dz*t) < r.arena.R*0.92
}

func (r *room) dropByID(id int) *supply {
	for _, d := range r.drops {
		if d.id == id {
			return d
		}
	}
	return nil
}

func (r *room) supplyTick(dt float64) {
	if r.dropI < len(dropTimes) && r.time >= dropTimes[r.dropI] && r.zone.state != "final" {
		z := r.zone.next
		for range 12 {
			a, d := r.rnd.Float64()*twoPi, math.Sqrt(r.rnd.Float64())*z.r*0.6
			x, y := z.cx+math.Cos(a)*d, z.cz+math.Sin(a)*d
			if !r.arena.blockedAt(x, y, 1.4, 0, 6) {
				s := &supply{id: r.dropI, x: x, z: y, y: 120, at: r.time}
				r.drops = append(r.drops, s)
				r.tellAll(map[string]any{"t": "drop", "i": s.id, "x": r2(x), "z": r2(y), "y": 120})
				break
			}
		}
		r.dropI++
	}
	for _, d := range r.drops {
		if d.taken {
			continue
		}
		if d.y = max(0, d.y-6.5*dt); d.y == 0 {
			d.landed = true
		}
		if !d.landed {
			continue
		}
		for _, e := range r.ents {
			if e.human() && e.targetable() && e.y < 2 && math.Hypot(e.x-d.x, e.z-d.z) < 2.3 {
				r.claimDrop(e, d)
				break
			}
		}
	}
}

func (r *room) claimDrop(e *ent, d *supply) {
	if d.taken || !d.landed {
		return
	}
	d.taken = true
	if e.human() {
		p := e.p
		e.vest, e.helm = newGear(3, &vests), newGear(3, &helmets)
		p.own[amr], p.mag[amr], p.res[amr] = true, weapons[amr].mag, weapons[amr].capacity
		p.meds = min(5, p.meds+2)
		p.drops++
		p.dirty, p.ammo = true, true
	} else {
		e.vest, e.helm = newGear(2, &vests), newGear(2, &helmets) // the best of the drop is for people
		e.arm(dmr)
		e.brain.meds += 2
	}
	r.tellAll(map[string]any{"t": "took", "i": d.id, "s": e.slot})
}
