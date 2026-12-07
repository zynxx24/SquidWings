// Package mabar is the online server of the game add-on (addons/game): rooms that people enter
// by opening the page, filled up with bots. The server decides everything that matters: hits,
// damage, ammunition, loot and who wins. The browser sends where it stands and what it fires.
//
// The map and the bots are ports of addons/game/source/src/arena.js and ai.js. The map must come
// out identical in Go and in every browser, so it uses only operations IEEE 754 defines exactly;
// products are wrapped in float64() because Go may otherwise fuse a*b+c on arm64.
package mabar

import (
	"math"
	"slices"
)

const (
	cellSize  = 8.0
	groupCell = 16.0
	wallH     = 3.2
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
	x0, x1, z0, z1, y1 float64
	idx                []int
}

type door struct{ x, z, ox, oz, ix, iz, nx, nz float64 }

type point struct{ x, z float64 }

type building struct {
	cx, cz, w, d float64
	door         door
	loot         [2]point
}

type lootSpot struct {
	point
	indoor bool
}

type rect struct{ x0, x1, z0, z1 float64 }

type arena struct {
	R, half   float64
	gn, ggn   int
	solids    []solid
	groups    []group
	buildings []building
	trees     []point
	loot      []lootSpot
	rects     []rect
	cells     [][]int32
	gcells    [][]int32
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
	gr.y1 = max(gr.y1, y1)
	const m = 0.7
	gx0, gx1 := int(math.Floor((x0-m+a.half)/cellSize)), int(math.Floor((x1+m+a.half)/cellSize))
	gz0, gz1 := int(math.Floor((z0-m+a.half)/cellSize)), int(math.Floor((z1+m+a.half)/cellSize))
	for gz := max(0, gz0); gz <= min(a.gn-1, gz1); gz++ {
		for gx := max(0, gx0); gx <= min(a.gn-1, gx1); gx++ {
			a.cells[gz*a.gn+gx] = append(a.cells[gz*a.gn+gx], int32(i))
		}
	}
}

func (a *arena) newGroup() int {
	a.groups = append(a.groups, group{x0: 1e9, x1: -1e9, z0: 1e9, z1: -1e9})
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
	door          bool
	p, wd, y0, y1 float64
}

// building draws its random numbers in exactly the order arena.js does, colours included.
func (a *arena) building(cx, cz, w, d float64) {
	g := a.newGroup()
	a.rand() // wall colour
	a.rand() // roof colour
	a.rand() // trim colour
	doorSide := int(a.rand() * 4)
	b := building{cx: cx, cz: cz, w: w, d: d}
	sides := [4]struct {
		alongX  bool
		f, n, L float64
	}{{true, cz - d/2, -1, w + wallT}, {true, cz + d/2, 1, w + wallT}, {false, cx - w/2, -1, d - wallT}, {false, cx + w/2, 1, d - wallT}}
	for si, s := range sides {
		var ops []opening
		if si == doorSide {
			ops = append(ops, opening{true, float64((a.rand() - 0.5) * (s.L - 5.2)), 1.9, 0, 2.45})
		} else if s.L >= 6 {
			n := 1
			if s.L >= 8.5 && a.rand() < 0.75 {
				n = 2
			}
			for k := range n {
				var p float64
				if n == 1 {
					p = float64((a.rand() - 0.5) * (s.L - 4.5))
				} else {
					sign := -1.0
					if k == 1 {
						sign = 1
					}
					p = float64(float64(sign*s.L)*0.24) + (a.rand() - 0.5)
				}
				ops = append(ops, opening{false, p, 1.5, 1.0, 2.1})
			}
		}
		slices.SortStableFunc(ops, func(x, y opening) int {
			switch {
			case x.p < y.p:
				return -1
			case x.p > y.p:
				return 1
			}
			return 0
		})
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
			piece(cur, o.p-o.wd/2, 0, wallH)
			if o.y0 > 0 {
				piece(o.p-o.wd/2, o.p+o.wd/2, 0, o.y0)
			}
			piece(o.p-o.wd/2, o.p+o.wd/2, o.y1, wallH)
			cur = o.p + o.wd/2
			if o.door {
				x, z, nx, nz := cx+o.p, s.f, 0.0, s.n
				if !s.alongX {
					x, z, nx, nz = s.f, cz+o.p, s.n, 0
				}
				b.door = door{x: x, z: z, nx: nx, nz: nz, ox: x + float64(nx*3.2), oz: z + float64(nz*3.2), ix: x - float64(nx*2.2), iz: z - float64(nz*2.2)}
			}
		}
		piece(cur, s.L/2, 0, wallH)
	}
	a.box(g, cx, cz, w+0.7, d+0.7, 0.3, wallH, "roof")
	if a.rand() < 0.6 { // chimney, only drawn
		a.rand()
		a.rand()
	}
	nx, nz := b.door.nx, b.door.nz
	sign := func() float64 {
		if a.rand() < 0.5 {
			return -1
		}
		return 1
	}
	fx, fz := cx-float64(nx*(w/2-1.2)), cz-float64(nz*(d/2-1.2))
	if nz != 0 {
		fx += float64(sign() * (w/2 - 1.3))
	}
	if nx != 0 {
		fz += float64(sign() * (d/2 - 1.3))
	}
	a.box(g, fx, fz, 1, 1, 1, 0, "crate")
	if a.rand() < 0.5 {
		x := cx + float64(sign()*(w/2-1.2))
		a.box(g, x, cz+float64(sign()*(d/2-1.2)), 1, 1, 1, 0, "crate")
	}
	lx := cx - float64(float64(nx*(w/2-2.0))*0.55)
	if nz != 0 {
		lx += a.rr(-1.5, 1.5)
	}
	lz := cz - float64(float64(nz*(d/2-2.0))*0.55)
	if nx != 0 {
		lz += a.rr(-1.5, 1.5)
	}
	b.loot[0] = point{lx, lz}
	b.loot[1].x = cx + a.rr(-w/3, w/3)
	b.loot[1].z = cz + a.rr(-d/3, d/3)
	a.rects = append(a.rects,
		rect{cx - w/2 - 0.5, cx + w/2 + 0.5, cz - d/2 - 0.5, cz + d/2 + 0.5},
		rect{b.door.ox - 1.8, b.door.ox + 1.8, b.door.oz - 1.8, b.door.oz + 1.8})
	a.buildings = append(a.buildings, b)
}

func (a *arena) town(cx, cz float64, n int, spread float64) {
	placed := 0
	for tries := 0; tries < 80 && placed < n; tries++ {
		w, d := a.rr(6.5, 11), a.rr(6, 9)
		if a.rand() >= 0.5 {
			w, d = d, w
		}
		x := cx + a.rr(-spread, spread)
		z := cz + a.rr(-spread, spread)
		if dlen(x, z) > a.R-14 || !a.free(x, z, w, d, 6.5) {
			continue
		}
		a.building(x, z, w, d)
		placed++
	}
}

func (a *arena) ring(n int, r0, r1 float64, size int, spread float64) {
	a0 := float64(a.rand() * 6.28)
	for i := range n {
		ang := a0 + float64(float64(float64(i)/float64(n))*math.Pi*2) + a.rr(-0.25, 0.25)
		rad := float64(a.rr(r0, r1) * a.R)
		a.town(float64(dcos(ang)*rad), float64(dsin(ang)*rad), size+int(a.rand()*3), spread)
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
		a.town(0, 0, 14, float64(R*0.42))
		a.ring(4, 0.62, 0.74, 3, 12)
	} else {
		a.town(0, 0, 12, 36)
		a.ring(6, 0.3, 0.42, 6, 26)
		a.ring(9, 0.58, 0.78, 5, 24)
	}
	for range count(4, 9) {
		for range 30 {
			ang := float64(a.rand() * 6.28)
			rad := float64(a.rr(0.23, 0.87) * R)
			x, z := float64(dcos(ang)*rad), float64(dsin(ang)*rad)
			if a.free(x, z, 6, 6, 12) {
				w := a.rr(5, 6.5)
				a.building(x, z, w, a.rr(5, 6.5))
				break
			}
		}
	}
	// roads run from the centre to each town; arena.js draws them and keeps the same things off them
	var roads []point
	for _, b := range a.buildings {
		if dlen(b.cx, b.cz) > 60 && !slices.ContainsFunc(roads, func(r point) bool { return dlen(r.x-b.cx, r.z-b.cz) < 40 }) {
			roads = append(roads, point{b.cx, b.cz})
		}
	}
	onRoad := func(x, z float64) bool {
		return slices.ContainsFunc(roads, func(r point) bool {
			l2 := float64(r.x*r.x) + float64(r.z*r.z)
			t := float64(x*r.x) + float64(z*r.z)
			c := float64(x*r.z) - float64(z*r.x)
			return t > 0 && t < l2 && float64(c*c) < float64(10.5*l2)
		})
	}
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
		for _, p := range b.loot {
			a.loot = append(a.loot, lootSpot{p, true})
		}
	}
	for range count(30, 40) {
		a.loot = append(a.loot, lootSpot{a.openPoint(float64(R*0.92), 1), false})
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

func (a *arena) cellAt(x, z float64) []int32 {
	gx, gz := int(math.Floor((x+a.half)/cellSize)), int(math.Floor((z+a.half)/cellSize))
	if gx < 0 || gz < 0 || gx >= a.gn || gz >= a.gn {
		return nil
	}
	return a.cells[gz*a.gn+gx]
}

func (a *arena) inGrid(x, z float64) bool { return math.Abs(x) < a.half && math.Abs(z) < a.half }

// push moves a circle out of everything between heights y0 and y1.
func (a *arena) push(x, z, r, y0, y1 float64) (float64, float64) {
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

// ray is the distance to the nearest solid, or +Inf. It walks the coarse grid (DDA).
func (a *arena) ray(ox, oy, oz, dx, dy, dz, maxT float64) float64 {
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
			lo, hi = slab(0, g.y1, oy, iy, lo, hi)
			lo, hi = slab(g.z0, g.z1, oz, iz, lo, hi)
			if hi < max(lo, 0) || lo > best || lo > maxT {
				continue
			}
			for _, k := range g.idx {
				s := &a.solids[k]
				lo, hi := slab(s.x0, s.x1, ox, ix, math.Inf(-1), miss)
				lo, hi = slab(s.y0, s.y1, oy, iy, lo, hi)
				lo, hi = slab(s.z0, s.z1, oz, iz, lo, hi)
				if hi >= max(lo, 0) && lo < best && lo <= maxT {
					best = max(lo, 0)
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
	dx, dy, dz := bx-ax, by-ay, bz-az
	l := math.Sqrt(dx*dx + dy*dy + dz*dz)
	return l < 0.01 || a.ray(ax, ay, az, dx/l, dy/l, dz/l, l) >= l-0.08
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
