package mabar

import (
	"math"
	"testing"
)

// Everybody lands with empty hands; guns lie in the houses, fewer than there are houses, and the
// strongest one only comes in a supply drop.
func TestEverybodyLandsUnarmed(t *testing.T) {
	r := testRoom("br")
	p := newPlayer(t, r.hub)
	e := r.enter(p, "A")
	r.startBR()
	for _, o := range r.ents {
		if o.wid != fist || o.vest.lv != 0 || o.helm.lv != 0 {
			t.Fatalf("%s starts with weapon %d, vest %d, helmet %d", o.name, o.wid, o.vest.lv, o.helm.lv)
		}
	}
	for w, own := range e.p.own {
		if own != (w == fist) || e.p.res[w] != 0 {
			t.Errorf("weapon %d: owned %v, reserve %d", w, own, e.p.res[w])
		}
	}
	guns := 0
	for _, it := range r.items {
		if it.kind == itAmr {
			t.Error("an AMR lies on the ground")
		}
		if it.kind >= itPistol && it.kind <= itDmr {
			guns++
		}
	}
	if n := len(r.arena.buildings); guns < n/3 || guns > n || len(r.items) > 2*n {
		t.Errorf("%d buildings, %d guns, %d items", n, guns, len(r.items))
	}
}

func TestBotsArmThemselvesAndUseTheBuildings(t *testing.T) {
	r := newRoom(NewHub(), 1, "br", newSeed(), rules{diff: 1, target: 50, size: maxSize("br"), squad: true})
	r.setup()
	t.Logf("map %d", r.seed)
	p := newPlayer(t, r.hub)
	e := r.enter(p, "A")
	r.startBR()
	up, doors, inWall := 0, 0, 0
	inside := map[*ent]int{}
	stuck := map[*ent]place{}
	since := map[*ent]float64{}
	for range 120 * tickRate {
		e.p.lastInput, e.hp = r.time, 100
		r.step(dt)
		p.read()
		doors = max(doors, len(r.arena.openDoors))
		for _, b := range r.ents {
			if b.human() || !b.alive || b.air > 0 {
				continue
			}
			if b.y > 2.5 {
				up++
			}
			// one tick is fine: going up a step, the head can brush the edge of the floor above before it is pushed clear
			if !r.arena.blockedAt(b.x, b.z, 0.25, b.y+0.4, b.y+1.6) {
				inside[b] = 0
			} else if inside[b]++; inside[b] > 2 {
				inWall++
			}
			was := stuck[b]
			if !b.brain.moving || b.brain.state == stEngage || math.Hypot(b.x-was.x, b.z-was.z) > 0.8 || math.Abs(b.y-was.y) > 0.5 {
				stuck[b], since[b] = place{b.x, b.y, b.z}, r.time
			} else if r.time-since[b] > 8 {
				t.Errorf("%s has been stuck for 8 s in state %d at %v", b.name, b.brain.state, was)
				since[b] = r.time
			}
		}
	}
	armed, alive := 0, 0
	for _, b := range r.ents {
		if b.human() || !b.alive {
			continue
		}
		alive++
		if b.wid != fist {
			armed++
		}
		if b.wid == amr {
			t.Errorf("%s has an AMR", b.name)
		}
	}
	if armed*4 < alive*3 || // chance decides who finds a gun; about 15 bots are left by now
		up == 0 || doors == 0 || inWall > 0 {
		t.Errorf("armed %d of %d, ticks upstairs %d, doors open at once %d, ticks inside a wall %d", armed, alive, up, doors, inWall)
	}
}

// upstairs walks a person along the route to the top floor of a building with stairs, as a browser would.
func TestAPersonWalksThroughDoorsAndUpstairs(t *testing.T) {
	r, a, e, _, _ := duel(t, "dm")
	bi := -1
	for i := range r.arena.buildings {
		if b := &r.arena.buildings[i]; b.nf >= 3 && bi < 0 {
			bi = i
		}
	}
	b := &r.arena.buildings[bi]
	q := &r.arena.doors[b.doors[0]]
	e.x, e.y, e.z = q.ox, 0, q.oz
	r.teleport(e, "spawn")
	a.read()
	delete(a.last, "pos")
	walk := func(path []point) {
		for _, w := range path {
			for n := 0; math.Hypot(w.x-e.x, w.z-e.z) > 0.2; n++ {
				if n > 400 {
					t.Fatalf("stuck at %.2f %.2f %.2f on the way to %v", e.x, e.y, e.z, w)
				}
				d := math.Hypot(w.x-e.x, w.z-e.z)
				vx, vz := (w.x-e.x)/d*4, (w.z-e.z)/d*4
				if id, dir, ok := r.arena.doorPush(e.x, e.z, vx, vz, e.y, 0.36); ok && dir != 0 {
					r.handle(command{cl: a.c, m: &message{T: "p", N: id, W: dir}})
				}
				x, z := r.arena.push(e.x+vx*dt, e.z+vz*dt, 0.36, e.y+stepH, e.y+1.7)
				move(r, a, e, x, max(r.arena.floorAt(x, z, 0.3, e.y+stepH), e.y-5*dt), z)
				r.step(dt)
				a.read()
			}
		}
	}
	walk(r.arena.route(-1, 0, e.x, e.z, bi, 2))
	if math.Abs(e.y-2*floorH) > 0.1 {
		t.Errorf("third floor at %.2f m", e.y)
	}
	// what lies on the floor below stays there, what lies here is taken
	r.items = nil
	r.addItem(itSmg, e.x, floorH, e.z, 0)
	r.run4(0.1, nil)
	if e.p.own[smg] {
		t.Error("picked up something a floor below")
	}
	r.addItem(itSmg, e.x, e.y, e.z, 0)
	r.run4(0.1, nil)
	if !e.p.own[smg] {
		t.Error("did not pick up what lies here")
	}
	walk(r.arena.route(bi, e.y, e.x, e.z, -1, 0))
	a.read()
	if a.last["pos"] != nil {
		t.Errorf("pulled back on the way: %v", a.last["pos"])
	}
	if a.evs["o"] == 0 {
		t.Error("nobody was told about the door")
	}
}

func TestDoors(t *testing.T) {
	r, a, e, b, _ := duel(t, "dm")
	q := &r.arena.doors[0]
	stand := func(d float64) { e.x, e.y, e.z = q.x+q.nx*d, 0, q.z+q.nz*d }
	push := func(id, dir int) { r.handle(command{cl: a.c, m: &message{T: "p", N: id, W: dir}}) }
	r.run4(1, nil)
	through := func() bool { return r.arena.los(q.ox, 1.2, q.oz, q.ix, 1.2, q.iz) }
	if through() {
		t.Fatal("a closed door lets bullets through")
	}
	stand(30)
	push(0, -1)
	if q.open != 0 {
		t.Error("opened from 30 m away")
	}
	stand(1)
	push(-1, 1)
	push(len(r.arena.doors), 1)
	push(0, 7)
	e.alive = false
	push(0, -1)
	e.alive = true
	if q.open != 0 {
		t.Error("opened by nonsense or by the dead")
	}
	push(0, -1)
	if q.open != -1 || !through() {
		t.Fatal("did not open")
	}
	push(0, 0)
	if q.open != -1 {
		t.Error("flickers")
	}
	stand(0)
	r.run4(6, func() { e.p.lastInput = r.time })
	if q.open != -1 {
		t.Error("closed on somebody in the doorway")
	}
	stand(8)
	r.run4(3.2, nil)
	if q.open != 0 {
		t.Error("did not close by itself")
	}
	a.read()
	b.read()
	if a.evs["o"] < 2 || b.evs["o"] != 2 {
		t.Errorf("door events: %d for the one who pushed, %d for the other", a.evs["o"], b.evs["o"])
	}
}

func TestFist(t *testing.T) {
	r, a, ea, _, eb := duel(t, "dm")
	ea.p.own[fist], ea.p.mag[fist], ea.wid = true, 1, fist
	fire(r, a, ea, 1, 0, -0.06, -1)
	if eb.hp != 100 {
		t.Error("a punch reached ten metres")
	}
	eb.z = ea.z - 1.5
	for n := range 3 {
		ea.p.nextFire = 0
		fire(r, a, ea, n+2, 0, -0.06, -1)
	}
	if want := 100 - 3*weapons[fist].dmg; math.Abs(eb.hp-want) > 0.1 {
		t.Errorf("hp %v after three punches, want %v", eb.hp, want)
	}
}
