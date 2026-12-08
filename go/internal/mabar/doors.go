package mabar

import (
	"math"
	"slices"
)

// Doors and routes through buildings, the same rules as arena.js. A closed leaf stops bodies,
// bullets and sight. Pushing it opens it away from the pusher, it closes by itself once the doorway
// has been empty for a while, and an open leaf pushed from behind closes too.

const (
	doorIdle = 3.0 // seconds an empty doorway stays open
	doorWait = 0.5 // between two changes of one door, so it never flickers
)

type door struct {
	x, z, nx, nz   float64
	ox, oz, ix, iz float64 // a step outside and inside
	wd             float64
	open           int // 0 closed, 1 leaf swung outwards, -1 inwards
	idle, at       float64
	s              solid
}

func (a *arena) addDoor(b *building, g int, s side, o opening) {
	x, z, nx, nz := b.cx+o.p, s.f, 0.0, s.n
	hx, hz := o.wd/2, 0.05
	if !s.alongX {
		x, z, nx, nz = s.f, b.cz+o.p, s.n, 0
		hx, hz = hz, hx
	}
	q := door{
		x: x, z: z, nx: nx, nz: nz, wd: o.wd, at: -9,
		ox: x + float64(nx*3.2), oz: z + float64(nz*3.2), ix: x - float64(nx*2.2), iz: z - float64(nz*2.2),
		s: solid{x - hx, x + hx, 0, doorH, z - hz, z + hz, "door"},
	}
	id := len(a.doors)
	a.doors = append(a.doors, q)
	b.doors = append(b.doors, id)
	a.groups[g].doors = append(a.groups[g].doors, id)
	a.register(a.dcells, q.s.x0, q.s.x1, q.s.z0, q.s.z1, 2.2, id)
}

// rel is the position relative to the door: n along its outward normal, t along the wall.
func (q *door) rel(x, z float64) (n, t float64) {
	if q.nx != 0 {
		return (x - q.x) * q.nx, z - q.z
	}
	return (z - q.z) * q.nz, x - q.x
}

// pushDoors moves a circle out of closed doors, to the side it is already on.
func (a *arena) pushDoors(x, z, r float64) (float64, float64) {
	for _, i := range a.lookup(a.dcells, x, z) {
		q := &a.doors[i]
		if q.open != 0 {
			continue
		}
		n, t := q.rel(x, z)
		m := r + 0.05
		if math.Abs(t) >= q.wd/2 || math.Abs(n) >= m {
			continue
		}
		k := m - n
		if n < 0 {
			k = -m - n
		}
		x, z = x+q.nx*k, z+q.nz*k
	}
	return x, z
}

func (a *arena) setDoor(id, dir int) bool {
	q := &a.doors[id]
	if q.open == dir {
		return false
	}
	if q.open == 0 {
		a.openDoors = append(a.openDoors, id)
	} else if dir == 0 {
		a.openDoors = slices.DeleteFunc(a.openDoors, func(i int) bool { return i == id })
	}
	q.open, q.idle, q.at = dir, 0, a.clock
	return true
}

// doorPush tells what a body moving at (vx, vz) does to the doors around it.
func (a *arena) doorPush(x, z, vx, vz, y, r float64) (id, dir int, ok bool) {
	if y > 1.6 {
		return 0, 0, false
	}
	for _, i := range a.lookup(a.dcells, x, z) {
		q := &a.doors[i]
		if a.clock-q.at < doorWait {
			continue
		}
		n, t := q.rel(x, z)
		vn, vt := vx*q.nx+vz*q.nz, vx
		if q.nx != 0 {
			vt = vz
		}
		if q.open == 0 {
			if math.Abs(t) < q.wd/2 && math.Abs(n) < r+0.2 && n*vn < 0 && math.Abs(vn) > 0.4 {
				if n < 0 {
					return int(i), 1, true
				}
				return int(i), -1, true
			}
			continue
		}
		back, along := -q.wd/2-t, n*float64(q.open) // the hinge is at t = -wd/2
		if back > 0 && back < r+0.15 && along > 0.2 && along < q.wd && vt > 0.4 {
			return int(i), 0, true
		}
	}
	return 0, 0, false
}

// tickDoors closes doors whose doorway has been empty long enough. occupied reports whether
// somebody stands in the way of a door.
func (a *arena) tickDoors(dt float64, occupied func(*door) bool, closed func(id int)) {
	a.clock += dt
	for k := len(a.openDoors) - 1; k >= 0; k-- {
		id := a.openDoors[k]
		q := &a.doors[id]
		if occupied(q) {
			q.idle = 0
			continue
		}
		if q.idle += dt; q.idle >= doorIdle {
			a.setDoor(id, 0)
			closed(id)
		}
	}
}

func (q *door) inWay(x, z float64) bool {
	n, t := q.rel(x, z)
	return math.Abs(t) < q.wd/2+0.4 && math.Abs(n) < 1.5
}

// buildingAt is the index of the building around (x, z), -1 = outdoors.
func (a *arena) buildingAt(x, z float64) int {
	for _, i := range a.lookup(a.bcells, x, z) {
		if b := &a.buildings[i]; math.Abs(x-b.cx) < b.w/2 && math.Abs(z-b.cz) < b.d/2 {
			return int(i)
		}
	}
	return -1
}

// stairPath leads from storey k to k+1; reversed it leads down.
func (b *building) stairPath(k int, down bool) []point {
	sv, su := b.stair(k)
	e, v := nSteps*tread/2+0.5, sv*(b.iv-stairW/2)
	p := []point{b.at(-su*e, 0), b.at(-su*e, v), b.at(su*e, v), b.at(su*e, 0)}
	if down {
		slices.Reverse(p)
	}
	return p
}

func (b *building) lane(x, z float64) point {
	u, m := x-b.cx, b.iu-0.7
	if !b.alongX {
		u = z - b.cz
	}
	return b.at(min(max(u, -m), m), 0)
}

func (a *arena) nearDoor(b *building, x, z float64) *door {
	best := &a.doors[b.doors[0]]
	for _, i := range b.doors {
		if q := &a.doors[i]; dlen(q.ox-x, q.oz-z) < dlen(best.ox-x, best.oz-z) {
			best = q
		}
	}
	return best
}

func (b *building) stairs() int {
	if b.flat {
		return b.nf
	}
	return b.nf - 1
}

// onStairs is the flight of stairs somebody stands on, -1 = on a floor. The lip of the hole counts:
// the height is already that of the upper floor, but the rail blocks the way to the middle of the room.
func (a *arena) onStairs(i int, x, y, z float64) int {
	if i < 0 {
		return -1
	}
	b := &a.buildings[i]
	k := math.Floor(y / floorH)
	if o := y - k*floorH; o > 0.2 && o < floorH-0.1 {
		if int(k) < b.stairs() {
			return int(k)
		}
		return -1
	}
	f := int(math.Floor(y/floorH+0.5)) - 1
	if f < 0 || f >= b.stairs() {
		return -1
	}
	u, v := x-b.cx, z-b.cz
	if !b.alongX {
		u, v = v, u
	}
	if sv, _ := b.stair(f); math.Abs(u) < nSteps*tread/2+0.1 && sv*v > b.iv-stairW-0.1 {
		return f
	}
	return -1
}

func (a *arena) levelAt(i int, y float64) int {
	if i < 0 {
		return 0
	}
	return clampi(int(math.Floor(y/floorH+0.5)), 0, max(a.buildings[i].stairs(), 0))
}

// route leads from (x, z) at height y in building i0 to storey f1 of building i1 (-1 = outdoors).
func (a *arena) route(i0 int, y, x, z float64, i1, f1 int) []point {
	var out []point
	if i0 >= 0 {
		b, f, to := &a.buildings[i0], a.levelAt(i0, y), 0
		if i0 == i1 {
			to = f1
		}
		if s := a.onStairs(i0, x, y, z); s >= 0 { // finish the stairs first
			if p := b.stairPath(s, false); to > s {
				out, f = append(out, p[2], p[3]), s+1
			} else {
				out, f = append(out, p[1], p[0]), s
			}
		} else if f != to || i0 != i1 {
			out = append(out, b.lane(x, z))
		}
		for ; f > to; f-- {
			out = append(out, b.stairPath(f-1, true)...)
		}
		for ; f < to; f++ {
			out = append(out, b.stairPath(f, false)...)
		}
		if i0 == i1 {
			return out
		}
		q := a.nearDoor(b, x, z)
		out = append(out, b.lane(q.ix, q.iz), point{q.ix, q.iz}, point{q.x, q.z}, point{q.ox, q.oz})
	}
	if i1 >= 0 {
		b := &a.buildings[i1]
		q := a.nearDoor(b, x, z)
		out = append(out, point{q.ox, q.oz}, point{q.x, q.z}, point{q.ix, q.iz}, b.lane(q.ix, q.iz))
		for f := range f1 {
			out = append(out, b.stairPath(f, false)...)
		}
	}
	return out
}
