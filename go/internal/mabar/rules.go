package mabar

import "math"

// Weapon slots, in the order of the weapon bar.
const (
	pistol = iota
	ar
	shotgun
	amr
	smg
	revolver
	dmr
	fist // always owned: people land with nothing else
	nWeapons
)

const (
	view  = 270.0 // how far anything is drawn (the thinnest fog), so how far bots may shoot
	reach = 2.0   // of a fist
)

// weapon holds both tables of the browser game: ai.js WSTAT (damage and what bots do with it) and
// weapons.js WEAPONS (what a person's gun may do: interval, reload time, penetration, widest cone).
type weapon struct {
	dmg, head            float64
	near, far, farMul    float64
	pellets, mag         int
	rate, spread, reload float64 // bots
	see, prefLo, prefHi  float64 // bots
	interval, reloadP    float64 // people
	cone                 float64 // people: base + bloom, moving and sprinting
	pen, give, capacity  int     // people: bodies pierced, ammunition per pickup, reserve limit
}

var weapons = [nWeapons]weapon{
	pistol:   {28, 2.0, 15, 70, 0.45, 1, 12, 5.2, 0.022, 1.15, 90, 10, 32, 0.17, 1.15, 0.13, 1, 12, 48},
	ar:       {24, 1.9, 30, 130, 0.55, 1, 30, 9.5, 0.016, 1.9, 220, 20, 55, 0.095, 1.9, 0.16, 1, 30, 120},
	shotgun:  {14, 1.5, 6, 24, 0.12, 8, 6, 1.1, 0.05, 2.1, 50, 3, 13, 0.85, 0.46, 0.09, 1, 8, 32},
	amr:      {98, 2.4, 80, 300, 0.85, 1, 5, 0.7, 0.0016, 2.6, view, 60, 130, 1.35, 2.6, 0.11, 3, 5, 20},
	smg:      {17, 1.8, 12, 55, 0.45, 1, 32, 12.5, 0.024, 1.6, 90, 6, 24, 0.075, 1.6, 0.17, 1, 32, 128},
	revolver: {46, 2.0, 20, 90, 0.5, 1, 6, 2.3, 0.014, 2.0, 120, 12, 36, 0.4, 2.0, 0.13, 1, 6, 30},
	dmr:      {40, 2.0, 60, 240, 0.7, 1, 12, 3.4, 0.006, 2.2, view, 35, 90, 0.27, 2.2, 0.13, 1, 12, 48},
	fist:     {22, 1.5, 2, 3, 1, 1, 1, 1.9, 0.02, 1, 9, 0, 1.2, 0.5, 1, 0.1, 1, 0, 0},
}

// botGuns is what bots find in houses and respawn with. The AMR is not in it: that one only comes
// in supply drops, for people. worth is how much a bot wants a weapon.
var (
	botGuns = [...]weight{{smg, 26}, {pistol, 20}, {ar, 18}, {shotgun, 14}, {revolver, 12}, {dmr, 10}}
	worth   = [nWeapons]int{pistol: 1, revolver: 2, shotgun: 3, smg: 3, ar: 4, dmr: 4, amr: 5}
	// loud is how far bots hear a person's shot
	loud = [nWeapons]float64{pistol: 48, ar: 48, shotgun: 55, amr: 70, smg: 44, revolver: 52, dmr: 60, fist: 6}
)

func damageAt(w int, dist float64, head bool) float64 {
	p := &weapons[w]
	k := 1.0
	if dist >= p.far {
		k = p.farMul
	} else if dist > p.near {
		k = 1 - (1-p.farMul)*(dist-p.near)/(p.far-p.near)
	}
	if head {
		k *= p.head
	}
	return p.dmg * k
}

const bodyScale = 1.12

// difficulty scales the bots; index as in the game's settings (mudah, sedang, sulit).
type difficulty struct{ toHuman, react, aim, spread, see, skill, hp, pause, lead float64 }

var difficulties = [3]difficulty{
	{0.5, 1.9, 0.62, 1.7, 0.72, 0.7, 0.75, 1.8, 0.2},
	{0.72, 1.35, 0.82, 1.3, 0.88, 0.88, 0.9, 1.25, 0.6},
	{1, 1, 1, 1, 1, 1, 1, 1, 1},
}

// gear is a vest or helmet: it cuts part of the damage until its durability is gone.
type gear struct {
	lv  int
	dur float64
}

type gearLevel struct{ cut, dur float64 }

var (
	vests   = [4]gearLevel{{}, {0.3, 80}, {0.4, 150}, {0.55, 220}}
	helmets = [4]gearLevel{{}, {0.3, 80}, {0.4, 150}, {0.55, 230}}
)

func newGear(lv int, t *[4]gearLevel) gear { return gear{lv, t[lv].dur} }

func (g *gear) absorb(dmg float64, t *[4]gearLevel) float64 {
	if g.lv == 0 || g.dur <= 0 {
		return dmg
	}
	cut := dmg * t[g.lv].cut
	if g.dur -= dmg; g.dur <= 0 {
		*g = gear{}
	}
	return dmg - cut
}

// hitBody tests a ray against a body (cylinder) and head (sphere) standing at (x, y, z).
func hitBody(x, y, z, crouch, scale, ox, oy, oz, dx, dy, dz float64) (t float64, head, ok bool) {
	th, tb := math.Inf(1), math.Inf(1)
	r := 0.21 * scale
	px, py, pz := ox-x, oy-(y+1.62*scale-crouch*0.5), oz-z
	b, c := px*dx+py*dy+pz*dz, px*px+py*py+pz*pz-r*r
	if disc := b*b - c; disc >= 0 {
		if t := -b - math.Sqrt(disc); t >= 0 {
			th = t
		} else if c < 0 {
			th = 0
		}
	}
	r = 0.34 * scale
	if a := dx*dx + dz*dz; a >= 1e-9 {
		b, c := px*dx+pz*dz, px*px+pz*pz-r*r
		if disc := b*b - a*c; disc >= 0 {
			s := math.Sqrt(disc)
			t := (-b - s) / a
			if t < 0 {
				t = (-b + s) / a
			}
			if hy := oy + dy*t; t >= 0 && hy >= y && hy <= y+1.46*scale-crouch*0.4 {
				tb = t
			}
		}
	}
	if math.IsInf(th, 1) && math.IsInf(tb, 1) {
		return 0, false, false
	}
	if th <= tb {
		return th, true, true
	}
	return tb, false, true
}

func clamp(v, lo, hi float64) float64 { return min(max(v, lo), hi) }

func angDiff(a, b float64) float64 {
	d := math.Mod(a-b, twoPi)
	if d > math.Pi {
		d -= twoPi
	} else if d < -math.Pi {
		d += twoPi
	}
	return d
}

func turnTo(cur, target, step float64) float64 {
	return cur + clamp(angDiff(target, cur), -step, step)
}

func yawOf(dx, dz float64) float64 { return math.Atan2(-dx, -dz) }

var botNames = []string{"Rafi", "Bima77", "Sinta", "NoobMaster", "Dewi_X", "Joko", "Tegar", "Ayu", "Kevin_ID", "Putra", "Nadia", "Reza", "Siti", "Dimas", "Fajar", "Lala", "Agus", "Wulan", "Hendra", "Bayu",
	"Mega", "Yoga", "Rina", "Andi", "Vina", "Galih", "Tika", "Ilham", "Citra", "Dani", "Kadek", "Komang", "Ketut", "Wayan_Sniper", "Made", "Gede", "Ratu", "Ucok", "Butet", "Asep",
	"Ujang", "Teddy", "Nyoman", "Iqbal", "Zaki", "Salsa", "Rizky", "Aldi", "Nanda", "Pevita", "Bagas", "Satria", "Langit", "Senja", "Arya", "Kirana", "Raka", "Dika", "Febri", "Oki"}
