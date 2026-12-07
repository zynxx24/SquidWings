package mabar

import "math"

// Item kinds, in the order net.js knows them.
const (
	itAmmo = iota
	itMed
	itPistol // itPistol+w is weapon w
	itAr
	itShotgun
	itAmr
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
	x, z     float64
	ttl      float64 // 0: stays
}

type weight struct{ kind, n int }

var lootTables = map[string][]weight{
	"br": {{itAmmo, 30}, {itMed, 15}, {itAr, 15}, {itShotgun, 10}, {itAmr, 4}, {itPistol, 6}, {itVest1, 7}, {itVest2, 4}, {itVest3, 1}, {itHelm1, 7}, {itHelm2, 4}, {itHelm3, 1}},
	"dm": {{itAmmo, 34}, {itMed, 18}, {itShotgun, 12}, {itAmr, 6}, {itVest1, 6}, {itVest2, 5}, {itHelm1, 6}, {itHelm2, 5}, {itVest3, 1}, {itHelm3, 1}},
}

func (r *room) addItem(kind int, x, z, ttl float64) *item {
	if len(r.items) >= maxItems {
		return nil
	}
	r.itemID++
	it := &item{r.itemID, kind, x, z, ttl}
	r.items = append(r.items, it)
	return it
}

// scatter puts loot on a share of the map's loot spots.
func (r *room) scatter(share float64) []*item {
	table := lootTables[r.mode]
	total := 0
	for _, w := range table {
		total += w.n
	}
	var added []*item
	for _, s := range r.arena.loot {
		chance := 0.5
		if s.indoor {
			chance = 0.85
		}
		if r.rnd.Float64() > chance*share {
			continue
		}
		n := r.rnd.IntN(total)
		for _, w := range table {
			if n -= w.n; n < 0 {
				if it := r.addItem(w.kind, s.x, s.z, 0); it != nil {
					added = append(added, it)
				}
				break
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
	put := func(kind int, dx, dz float64) {
		if it := r.addItem(kind, v.x+dx, v.z+dz, ttl); it != nil {
			r.sayItems(it)
		}
	}
	if v.human() && r.mode == "br" {
		for w := ar; w < nWeapons; w++ {
			if v.p.own[w] {
				put(itPistol+w, 0.5+float64(w)*0.2, 0.3)
			}
		}
	} else if v.wid != pistol {
		put(itPistol+v.wid, 0.5, 0.3)
	}
	put(itAmmo, -0.4, -0.3)
	if v.human() && v.p.meds > 0 || !v.human() && v.brain.meds > 0 && r.rnd.Float64() < 0.6 {
		put(itMed, 0, 0.7)
	}
	if v.vest.lv > 0 {
		put(itVest1+v.vest.lv-1, -0.6, 0.5)
	}
	if v.helm.lv > 0 {
		put(itHelm1+v.helm.lv-1, 0.6, -0.6)
	}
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
		if len(r.items) < 70 {
			r.sayItems(r.scatter(0.35)...)
		}
	}
}

func (r *room) takenBy(it *item) bool {
	for _, e := range r.ents {
		if e.human() && e.targetable() && e.y < 1.5 && math.Abs(e.x-it.x) < 1.9 && math.Hypot(e.x-it.x, e.z-it.z) < 1.9 && e.take(it.kind) {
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
			if p.res[w] < weapons[w].capacity {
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
	case kind <= itAmr:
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
