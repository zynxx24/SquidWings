package mabar

import (
	"math"
	"slices"
)

// Item kinds, in the order net.js knows them.
const (
	itAmmo = iota
	itMed
	itPistol // itPistol+w is weapon w
	itAr
	itShotgun
	itAmr
	itSmg
	itRevolver
	itDmr
	itVest1 // itVest1+lv-1
	itVest2
	itVest3
	itHelm1 // itHelm1+lv-1
	itHelm2
	itHelm3
)

const maxItems = 1100

type item struct {
	id, kind int
	x, y, z  float64 // y is the floor it lies on
	ttl      float64 // 0: stays
}

type weight struct{ kind, n int }

// Every building has one spot for a gun; the other spots hold supplies. In the battle royale the AMR
// only comes in supply drops.
var (
	gunTable = map[string][]weight{
		"br": {{itPistol, 22}, {itSmg, 24}, {itShotgun, 16}, {itRevolver, 14}, {itAr, 15}, {itDmr, 9}},
		"dm": {{itSmg, 24}, {itShotgun, 24}, {itRevolver, 20}, {itDmr, 24}, {itAmr, 3}},
	}
	supplyTable = []weight{{itAmmo, 40}, {itMed, 20}, {itVest1, 11}, {itVest2, 4}, {itVest3, 1}, {itHelm1, 11}, {itHelm2, 4}, {itHelm3, 1}}
)

const (
	gunChance, indoorChance, outdoorChance = 0.62, 0.26, 0.35
)

func (r *room) pick(table []weight) int {
	total := 0
	for _, w := range table {
		total += w.n
	}
	n := r.rnd.IntN(total)
	for _, w := range table {
		if n -= w.n; n < 0 {
			return w.kind
		}
	}
	return table[0].kind
}

func (r *room) addItem(kind int, x, y, z, ttl float64) *item {
	if len(r.items) >= maxItems {
		return nil
	}
	r.itemID++
	it := &item{r.itemID, kind, x, y, z, ttl}
	r.items = append(r.items, it)
	return it
}

// scatter puts loot on a share of the map's loot spots. A gun comes with ammunition beside it half the time.
func (r *room) scatter(share float64) []*item {
	var added []*item
	put := func(kind int, x, y, z float64) {
		if it := r.addItem(kind, x, y, z, 0); it != nil {
			added = append(added, it)
		}
	}
	for _, s := range r.arena.loot {
		table, chance := supplyTable, outdoorChance
		if s.gun {
			table, chance = gunTable[r.mode], gunChance
		} else if s.b >= 0 {
			chance = indoorChance
		}
		if r.rnd.Float64() > chance*share {
			continue
		}
		put(r.pick(table), s.x, s.y, s.z)
		if s.gun && r.rnd.Float64() < 0.5 {
			b := &r.arena.buildings[s.b]
			p := point{s.x + 0.7, s.z}
			if math.Hypot(b.cx-p.x, b.cz-p.z) > math.Hypot(b.cx-s.x, b.cz-s.z) { // towards the middle of the room
				p.x = s.x - 0.7
			}
			if !r.arena.blockedAt(p.x, p.z, 0.2, s.y+0.3, s.y+1) {
				put(itAmmo, p.x, s.y, p.z)
			}
		}
	}
	return added
}

func (r *room) dropLoot(v *ent) {
	ttl := 0.0
	if r.mode == "dm" {
		ttl = 60
	}
	y := r.arena.floorAt(v.x, v.z, 0.3, v.y+0.3)
	put := func(kind int, dx, dz float64) {
		x, z := r.arena.push(v.x+dx, v.z+dz, 0.3, y+0.4, y+1)
		if it := r.addItem(kind, x, y, z, ttl); it != nil {
			r.sayItems(it)
		}
	}
	R := r.rnd.Float64
	if v.human() && r.mode == "br" {
		for w := range fist {
			if v.p.own[w] {
				put(itPistol+w, 0.5+float64(w)*0.15, 0.3)
			}
		}
	} else if v.wid != fist {
		put(itPistol+v.wid, 0.5, 0.3)
	}
	if v.wid != fist && (v.human() || R() < 0.6) {
		put(itAmmo, -0.4, -0.3)
	}
	if v.human() && v.p.meds > 0 || !v.human() && v.brain.meds > 0 && R() < 0.35 {
		put(itMed, 0, 0.7)
	}
	if v.vest.lv > 0 && (v.human() || R() < 0.5) {
		put(itVest1+v.vest.lv-1, -0.6, 0.5)
	}
	if v.helm.lv > 0 && (v.human() || R() < 0.5) {
		put(itHelm1+v.helm.lv-1, 0.6, -0.6)
	}
}

// lootGun takes the best gun lying in building bi that is worth more to the bot than its own, -1 = none.
func (r *room) lootGun(b *ent, bi int) int {
	bd, best := &r.arena.buildings[bi], -1
	for i, it := range r.items {
		w := it.kind - itPistol
		if w < 0 || w >= fist || w == amr || worth[w] <= worth[b.wid] || best >= 0 && worth[w] <= worth[r.items[best].kind-itPistol] {
			continue
		}
		if math.Abs(it.x-bd.cx) < bd.w/2 && math.Abs(it.z-bd.cz) < bd.d/2 {
			best = i
		}
	}
	if best < 0 {
		return -1
	}
	it := r.items[best]
	r.items = slices.Delete(r.items, best, best+1)
	r.everyone(func(e *ent) { e.p.event("i-", []int{it.id}) })
	return it.kind - itPistol
}

func (r *room) itemTick(dt float64) {
	kept := r.items[:0]
	var gone []int
	for _, it := range r.items {
		if it.ttl > 0 {
			if it.ttl -= dt; it.ttl <= 0 {
				gone = append(gone, it.id)
				continue
			}
		}
		if r.takenBy(it) {
			gone = append(gone, it.id)
			continue
		}
		kept = append(kept, it)
	}
	clear(r.items[len(kept):])
	r.items = kept
	if len(gone) > 0 {
		r.everyone(func(e *ent) { e.p.event("i-", gone) })
	}
	if r.mode != "dm" {
		return
	}
	if r.lootT += dt; r.lootT > 25 {
		r.lootT = 0
		if len(r.items) < 45 {
			r.sayItems(r.scatter(0.35)...)
		}
	}
}

func (r *room) takenBy(it *item) bool {
	for _, e := range r.ents {
		if e.human() && e.targetable() && math.Abs(e.y-it.y) < 1.3 && math.Abs(e.x-it.x) < 1.9 && math.Hypot(e.x-it.x, e.z-it.z) < 1.9 && e.take(it.kind) {
			e.p.dirty, e.p.ammo = true, true
			e.p.event("g", it.kind)
			return true
		}
	}
	return false
}

// take gives an item to a person, or reports false when they have no use for it.
func (e *ent) take(kind int) bool {
	p := e.p
	better := func(g *gear, lv int, t *[4]gearLevel) bool {
		if lv < g.lv || (lv == g.lv && g.dur > t[lv].dur*0.6) {
			return false
		}
		*g = newGear(lv, t)
		return true
	}
	switch {
	case kind == itAmmo:
		used := false
		for w := range weapons {
			if p.own[w] && p.res[w] < weapons[w].capacity { // ammunition is for the guns in the bag
				p.res[w] = min(weapons[w].capacity, p.res[w]+weapons[w].give)
				used = true
			}
		}
		return used
	case kind == itMed:
		if p.meds >= 5 {
			return false
		}
		p.meds++
		return true
	case kind <= itDmr:
		w := kind - itPistol
		if p.own[w] && p.res[w] >= weapons[w].capacity {
			return false
		}
		if !p.own[w] {
			p.own[w], p.mag[w] = true, weapons[w].mag
		}
		p.res[w] = min(weapons[w].capacity, p.res[w]+weapons[w].give)
		return true
	case kind <= itVest3:
		return better(&e.vest, kind-itVest1+1, &vests)
	default:
		return better(&e.helm, kind-itHelm1+1, &helmets)
	}
}
