// Package mabar is the online server of the game add-on (addons/game): rooms that people enter
// by opening the page, filled up with bots. The server decides everything that matters: hits,
// damage, ammunition, loot and who wins. The browser sends where it stands and what it fires.
//
// The map and the bots are ports of addons/game/source/src/arena.js and ai.js. The map must come
// out identical in Go and in every browser, so it uses only operations IEEE 754 defines exactly;
// products are wrapped in float64() because Go may otherwise fuse a*b+c on arm64.
package mabar

import (
	"cmp"
	"math"
	"slices"
)

const (
	cellSize  = 8.0
	groupCell = 16.0
	floorH    = 3.2 // storey height
	slabH     = 0.2 // floor slab
	stairW    = 1.3 // stairs: width, tread, riser, number of steps
	tread     = 0.42
	riser     = 0.32
	nSteps    = 9
	railH     = 0.95
	doorH     = 2.45
	gableN    = 5 // a pitched roof is a stack of steps
	gableRise = 0.35
	eave      = 0.45
	nStyles   = 7
	nRoofs    = 5
	wallT     = 0.35
	halfPi    = 1.5707963267948966
	twoPi     = 6.283185307179586
)

// rng is mulberry32, the generator the browser uses for the map.
type rng struct{ a uint32 }

func (r *rng) next() float64 {
	r.a += 0x6d2b79f5
	t := (r.a ^ (r.a >> 15)) * (1 | r.a)
	t = (t + (t^(t>>7))*(61|t)) ^ t
	return float64(t^(t>>14)) / 4294967296
}

func dsin(x float64) float64 {
	x -= float64(math.Floor(float64(x/twoPi)+0.5) * twoPi)
	if x > halfPi {
		x = math.Pi - x
	} else if x < -halfPi {
		x = -math.Pi - x
	}
	q := float64(x * x)
	r := -1.0 / 39916800
	r = float64(r*q) + 1.0/362880
	r = float64(r*q) - 1.0/5040
	r = float64(r*q) + 1.0/120
	r = float64(r*q) - 1.0/6
	r = float64(r*q) + 1
	return float64(r * x)
}

func dcos(x float64) float64 { return dsin(x + halfPi) }

func dlen(x, z float64) float64 { return math.Sqrt(float64(x*x) + float64(z*z)) }

type solid struct {
	x0, x1, y0, y1, z0, z1 float64
	kind                   string
}

type group struct {
	x0, x1, z0, z1, y0, y1 float64
	idx, doors             []int
}

type point struct{ x, z float64 }

// building: u runs along the long side, v along the short side, both from the centre. The stairs
// hug a long wall and change side and direction on every storey; the middle lane (v = 0) is free.
type building struct {
	cx, cz, w, d float64
	iu, iv       float64 // inner half sizes
	alongX       bool    // the long side runs along x
	su0, sv0     float64 // side and direction of the first stairs
	nf           int     // storeys
	flat         bool    // a flat roof people can stand on
	doors        []int
	loot         []lootSpot
}

type lootSpot struct {
	x, y, z float64
	b       int // building, -1 = outdoors
	gun     bool
}

func (b *building) at(u, v float64) point {
	if b.alongX {
		return point{b.cx + u, b.cz + v}
	}
	return point{b.cx + v, b.cz + u}
}

// stair tells on which side (sv) the stairs from storey k start and which way (su) they climb.
func (b *building) stair(k int) (sv, su float64) {
	if k%2 == 1 {
		return -b.sv0, -b.su0
	}
	return b.sv0, b.su0
}

const lane = 1.0 // narrowest gap between furniture

// furniture: size along the wall, depth, height
var furniture = [...]struct {
	kind      string
	du, dv, h float64
}{{"crate", 1, 1, 1}, {"table", 1.5, 0.85, 0.78}, {"shelf", 1.3, 0.45, 1.9}, {"sofa", 1.9, 0.85, 0.75}, {"bed", 2, 1.2, 0.55}}

type rect struct{ x0, x1, z0, z1 float64 }

type arena struct {
	R, half   float64
	gn, ggn   int
	solids    []solid
	groups    []group
	buildings []building
	doors     []door
	openDoors []int
	clock     float64
	trees     []point
	loot      []lootSpot
	rects     []rect
	cells     [][]int32
	gcells    [][]int32
	bcells    [][]int32 // buildings per cell
	dcells    [][]int32 // doors per cell
	maxY      float64
	stamp     []uint32
	mark      uint32
	rnd       rng
}

func (a *arena) rand() float64             { return a.rnd.next() }
func (a *arena) rr(lo, hi float64) float64 { return lo + float64((hi-lo)*a.rand()) }

func clampi(v, lo, hi int) int { return min(max(v, lo), hi) }

func (a *arena) addSolid(x0, x1, y0, y1, z0, z1 float64, g int, kind string) {
	i := len(a.solids)
	a.solids = append(a.solids, solid{x0, x1, y0, y1, z0, z1, kind})
	gr := &a.groups[g]
	gr.idx = append(gr.idx, i)
	gr.x0, gr.x1 = min(gr.x0, x0), max(gr.x1, x1)
	gr.z0, gr.z1 = min(gr.z0, z0), max(gr.z1, z1)
	gr.y0, gr.y1 = min(gr.y0, y0), max(gr.y1, y1)
	a.register(a.cells, x0, x1, z0, z1, 0.7, i)
}

func (a *arena) register(grid [][]int32, x0, x1, z0, z1, m float64, i int) {
	gx0, gx1 := int(math.Floor((x0-m+a.half)/cellSize)), int(math.Floor((x1+m+a.half)/cellSize))
	gz0, gz1 := int(math.Floor((z0-m+a.half)/cellSize)), int(math.Floor((z1+m+a.half)/cellSize))
	for gz := max(0, gz0); gz <= min(a.gn-1, gz1); gz++ {
		for gx := max(0, gx0); gx <= min(a.gn-1, gx1); gx++ {
			grid[gz*a.gn+gx] = append(grid[gz*a.gn+gx], int32(i))
		}
	}
}

func (a *arena) newGroup() int {
	a.groups = append(a.groups, group{x0: 1e9, x1: -1e9, z0: 1e9, z1: -1e9, y0: 1e9})
	return len(a.groups) - 1
}

func (a *arena) box(g int, cx, cz, w, d, h, y0 float64, kind string) {
	a.addSolid(cx-w/2, cx+w/2, y0, y0+h, cz-d/2, cz+d/2, g, kind)
}

func (a *arena) free(cx, cz, w, d, margin float64) bool {
	for _, r := range a.rects {
		if cx+w/2+margin > r.x0 && cx-w/2-margin < r.x1 && cz+d/2+margin > r.z0 && cz-d/2-margin < r.z1 {
			return false
		}
	}
	return true
}

type opening struct {
	door  bool
	p, wd float64
}

func (a *arena) sign() float64 {
	if a.rand() < 0.5 {
		return -1
	}
	return 1
}

// uv adds a box given in building coordinates.
func (a *arena) uv(b *building, g int, u0, u1, v0, v1, y0, y1 float64, kind string) {
	p, q := b.at(min(u0, u1), min(v0, v1)), b.at(max(u0, u1), max(v0, v1))
	a.addSolid(p.x, q.x, y0, y1, p.z, q.z, g, kind)
}

// building draws its random numbers in exactly the order arena.js does, looks included.
func (a *arena) building(cx, cz, w, d float64, nf int, flat bool) {
	g := a.newGroup()
	long, short := max(w, d), min(w, d)
	b := building{cx: cx, cz: cz, w: w, d: d, alongX: w >= d, iu: long/2 - wallT/2, iv: short/2 - wallT/2, nf: nf, flat: flat}
	stairs := nf - 1
	if flat {
		stairs = nf
	}
	a.rand() // wall style
	if !flat {
		a.rand() // roof colour
	}
	a.rand() // trim colour
	var doorSide int
	if flat {
		if b.alongX {
			doorSide = 2
		}
		doorSide += int(a.rand() * 2)
	} else {
		doorSide = int(a.rand() * 4)
	}
	onLong := (doorSide < 2) == b.alongX
	dn := float64(doorSide%2*2 - 1)
	b.sv0 = a.sign()
	b.su0 = a.sign()
	if onLong {
		b.sv0 = -dn // never behind the door
	}
	top := float64(float64(nf) * floorH)
	wallTop := top
	if flat {
		wallTop += railH
	}
	doorP := 0.0
	for si, s := range [4]side{{true, cz - d/2, -1, w + wallT}, {true, cz + d/2, 1, w + wallT}, {false, cx - w/2, -1, d - wallT}, {false, cx + w/2, 1, d - wallT}} {
		isLong := (si < 2) == b.alongX
		ops := a.openings(&b, s, isLong, si == doorSide || flat && si^1 == doorSide)
		piece := func(a0, a1, y0, y1 float64) {
			if a1-a0 < 0.05 || y1-y0 < 0.05 {
				return
			}
			if s.alongX {
				a.addSolid(cx+a0, cx+a1, y0, y1, s.f-wallT/2, s.f+wallT/2, g, "wall")
			} else {
				a.addSolid(s.f-wallT/2, s.f+wallT/2, y0, y1, cz+a0, cz+a1, g, "wall")
			}
		}
		cur := -s.L / 2
		for _, o := range ops {
			a0, a1 := o.p-o.wd/2, o.p+o.wd/2
			piece(cur, a0, 0, wallTop)
			y := 0.0
			for f := range nf {
				base := float64(float64(f) * floorH)
				y0, y1 := base+1, base+2.1
				if o.door && f == 0 {
					y0, y1 = 0, doorH
				}
				piece(a0, a1, y, y0)
				y = y1
			}
			piece(a0, a1, y, wallTop)
			cur = a1
			if o.door {
				if len(b.doors) == 0 {
					doorP = o.p
				}
				a.addDoor(&b, g, s, o)
			}
		}
		piece(cur, s.L/2, 0, wallTop)
	}
	a.storeys(&b, stairs, top, long, short)
	a.furnish(&b, stairs, long, onLong, dn, doorP)
	spot := func(f int, gun bool) {
		u := float64((a.rand() - 0.5) * 2 * (b.iu - 1))
		v := float64((a.rand() - 0.5) * 0.8)
		p := b.at(u, v)
		b.loot = append(b.loot, lootSpot{p.x, float64(float64(f) * floorH), p.z, len(a.buildings), gun})
	}
	spot(int(a.rand()*float64(nf)), true)
	for f := range nf {
		spot(f, false)
	}
	if flat {
		spot(nf, false)
	}
	a.rects = append(a.rects, rect{cx - w/2 - 0.5, cx + w/2 + 0.5, cz - d/2 - 0.5, cz + d/2 + 0.5})
	for _, i := range b.doors {
		q := &a.doors[i]
		a.rects = append(a.rects, rect{q.ox - 1.8, q.ox + 1.8, q.oz - 1.8, q.oz + 1.8})
	}
	a.register(a.bcells, cx-w/2, cx+w/2, cz-d/2, cz+d/2, 0, len(a.buildings))
	a.buildings = append(a.buildings, b)
}

type side struct {
	alongX  bool
	f, n, L float64
}

// openings picks the doors and windows of one wall, from left to right.
func (a *arena) openings(b *building, s side, isLong, isDoor bool) []opening {
	if isDoor {
		o := opening{door: true, wd: 1.5}
		if b.flat {
			o.wd = 1.9
		}
		if isLong {
			o.p = float64((a.rand() - 0.5) * (s.L - 5.2))
		} else {
			o.p = float64(float64((a.rand()-0.5)*2) * max(0, b.iv-stairW-0.95))
		}
		return []opening{o}
	}
	if s.L < 6 {
		return nil
	}
	n := 1
	if s.L >= 11.5 {
		n = 3
	} else if s.L >= 8.5 && a.rand() < 0.75 {
		n = 2
	}
	ops := make([]opening, n)
	for k := range ops {
		var p float64
		switch n {
		case 1:
			p = float64((a.rand() - 0.5) * (s.L - 4.5))
		case 2:
			p = float64(float64(float64(k*2-1)*s.L)*0.24) + (a.rand() - 0.5)
		default:
			p = float64(float64(float64(k-1)*s.L)*0.3) + float64((a.rand()-0.5)*0.8)
		}
		ops[k] = opening{false, p, 1.5}
	}
	return ops
}

// storeys adds the stairs, the slabs with a hole above them, the rails and the roof.
func (a *arena) storeys(b *building, stairs int, top, long, short float64) {
	const h = nSteps * tread / 2
	iu, iv := b.iu, b.iv
	for k := range b.nf {
		g := a.newGroup()
		base, y := float64(float64(k)*floorH), float64(float64(k+1)*floorH)
		if k >= stairs {
			a.uv(b, g, -iu, iu, -iv, iv, y-slabH, y, "floor")
			continue
		}
		sv, su := b.stair(k)
		e := float64(sv * (iv - stairW))
		for i := range nSteps {
			a.uv(b, g, su*(float64(float64(i)*tread)-h), su*(float64(float64(i+1)*tread)-h), e, sv*iv, base, base+float64(float64(i+1)*riser), "stair")
		}
		a.uv(b, g, -iu, iu, e, -sv*iv, y-slabH, y, "floor")
		a.uv(b, g, -iu, -h, e, sv*iv, y-slabH, y, "floor")
		a.uv(b, g, h, iu, e, sv*iv, y-slabH, y, "floor")
		a.uv(b, g, -h, h, e-float64(sv*0.08), e, y, y+railH, "rail")
		a.uv(b, g, su*(-h-0.08), su*-h, e, sv*iv, y, y+railH, "rail")
	}
	g := a.newGroup()
	if b.flat {
		sv, su := b.stair(stairs - 1)
		a.uv(b, g, -su*(iu-0.35), -su*(iu-1.35), -sv*(iv-0.35), -sv*(iv-1.35), top, top+1.5, "toren")
		return
	}
	hv := short/2 + eave
	for i := range gableN {
		v := float64(hv * (1 - float64(i)/gableN))
		a.uv(b, g, -long/2-eave, long/2+eave, -v, v, top+float64(float64(i)*gableRise), top+float64(float64(i+1)*gableRise), "gable")
	}
}

// furnish puts furniture along the long walls, clear of the lane, the stairs, their holes and the door.
func (a *arena) furnish(b *building, stairs int, long float64, onLong bool, dn, doorP float64) {
	type placed struct{ sg, u, du float64 }
	const h = nSteps * tread / 2
	tries := 3
	if long > 9.5 {
		tries = 4
	}
	for f := range b.nf {
		g, y := a.newGroup(), float64(float64(f)*floorH)
		var put []placed
		for range tries {
			it := furniture[int(a.rand()*float64(len(furniture)))]
			sg := a.sign()
			// the gap to the side wall and to other furniture is nothing or wide enough for a body, so nobody gets wedged
			side := b.iu - it.du/2 - 0.05
			u := float64(float64((a.rand()-0.5)*2) * side)
			if side-math.Abs(u) < lane {
				u = math.Copysign(side, u)
			}
			if b.iv-it.dv-0.05 < 0.85 {
				continue
			}
			near := func(q, half, m float64) bool { return math.Abs(u-q) < half+it.du/2+m }
			onStair := func(k int) bool {
				sv, _ := b.stair(k)
				return sv == sg && near(0, h, 0.9)
			}
			if f == 0 && onLong && sg == dn && near(doorP, 0, 1.4) || f < stairs && onStair(f) || f > 0 && onStair(f-1) {
				continue
			}
			if slices.ContainsFunc(put, func(q placed) bool { return q.sg == sg && near(q.u, q.du/2, lane) }) {
				continue
			}
			put = append(put, placed{sg, u, it.du})
			a.uv(b, g, u-it.du/2, u+it.du/2, float64(sg*(b.iv-0.05)), float64(sg*(b.iv-0.05-it.dv)), y, y+it.h, it.kind)
		}
	}
}

// town scatters n buildings; tall is the chance of a block with a flat roof instead of a house.
func (a *arena) town(cx, cz float64, n int, spread, tall float64) {
	placed := 0
	for tries := 0; tries < 140 && placed < n; tries++ {
		flat, k := a.rand() < tall, a.rand()
		var nf int
		var w, d float64
		if flat {
			nf = 3 + int(k*3)
			w = a.rr(10.5, 14)
			d = a.rr(8.5, 11)
		} else {
			switch {
			case k < 0.36:
				nf = 1
			case k < 0.76:
				nf = 2
			default:
				nf = 3
			}
			w = a.rr(7, 11)
			d = a.rr(6.4, 9)
		}
		if a.rand() >= 0.5 {
			w, d = d, w
		}
		x := cx + a.rr(-spread, spread)
		z := cz + a.rr(-spread, spread)
		if dlen(x, z) > a.R-14 || !a.free(x, z, w, d, 5.5) {
			continue
		}
		a.building(x, z, w, d, nf, flat)
		placed++
	}
}

func (a *arena) ring(n int, r0, r1 float64, size int, spread, tall float64) {
	a0 := float64(a.rand() * 6.28)
	for i := range n {
		ang := a0 + float64(float64(float64(i)/float64(n))*math.Pi*2) + a.rr(-0.25, 0.25)
		rad := float64(a.rr(r0, r1) * a.R)
		a.town(float64(dcos(ang)*rad), float64(dsin(ang)*rad), size+int(a.rand()*3), spread, tall)
	}
}

// newArena builds the map of mode "br" (R 420) or "dm" (R 82) for a seed.
func newArena(seed uint32, kind string) *arena {
	R := 420.0
	dm := kind == "dm"
	if dm {
		R = 82
	}
	a := &arena{R: R, half: R + 18, rnd: rng{seed}}
	a.gn = int(math.Ceil(a.half * 2 / cellSize))
	a.ggn = int(math.Ceil(a.half * 2 / groupCell))
	a.cells = make([][]int32, a.gn*a.gn)
	a.gcells = make([][]int32, a.ggn*a.ggn)
	a.bcells = make([][]int32, a.gn*a.gn)
	a.dcells = make([][]int32, a.gn*a.gn)
	area := 1.0
	if !dm {
		area = (R / 150) * (R / 150) * 0.6
	}
	count := func(dmN int, base float64) int {
		if dm {
			return dmN
		}
		return int(math.Floor(base*area + 0.5))
	}
	if dm {
		a.town(0, 0, 17, float64(R*0.46), 0.25)
		a.ring(4, 0.62, 0.74, 4, 15, 0.1)
	} else {
		a.town(0, 0, 22, 56, 0.4)
		a.ring(6, 0.3, 0.42, 9, 34, 0.16)
		a.ring(9, 0.58, 0.78, 7, 30, 0.08)
	}
	for range count(4, 9) {
		for range 30 {
			ang := float64(a.rand() * 6.28)
			rad := float64(a.rr(0.23, 0.87) * R)
			x, z := float64(dcos(ang)*rad), float64(dsin(ang)*rad)
			if a.free(x, z, 6, 6, 12) {
				w := a.rr(5, 6.5)
				a.building(x, z, w, a.rr(5, 6.5), 1, false)
				break
			}
		}
	}
	gap := 12.0
	if kind == "dm" {
		gap = 10
	}
	onRoad := a.roads(gap)
	for range count(60, 70) {
		ang := float64(a.rand() * 6.28)
		rad := float64(math.Sqrt(a.rand()) * (R - 10))
		x, z := float64(dcos(ang)*rad), float64(dsin(ang)*rad)
		if !a.free(x, z, 2, 2, 1.5) {
			continue
		}
		k := a.rand()
		if onRoad(x, z) && (k >= 0.3 && k < 0.55 || k >= 0.8) {
			k = 0.6 // a barrier instead of a rock or a tank
		}
		g := a.newGroup()
		switch {
		case k < 0.3:
			a.box(g, x, z, 1.3, 1.3, 1.3, 0, "crate")
			if a.rand() < 0.5 {
				a.box(g, x+0.1, z, 1, 1, 1, 1.3, "crate")
			}
		case k < 0.55:
			w, d := a.rr(1.6, 2.6), a.rr(1.2, 2.2)
			a.box(g, x, z, w, d, a.rr(1.0, 1.7), 0, "rock")
		case k < 0.8:
			if a.rand() < 0.5 {
				a.box(g, x, z, 3.4, 0.5, 1.1, 0, "barrier")
			} else {
				a.box(g, x, z, 0.5, 3.4, 1.1, 0, "barrier")
			}
		default:
			a.box(g, x, z, 1.8, 1.8, 2.6, 0, "tank")
		}
		a.rects = append(a.rects, rect{x - 1.5, x + 1.5, z - 1.5, z + 1.5})
	}
	var centers []point
	for range count(5, 10) {
		ang := float64(a.rand() * 6.28)
		rad := float64(a.rr(0.1, 0.9) * R)
		centers = append(centers, point{float64(dcos(ang) * rad), float64(dsin(ang) * rad)})
	}
	for range count(120, 200) {
		c := centers[int(a.rand()*float64(len(centers)))]
		x := c.x + float64((a.rand()+a.rand()+a.rand()-1.5)*26)
		z := c.z + float64((a.rand()+a.rand()+a.rand()-1.5)*26)
		if dlen(x, z) > R-4 || !a.free(x, z, 1, 1, 3.2) || onRoad(x, z) {
			continue
		}
		if slices.ContainsFunc(a.trees, func(t point) bool { return dlen(t.x-x, t.z-z) < 3.4 }) {
			continue
		}
		h := a.rr(3.4, 6.2)
		a.box(a.newGroup(), x, z, 0.5, 0.5, float64(h*0.4), 0, "trunk")
		a.trees = append(a.trees, point{x, z})
		a.rand() // crown colour
	}
	a.indexGroups()
	for _, b := range a.buildings {
		a.loot = append(a.loot, b.loot...)
	}
	for range count(16, 16) {
		p := a.openPoint(float64(R*0.92), 1)
		a.loot = append(a.loot, lootSpot{p.x, 0, p.z, -1, false})
	}
	return a
}

func (a *arena) indexGroups() {
	for gi := range a.groups {
		g := &a.groups[gi]
		a.maxY = max(a.maxY, g.y1)
		x0, x1 := max(0, int(math.Floor((g.x0+a.half)/groupCell))), min(a.ggn-1, int(math.Floor((g.x1+a.half)/groupCell)))
		z0, z1 := max(0, int(math.Floor((g.z0+a.half)/groupCell))), min(a.ggn-1, int(math.Floor((g.z1+a.half)/groupCell)))
		for z := z0; z <= z1; z++ {
			for x := x0; x <= x1; x++ {
				a.gcells[z*a.ggn+x] = append(a.gcells[z*a.ggn+x], int32(gi))
			}
		}
	}
	a.stamp = make([]uint32, len(a.groups))
}

// checksum is FNV-1a over every solid in centimetres; net.js computes the same from its own map.
func (a *arena) checksum() uint32 {
	h := uint32(2166136261)
	for _, s := range a.solids {
		for _, v := range [6]float64{s.x0, s.x1, s.y0, s.y1, s.z0, s.z1} {
			n := uint32(int32(math.Floor(float64(v*100) + 0.5)))
			for k := range 4 {
				h = (h ^ (n >> (8 * k) & 255)) * 16777619
			}
		}
	}
	return h
}

func (a *arena) cellAt(x, z float64) []int32 { return a.lookup(a.cells, x, z) }

func (a *arena) lookup(grid [][]int32, x, z float64) []int32 {
	gx, gz := int(math.Floor((x+a.half)/cellSize)), int(math.Floor((z+a.half)/cellSize))
	if gx < 0 || gz < 0 || gx >= a.gn || gz >= a.gn {
		return nil
	}
	return grid[gz*a.gn+gx]
}

func (a *arena) inGrid(x, z float64) bool { return math.Abs(x) < a.half && math.Abs(z) < a.half }

// push moves a circle out of everything between heights y0 and y1, closed doors included.
func (a *arena) push(x, z, r, y0, y1 float64) (float64, float64) {
	x, z = a.pushOut(x, z, r, y0, y1)
	if y0 > doorH {
		return x, z
	}
	return a.pushDoors(x, z, r)
}

func (a *arena) pushOut(x, z, r, y0, y1 float64) (float64, float64) {
	for range 2 {
		for _, i := range a.cellAt(x, z) {
			s := &a.solids[i]
			if s.y0 > y1 || s.y1 < y0 {
				continue
			}
			nx, nz := min(max(x, s.x0), s.x1), min(max(z, s.z0), s.z1)
			dx, dz := x-nx, z-nz
			d2 := dx*dx + dz*dz
			if d2 >= r*r {
				continue
			}
			if d2 > 1e-8 {
				d := math.Sqrt(d2)
				x, z = nx+dx/d*r, nz+dz/d*r
				continue
			}
			l, rg, t, b := x-s.x0, s.x1-x, z-s.z0, s.z1-z
			switch min(l, rg, t, b) {
			case l:
				x = s.x0 - r
			case rg:
				x = s.x1 + r
			case t:
				z = s.z0 - r
			default:
				z = s.z1 + r
			}
		}
	}
	return x, z
}

func (a *arena) blockedAt(x, z, r, y0, y1 float64) bool {
	if !a.inGrid(x, z) {
		return true
	}
	for _, i := range a.cellAt(x, z) {
		s := &a.solids[i]
		if s.y0 > y1 || s.y1 < y0 {
			continue
		}
		dx, dz := x-min(max(x, s.x0), s.x1), z-min(max(z, s.z0), s.z1)
		if float64(dx*dx)+float64(dz*dz) < float64(r*r) {
			return true
		}
	}
	return false
}

// floorAt is the highest top under the circle that is not above y.
func (a *arena) floorAt(x, z, r, y float64) float64 {
	f := 0.0
	for _, i := range a.cellAt(x, z) {
		s := &a.solids[i]
		if s.y1 <= y && s.y1 > f && s.kind != "trunk" && x > s.x0-r && x < s.x1+r && z > s.z0-r && z < s.z1+r {
			f = s.y1
		}
	}
	return f
}

func inv(d float64) float64 {
	if d == 0 {
		return 1e30
	}
	return 1 / d
}

func slab(lo, hi, o, i, t0, t1 float64) (float64, float64) {
	a, b := (lo-o)*i, (hi-o)*i
	return max(t0, min(a, b)), min(t1, max(a, b))
}

// ray is the distance to the nearest solid or closed door, or +Inf.
func (a *arena) ray(ox, oy, oz, dx, dy, dz, maxT float64) float64 {
	return a.cast(ox, oy, oz, dx, dy, dz, maxT, true)
}

// cast walks the coarse grid (DDA). Without doors it answers as if every door stood open.
func (a *arena) cast(ox, oy, oz, dx, dy, dz, maxT float64, doors bool) float64 {
	miss := math.Inf(1)
	ix, iy, iz := inv(dx), inv(dy), inv(dz)
	if (dx == 0 && math.Abs(ox) > a.half) || (dz == 0 && math.Abs(oz) > a.half) || (dy == 0 && (oy < 0 || oy > a.maxY)) {
		return miss
	}
	t0, t1 := 0.0, maxT
	if dx != 0 {
		t0, t1 = slab(-a.half, a.half, ox, ix, t0, t1)
	}
	if dz != 0 {
		t0, t1 = slab(-a.half, a.half, oz, iz, t0, t1)
	}
	if dy != 0 {
		t0, t1 = slab(0, a.maxY, oy, iy, t0, t1)
	}
	if t0 > t1 {
		return miss
	}
	a.mark++
	cx := clampi(int(math.Floor((ox+dx*t0+a.half)/groupCell)), 0, a.ggn-1)
	cz := clampi(int(math.Floor((oz+dz*t0+a.half)/groupCell)), 0, a.ggn-1)
	axis := func(o, d, i float64, c int) (step int, next, delta float64) {
		if d == 0 {
			return 0, miss, miss
		}
		step = -1
		edge := float64(c)
		if d > 0 {
			step, edge = 1, edge+1
		}
		return step, (edge*groupCell - a.half - o) * i, groupCell * math.Abs(i)
	}
	sx, tmx, tdx := axis(ox, dx, ix, cx)
	sz, tmz, tdz := axis(oz, dz, iz, cz)
	best := miss
	for {
		for _, gi := range a.gcells[cz*a.ggn+cx] {
			if a.stamp[gi] == a.mark {
				continue
			}
			a.stamp[gi] = a.mark
			g := &a.groups[gi]
			lo, hi := slab(g.x0, g.x1, ox, ix, math.Inf(-1), miss)
			lo, hi = slab(g.y0, g.y1, oy, iy, lo, hi)
			lo, hi = slab(g.z0, g.z1, oz, iz, lo, hi)
			if hi < max(lo, 0) || lo > best || lo > maxT {
				continue
			}
			test := func(s *solid) {
				lo, hi := slab(s.x0, s.x1, ox, ix, math.Inf(-1), miss)
				lo, hi = slab(s.y0, s.y1, oy, iy, lo, hi)
				lo, hi = slab(s.z0, s.z1, oz, iz, lo, hi)
				if hi >= max(lo, 0) && lo < best && lo <= maxT {
					best = max(lo, 0)
				}
			}
			for _, k := range g.idx {
				test(&a.solids[k])
			}
			if doors {
				for _, k := range g.doors {
					if a.doors[k].open == 0 {
						test(&a.doors[k].s)
					}
				}
			}
		}
		next := min(tmx, tmz)
		if best <= next || next > t1 {
			return best
		}
		if tmx < tmz {
			cx += sx
			tmx += tdx
		} else {
			cz += sz
			tmz += tdz
		}
		if cx < 0 || cz < 0 || cx >= a.ggn || cz >= a.ggn {
			return best
		}
	}
}

func (a *arena) los(ax, ay, az, bx, by, bz float64) bool {
	return a.clear(ax, ay, az, bx, by, bz, true)
}

// clear tells whether nothing stands between two points. Without doors it answers whether a person
// could have walked there: a door the server still has shut must never pull anybody back.
func (a *arena) clear(ax, ay, az, bx, by, bz float64, doors bool) bool {
	dx, dy, dz := bx-ax, by-ay, bz-az
	l := math.Sqrt(dx*dx + dy*dy + dz*dz)
	return l < 0.01 || a.cast(ax, ay, az, dx/l, dy/l, dz/l, l, doors) >= l-0.08
}

func (a *arena) openPoint(rad, margin float64) point {
	for range 60 {
		ang := float64(a.rand() * 6.28)
		r := float64(math.Sqrt(a.rand()) * rad)
		x, z := float64(dcos(ang)*r), float64(dsin(ang)*r)
		if !a.blockedAt(x, z, margin, 0, 3.4) {
			return point{x, z}
		}
	}
	return point{}
}

// groupsNear lists the groups whose grid cells lie within r of (x, z).
func (a *arena) groupsNear(x, z, r float64, out []*group) []*group {
	out = out[:0]
	a.mark++
	x0, x1 := max(0, int(math.Floor((x-r+a.half)/groupCell))), min(a.ggn-1, int(math.Floor((x+r+a.half)/groupCell)))
	z0, z1 := max(0, int(math.Floor((z-r+a.half)/groupCell))), min(a.ggn-1, int(math.Floor((z+r+a.half)/groupCell)))
	for gz := z0; gz <= z1; gz++ {
		for gx := x0; gx <= x1; gx++ {
			for _, gi := range a.gcells[gz*a.ggn+gx] {
				if a.stamp[gi] != a.mark {
					a.stamp[gi] = a.mark
					out = append(out, &a.groups[gi])
				}
			}
		}
	}
	return out
}

// roads joins the points in front of the doors into a network: each point to the nearest one whose line passes no building.
// arena.js draws them; both keep trees, rocks and tanks off them.
func (a *arena) roads(gap float64) (onRoad func(x, z float64) bool) {
	clear := func(p, q point) bool {
		ex, ez := (q.x-p.x)/2, (q.z-p.z)/2
		mx, mz, ax, az := p.x+ex, p.z+ez, math.Abs(ex), math.Abs(ez)
		return !slices.ContainsFunc(a.buildings, func(b building) bool {
			hx, hz, dx, dz := b.w/2+2.7, b.d/2+2.7, mx-b.cx, mz-b.cz
			return math.Abs(dx) < hx+ax && math.Abs(dz) < hz+az && math.Abs(float64(ex*dz)-float64(ez*dx)) < float64(hx*az)+float64(hz*ax)
		})
	}
	var nodes []point
	for _, b := range a.buildings {
		d := &a.doors[b.doors[0]]
		n := point{d.x + float64(d.nx*4.6), d.z + float64(d.nz*4.6)}
		if dlen(n.x, n.z) < a.R-6 && clear(n, n) && !slices.ContainsFunc(nodes, func(o point) bool { return dlen(o.x-n.x, o.z-n.z) < gap }) {
			nodes = append(nodes, n)
		}
	}
	type link struct {
		a, c int
		l    float64
	}
	var links []link
	for i, p := range nodes {
		for j, q := range nodes[:i] {
			if l := dlen(p.x-q.x, p.z-q.z); l < 140 && clear(p, q) {
				links = append(links, link{i, j, l})
			}
		}
	}
	slices.SortStableFunc(links, func(p, q link) int { return cmp.Compare(p.l, q.l) })
	part := make([]int, len(nodes))
	for i := range part {
		part[i] = i
	}
	var roads [][2]point
	for _, k := range links {
		from, to := part[k.a], part[k.c]
		if from == to {
			continue
		}
		for i, p := range part {
			if p == from {
				part[i] = to
			}
		}
		roads = append(roads, [2]point{nodes[k.a], nodes[k.c]})
	}
	return func(x, z float64) bool {
		return slices.ContainsFunc(roads, func(r [2]point) bool {
			dx, dz, px, pz := r[1].x-r[0].x, r[1].z-r[0].z, x-r[0].x, z-r[0].z
			l2, t, c := float64(dx*dx)+float64(dz*dz), float64(px*dx)+float64(pz*dz), float64(px*dz)-float64(pz*dx)
			if t > 0 && t < l2 {
				return float64(c*c) < float64(10.5*l2)
			}
			return dlen(px, pz) < 3.2 || dlen(x-r[1].x, z-r[1].z) < 3.2
		})
	}
}
