package mabar

import "math"

// Bot states (ai.js): what a bot is busy with.
type botState uint8

const (
	stLand botState = iota
	stLoot
	stRotate
	stHunt
	stCover
	stHeal
	stEngage
	stDrop
)

// brain is the part of an entity that only bots use.
type brain struct {
	state                            botState
	skill, run                       float64
	st, react, seenT, lostT          float64
	scanT, alertT, pauseT, strafeT   float64
	cd, burstPause, reloadT, healT   float64
	hunt, coverT, rotT, lootT        float64
	stuckT, sx, sz, steerOff, steerT float64
	aimYaw, t0, strafe               float64
	burst, mag, meds, dropID         int
	bldg, looks                      int // the building being searched, spots seen there
	nav                              *navPath
	navT, fallV                      float64
	goal, lastSeen                   *place
	tgt                              *ent
	wantX, wantZ                     float64
	moving                           bool
}

// place is a point with a height: bots live on every floor.
type place struct{ x, y, z float64 }

// navPath is the way through doors and up stairs to storey f1 of building i1.
type navPath struct {
	i1, f1, k int
	path      []point
}

const stepH = 0.38 // how high a step anybody can walk up

func (r *room) randWeapon() int {
	return r.pick(botGuns[:])
}

func (r *room) randGearLv() int {
	switch k := r.rnd.Float64(); {
	case k < 0.5:
		return 0
	case k < 0.86:
		return 1
	}
	return 2
}

func (e *ent) arm(w int) {
	e.wid, e.brain.mag, e.brain.reloadT, e.brain.burst, e.brain.cd = w, weapons[w].mag, 0, 0, 0.5
}

// makeBot turns a slot into a fresh bot. In the battle royale bots parachute to buildings with empty
// hands, like people, and search building bldg first; bldg is -1 for a bot that appears on the ground.
func (r *room) makeBot(e *ent, name string, at point, bldg int) {
	R := r.rnd.Float64
	skill := (0.3 + R()*0.62) * r.diff.skill
	w, vest, helm := r.randWeapon(), r.randGearLv(), r.randGearLv()
	if bldg >= 0 {
		w, vest, helm = fist, 0, 0
	}
	*e = ent{slot: e.slot, name: name, team: -1 - e.slot, look: e.look, kills: e.kills, deaths: e.deaths, hist: e.hist,
		x: at.x, z: at.z, yaw: R() * twoPi, hp: 100 * r.diff.hp, alive: true, wid: w,
		vest: newGear(vest, &vests), helm: newGear(helm, &helmets)}
	e.brain = brain{state: stRotate, skill: skill, run: 4.1 + skill*0.7, mag: weapons[w].mag, meds: 1 + r.rnd.IntN(2), strafe: 1, scanT: R() * 0.3,
		sx: at.x, sz: at.z, dropID: -1, bldg: bldg, t0: -100, aimYaw: e.yaw}
	if bldg >= 0 {
		e.air = 4 + R()*12
		e.brain.state, e.brain.st, e.brain.t0 = stLand, R()*5+0.5, r.time
	}
}

// noise: a shot or footsteps point the bots nearby at their source.
func (r *room) noise(x, y, z, radius float64, src *ent) {
	for _, b := range r.ents {
		if !b.alive || b.human() || b == src || b.brain.tgt != nil || b.wid == fist { // without a gun: find one first
			continue
		}
		if d := math.Hypot(b.x-x, b.z-z); d < radius && d > 4 && r.rnd.Float64() < 0.4 {
			b.brain.alertT, b.brain.hunt = 5, 5
			b.brain.lastSeen = &place{x + (r.rnd.Float64()-0.5)*8, y, z + (r.rnd.Float64()-0.5)*8}
			b.startHunt()
		}
	}
}

func (e *ent) startHunt() {
	if e.brain.state != stCover && e.brain.state != stHeal {
		e.brain.state, e.brain.st = stHunt, 0
	}
}

func (r *room) needRotate(b *ent) bool {
	if r.mode != "br" {
		return false
	}
	z := &r.zone
	if math.Hypot(b.x-z.cx, b.z-z.cz) > z.r-2 {
		return true
	}
	return b.wid != fist && r.zoneSoon() && math.Hypot(b.x-z.next.cx, b.z-z.next.cz) > z.next.r-4
}

func (r *room) think(b *ent, dt float64) {
	B, W := &b.brain, &weapons[b.wid]
	if b.air > 0 {
		b.air -= dt
		b.y = max(0, b.air*8)
		B.moving, B.t0 = false, r.time
		return
	}
	B.st += dt
	B.alertT = max(0, B.alertT-dt)
	needRot := r.needRotate(b)
	if B.scanT -= dt; B.scanT <= 0 {
		B.scanT = 0.2 + r.rnd.Float64()*0.12
		r.scan(b, W)
	}
	B.cd -= dt
	if B.reloadT > 0 {
		if B.reloadT -= dt; B.reloadT <= 0 {
			B.mag = W.mag
		}
	}
	B.pauseT -= dt
	if B.tgt != nil && !B.tgt.targetable() {
		B.tgt = nil
	}
	if B.state == stHeal {
		B.healT += dt
		b.crouch, B.moving = 1, false
		if B.healT >= 3.2 {
			b.hp = min(100, b.hp+45)
			B.meds--
			B.state, B.st, b.crouch, B.healT = stRotate, 0, 0, 0
		}
		if B.tgt != nil && B.seenT > 0.3 && b.dist(B.tgt) < 30 {
			B.state, B.st, b.crouch, B.healT = stEngage, 0, 0, 0
		}
		return
	}
	if b.hp < 38 && B.meds > 0 && (B.tgt == nil || B.seenT < 0.1) && B.state != stCover {
		B.state, B.st, B.coverT = stCover, 0, 0
		r.pickCover(b)
	}
	if B.tgt != nil {
		if B.state != stEngage && B.state != stCover {
			B.state, B.st, B.seenT = stEngage, 0, 0
			B.react = (0.3 + (1-B.skill)*0.55) * r.diff.react
		}
		if B.state == stCover && b.hp > 38 {
			B.state, B.st = stEngage, 0
		}
	} else if B.state == stEngage {
		B.state, B.st, B.hunt = stHunt, 0, 4
	}
	if B.tgt == nil && B.state != stCover && B.state != stDrop {
		for _, d := range r.drops {
			if !d.landed || d.taken || B.dropID == d.id {
				continue
			}
			B.dropID = d.id
			if math.Hypot(d.x-b.x, d.z-b.z) < 150 && r.rnd.Float64() < 0.55 {
				B.state, B.st, B.goal = stDrop, 0, &place{d.x, 0, d.z}
			}
			break
		}
	}
	run := B.run
	if needRot {
		run += 0.8
	}
	switch B.state {
	case stDrop:
		d := r.dropByID(B.dropID)
		switch {
		case d == nil || d.taken || B.st > 60:
			B.state, B.st, B.goal = stRotate, 0, nil
		case math.Hypot(d.x-b.x, d.z-b.z) < 1.8:
			r.claimDrop(b, d)
			B.state, B.st, B.goal = stRotate, 0, nil
		default:
			r.travel(b, place{d.x, 0, d.z}, run, dt)
		}
	case stLand:
		B.moving = false
		if B.st > 0.6+float64(b.slot%4)*0.5 {
			r.lootAt(b, B.bldg)
		}
	case stLoot:
		r.doLoot(b, dt)
	case stRotate:
		r.doRotate(b, dt, needRot)
	case stHunt:
		B.hunt -= dt
		if B.lastSeen != nil {
			r.travel(b, *B.lastSeen, B.run*0.9, dt)
		} else {
			B.moving = false
			b.yaw += (float64(b.slot%2)*2 - 1) * 1.6 * dt
			B.aimYaw = b.yaw
		}
		if B.hunt <= 0 || (B.lastSeen != nil && math.Hypot(b.x-B.lastSeen.x, b.z-B.lastSeen.z) < 2 && math.Abs(b.y-B.lastSeen.y) < 1.5) {
			B.st = 0
			if needRot {
				B.state = stRotate
			} else {
				r.chooseLoot(b)
			}
		}
	case stCover:
		B.coverT += dt
		if B.goal == nil {
			r.pickCover(b)
		}
		if math.Hypot(B.goal.x-b.x, B.goal.z-b.z) > 1.2 && B.coverT < 7 {
			r.travel(b, *B.goal, B.run+0.4, dt)
		} else {
			B.state, B.healT, B.moving = stHeal, 0, false
		}
	case stEngage:
		r.engage(b, dt, W)
	}
	if needRot && (B.state == stLoot || B.state == stLand || B.state == stHeal) {
		B.state, B.st = stRotate, 0
	}
}

// scan looks for the enemy worth shooting: near, in front, and in line of sight.
func (r *room) scan(b *ent, W *weapon) {
	B := &b.brain
	fx, fz := -math.Sin(B.aimYaw), -math.Cos(B.aimYaw)
	var best *ent
	bd := 1e9
	for _, o := range r.ents {
		if o == b || !o.targetable() || (!o.human() && r.time-B.t0 < 13) {
			continue
		}
		dx, dz := o.x-b.x, o.z-b.z
		d := math.Hypot(dx, dz)
		if d > W.see*r.diff.see || d < 0.01 {
			continue
		}
		near := d < 14 || B.alertT > 0 || B.state == stEngage
		if !near && (dx*fx+dz*fz)/d < 0.3 {
			continue
		}
		spot := 0.06 // far away it takes time to notice somebody, less so when alerted
		if B.alertT > 0 {
			spot = 0.3
		}
		if d > 40 && o != B.tgt && r.rnd.Float64() > max(spot, 0.55-d/300) {
			continue
		}
		eff := d
		if o == B.tgt {
			eff *= 0.7
		}
		if eff >= bd || (!r.arena.los(b.x, b.y+1.55, b.z, o.x, o.y+1.2-o.crouch*0.4, o.z) && !r.arena.los(b.x, b.y+1.55, b.z, o.x, o.y+1.62, o.z)) {
			continue
		}
		best, bd = o, eff
	}
	if best != nil {
		if B.tgt != best {
			B.tgt, B.seenT = best, 0
			B.react = (0.28 + (1-B.skill)*0.55) * r.diff.react
		}
		B.lastSeen, B.lostT = &place{best.x, best.y, best.z}, 0
	} else if B.tgt != nil {
		if B.lostT += 0.25; B.lostT > 0.6 {
			B.hunt, B.tgt = 4, nil
		}
	}
}

func (r *room) chooseLoot(b *ent) {
	best, bs := -1, 1e9
	for range 4 {
		i := r.rnd.IntN(len(r.arena.buildings))
		bd := &r.arena.buildings[i]
		d := math.Hypot(bd.cx-b.x, bd.cz-b.z) + r.rnd.Float64()*25
		if d < bs && (r.mode != "br" || math.Hypot(bd.cx-r.zone.cx, bd.cz-r.zone.cz) < r.zone.r-6) {
			best, bs = i, d
		}
	}
	if best < 0 {
		b.brain.state, b.brain.st = stRotate, 0
		return
	}
	r.lootAt(b, best)
}

// lootAt sends a bot to one of the loot spots of a building; without a gun, to the gun's.
func (r *room) lootAt(b *ent, bi int) {
	B, spots := &b.brain, r.arena.buildings[bi].loot
	if B.bldg == bi && B.state == stLoot {
		B.looks++
	} else {
		B.looks = 0
	}
	s := spots[0]
	if b.wid != fist {
		s = spots[r.rnd.IntN(len(spots))]
	}
	B.bldg, B.state, B.st, B.lootT, B.nav = bi, stLoot, 0, -1, nil
	B.goal = &place{s.x, s.y, s.z}
}

func (r *room) doLoot(b *ent, dt float64) {
	B, R, g := &b.brain, r.rnd.Float64, b.brain.goal
	if g == nil || B.st > 60 {
		B.state, B.st, B.goal = stRotate, 0, nil
		return
	}
	if B.lootT < 0 {
		if math.Hypot(g.x-b.x, g.z-b.z) > 1 || math.Abs(g.y-b.y) > 1 {
			r.travel(b, *g, B.run*0.8, dt)
			return
		}
		B.lootT = 1.2 + R()*3
		if g.y > 1 { // keep watch from upstairs for a while
			B.lootT = 2.5 + R()*6
		}
		r.grab(b)
	}
	B.moving = false
	B.aimYaw = turnTo(B.aimYaw, b.yaw+math.Sin(r.time*0.7+float64(b.slot))*0.8, dt*1.2)
	if B.lootT = max(0, B.lootT-dt); B.lootT > 0 {
		return
	}
	switch {
	case b.wid != fist && B.looks < 3 && r.arena.buildings[B.bldg].nf > 1 && R() < 0.6:
		r.lootAt(b, B.bldg) // another floor of the same building
	case b.wid == fist || R() < 0.45:
		r.chooseLoot(b)
	default:
		B.state, B.st, B.goal = stRotate, 0, nil
	}
}

func (r *room) grab(b *ent) {
	R := r.rnd.Float64
	if w := r.lootGun(b, b.brain.bldg); w >= 0 {
		b.arm(w)
	} else if b.wid == fist && R() < 0.92 {
		b.arm(r.randWeapon())
	}
	if b.vest.lv == 0 && R() < 0.5 {
		b.vest = newGear(r.randGearLv(), &vests)
	}
	if b.helm.lv == 0 && R() < 0.5 {
		b.helm = newGear(r.randGearLv(), &helmets)
	}
}

func (r *room) doRotate(b *ent, dt float64, needRot bool) {
	B, R := &b.brain, r.rnd.Float64
	B.rotT += dt
	if B.goal == nil || B.rotT > 9 || math.Hypot(B.goal.x-b.x, B.goal.z-b.z) < 2.5 {
		cx, cz, rad := 0.0, 0.0, r.arena.R
		if r.mode == "br" {
			cx, cz, rad = r.zone.next.cx, r.zone.next.cz, r.zone.next.r
		}
		a, d := R()*twoPi, math.Sqrt(R())*rad*0.7
		p := place{cx + math.Cos(a)*d, 0, cz + math.Sin(a)*d}
		if r.arena.blockedAt(p.x, p.z, 0.8, 0, 3.4) {
			p = place{cx + math.Cos(a+0.7)*d*0.8, 0, cz + math.Sin(a+0.7)*d*0.8}
		}
		B.goal, B.rotT = &p, 0
	}
	speed := B.run * 0.85
	if needRot {
		speed = B.run + 0.8
	}
	r.travel(b, *B.goal, speed, dt)
	if !needRot && B.st > 6 {
		r.chooseLoot(b)
	}
}

func (r *room) pickCover(b *ent) {
	B := &b.brain
	if b.y > 1 { // upstairs: stay where you are
		B.goal = &place{b.x, b.y, b.z}
		return
	}
	thr := point{b.x - 10, b.z}
	if B.lastSeen != nil {
		thr = point{B.lastSeen.x, B.lastSeen.z}
	}
	var best *place
	bs := 1e9
	r.near = r.arena.groupsNear(b.x, b.z, 32, r.near)
	for _, g := range r.near {
		if g.y0 > 0.5 || g.y1 < 1 || len(g.idx) == 0 { // it has to stand on the ground and cover a body
			continue
		}
		cx, cz := (g.x0+g.x1)/2, (g.z0+g.z1)/2
		d0 := math.Hypot(cx-b.x, cz-b.z)
		if d0 > 30 || d0 < 1 {
			continue
		}
		ux, uz := cx-thr.x, cz-thr.z
		l := max(math.Hypot(ux, uz), 1e-6)
		p := point{cx + ux/l*((g.x1-g.x0)/2+1.4), cz + uz/l*((g.z1-g.z0)/2+1.4)}
		if r.arena.blockedAt(p.x, p.z, 0.5, 0, 3.4) {
			continue
		}
		if r.losFlat(p, thr) {
			d0 += 40
		}
		if d0 < bs {
			best, bs = &place{p.x, 0, p.z}, d0
		}
	}
	if best == nil {
		best = &place{b.x + (b.x - thr.x), 0, b.z + (b.z - thr.z)}
	}
	B.goal = best
}

func (r *room) losFlat(a, b point) bool { return r.arena.los(a.x, 1.4, a.z, b.x, 1.4, b.z) }

func (r *room) engage(b *ent, dt float64, W *weapon) {
	B, R, t := &b.brain, r.rnd.Float64, b.brain.tgt
	dx, dz := t.x-b.x, t.z-b.z
	d := max(math.Hypot(dx, dz), 0.01)
	ux, uz := dx/d, dz/d
	B.seenT += dt
	B.react -= dt
	lead := min(0.35, d/380) * (0.3 + B.skill*0.7) * r.diff.lead
	want := yawOf(t.x+t.vx*lead-b.x, t.z+t.vz*lead-b.z)
	speed := (5 + 9*B.skill) * r.diff.aim
	if B.react > 0 {
		speed *= 0.6
	}
	B.aimYaw = turnTo(B.aimYaw, want+math.Sin(r.time*3.1+float64(b.slot)*2.3)*0.012*(1.2-B.skill), speed*dt)
	aimErr := math.Abs(angDiff(want, B.aimYaw))
	high := 1.18
	if R() < 0.12*B.skill {
		high = 1.58
	}
	b.pitch += (math.Atan2(t.y+high-1.4-b.y, d) - b.pitch) * min(1, dt*9)

	far := d > W.prefHi+25 // from far away: run closer, stop, shoot, run again
	if B.strafeT -= dt; B.strafeT <= 0 {
		B.strafe, B.strafeT = 1, 0.6+R()*1.1
		if R() < 0.5 {
			B.strafe = -1
		}
		if far {
			if R() < 0.65 {
				B.pauseT = 1 + R()*1.6
			}
		} else if R() < 0.18+B.skill*0.15 {
			B.pauseT = 0.35 + R()*0.4
		}
	}
	fwd, side := 0.0, 2.5
	if d > W.prefHi {
		fwd = 1
	} else if d < W.prefLo {
		fwd = -1
	}
	if B.pauseT > 0 {
		side = 0
	}
	ahead := 3.0
	switch {
	case b.wid == amr || b.wid == dmr:
		side *= 0.2
	case b.wid == fist:
		side, ahead = 0, B.run
	}
	if far {
		ahead = B.run
		if B.pauseT > 0 {
			ahead = 0
		}
	}
	B.wantX, B.wantZ = -uz*B.strafe*side+ux*fwd*ahead, ux*B.strafe*side+uz*fwd*ahead
	if b.wid == shotgun && d > 8 {
		B.wantX, B.wantZ = ux*B.run-uz*B.strafe*1.4, uz*B.run+ux*B.strafe*1.4
	}
	B.moving = true
	b.crouch = 0
	if (b.wid == amr || b.wid == dmr) && d > 50 && B.pauseT > 0 {
		b.crouch = 0.6
	}

	if B.reloadT > 0 {
		return
	}
	if B.mag <= 0 {
		B.reloadT, B.burst = W.reload*(1.15-0.25*B.skill), 0
		return
	}
	need := 0.07 + 0.05*B.skill
	switch b.wid {
	case amr:
		need = 0.012
	case fist:
		need = 0.4
	}
	if far && b.speed > 2 || b.wid == fist && d > reach { // nobody shoots at a run
		return
	}
	if B.react > 0 || B.cd > 0 || aimErr > need {
		return
	}
	if B.burstPause > 0 {
		B.burstPause -= dt
		return
	}
	if !r.arena.los(b.x, b.y+1.4, b.z, t.x, t.y+1.2, t.z) && !r.arena.los(b.x, b.y+1.4, b.z, t.x, t.y+1.6, t.z) {
		return
	}
	r.botFire(b, W)
	B.cd = 1 / W.rate * (0.9 + R()*0.25)
	switch b.wid {
	case ar, smg:
		if B.burst++; B.burst >= 3+r.rnd.IntN(5) {
			B.burst, B.burstPause = 0, (0.18+R()*0.45*(1.2-B.skill))*r.diff.pause
		}
	case shotgun, amr:
	default:
		B.cd += 0.05 + (1-B.skill)*0.25
	}
}

func (r *room) botFire(b *ent, W *weapon) {
	B, R := &b.brain, r.rnd.Float64
	rng := view + 30
	if b.wid == fist {
		rng = reach
	} else {
		B.mag--
	}
	ox, oy, oz := b.x, b.y+1.38-b.crouch*0.4, b.z
	spread := W.spread * r.diff.spread * (1 + 2.4*(1-B.skill)) * (1 + min(1.5, b.speed/3.5)*1.3) * (1 + 1.6*math.Exp(-B.seenT*1.4))
	cp, sp := math.Cos(b.pitch), math.Sin(b.pitch)
	fx, fz := -math.Sin(B.aimYaw), -math.Cos(B.aimYaw)
	ends := make([]shotEnd, 0, 3)
	for range W.pellets {
		a, rad := R()*twoPi, spread*math.Sqrt(R())
		dx, dy, dz := fx*cp-fz*math.Cos(a)*rad, sp+math.Sin(a)*rad, fz*cp+fx*math.Cos(a)*rad
		l := math.Sqrt(dx*dx + dy*dy + dz*dz)
		dx, dy, dz = dx/l, dy/l, dz/l
		best := r.wallDist(ox, oy, oz, dx, dy, dz, rng)
		var victim *ent
		var vhead bool
		for _, o := range r.ents {
			if o == b || !o.targetable() {
				continue
			}
			if t, head, ok := hitBody(o.x, o.y, o.z, o.crouch, o.scale(), ox, oy, oz, dx, dy, dz); ok && t < best {
				best, victim, vhead = t, o, head
			}
		}
		if len(ends) < 3 {
			ends = append(ends, shotEnd{ox + dx*best, oy + dy*best, oz + dz*best, victim != nil})
		}
		if victim != nil {
			mul := 0.36
			if victim.human() {
				mul = 0.58 * r.diff.toHuman
			}
			r.damage(victim, damageAt(b.wid, best, vhead)*mul, vhead, b, b.wid)
		}
	}
	r.sayShot(b, ends)
	if b.wid != fist {
		r.noise(b.x, b.y, b.z, 42, b)
	}
}

func (r *room) wallDist(ox, oy, oz, dx, dy, dz, maxT float64) float64 {
	t := r.arena.ray(ox, oy, oz, dx, dy, dz, maxT)
	if dy < -1e-5 {
		t = min(t, -oy/dy)
	}
	return min(t, maxT)
}

var steerOffsets = [...]float64{0, 0.45, -0.45, 0.9, -0.9, 1.4, -1.4, 2.0, -2.0}

// travel walks to any place on the map: through doors and over stairs when it is in another building
// or on another floor.
func (r *room) travel(b *ent, to place, speed, dt float64) {
	B, a := &b.brain, r.arena
	i0, i1 := a.buildingAt(b.x, b.z), a.buildingAt(to.x, to.z)
	f1, n := a.levelAt(i1, to.y), B.nav
	fresh := n != nil && n.i1 == i1 && n.f1 == f1 && r.time-B.navT < 0.6
	B.navT = r.time
	if !fresh {
		if i0 == i1 && a.levelAt(i0, b.y) == f1 && a.onStairs(i0, b.x, b.y, b.z) < 0 {
			B.nav = nil
			r.goTo(b, to.x, to.z, speed, i0 >= 0, dt)
			return
		}
		n = &navPath{i1: i1, f1: f1, path: a.route(i0, b.y, b.x, b.z, i1, f1)}
		B.nav = n
	}
	d := math.Hypot(n.path[n.k].x-b.x, n.path[n.k].z-b.z)
	if d < 0.45 {
		if n.k++; n.k >= len(n.path) {
			B.nav = nil
			return
		}
	}
	if i0 >= 0 {
		speed = min(speed, 3.6)
	}
	r.goTo(b, n.path[n.k].x, n.path[n.k].z, speed, i0 >= 0 || d < 4, dt)
}

// goTo heads for a point and steers around what stands in the way.
func (r *room) goTo(b *ent, gx, gz, speed float64, straight bool, dt float64) {
	B := &b.brain
	dx, dz := gx-b.x, gz-b.z
	d := math.Hypot(dx, dz)
	if d < 0.05 {
		B.moving = false
		return
	}
	ang := math.Atan2(dz, dx)
	if !straight && d > 1.8 {
		if B.steerT -= dt; B.steerT <= 0 {
			B.steerT = 0.1 + r.rnd.Float64()*0.05
			bestOff, bs := 0.0, -1e9
			for _, off := range steerOffsets {
				ca, sa := math.Cos(ang+off), math.Sin(ang+off)
				clear := 0.0
				for k := 1.0; k <= 4 && !r.arena.blockedAt(b.x+ca*k*0.8, b.z+sa*k*0.8, 0.45, 0.25, 1.7); k++ {
					clear = k
				}
				score := clear - math.Abs(off)*0.55
				if off == B.steerOff {
					score += 0.5
				}
				if score > bs {
					bestOff, bs = off, score
				}
			}
			B.steerOff = bestOff
		}
		ang += B.steerOff
	}
	B.wantX, B.wantZ, B.moving = math.Cos(ang)*speed, math.Sin(ang)*speed, true
}

func (r *room) moveBot(b *ent, dt float64) {
	B := &b.brain
	tx, tz := 0.0, 0.0
	if B.moving {
		tx, tz = B.wantX, B.wantZ
	}
	ax, az := tx-b.vx, tz-b.vz
	acc := 20 * dt
	if math.Hypot(tx, tz) > math.Hypot(b.vx, b.vz) {
		acc = 13 * dt
	}
	if l := math.Hypot(ax, az); l > acc {
		b.vx += ax / l * acc
		b.vz += az / l * acc
	} else {
		b.vx, b.vz = tx, tz
	}
	b.speed = math.Hypot(b.vx, b.vz)
	if B.moving {
		if id, dir, ok := r.arena.doorPush(b.x, b.z, tx, tz, b.y, 0.38); ok && dir != 0 {
			r.moveDoor(id, dir)
		}
	}
	x, z := r.arena.push(b.x+b.vx*dt, b.z+b.vz*dt, 0.38, b.y+stepH, b.y+1.7)
	b.x, b.z = r.keepInside(x, z)
	if fl := r.arena.floorAt(b.x, b.z, 0.32, b.y+stepH); fl >= b.y {
		b.y, B.fallV = fl, 0
	} else {
		B.fallV += 14.5 * dt
		b.y = max(fl, b.y-max(2.5, B.fallV)*dt)
	}
	if B.state == stEngage || B.state == stHeal {
		b.yaw = turnTo(b.yaw, B.aimYaw, 9*dt)
	} else {
		if b.speed > 0.4 {
			w := yawOf(b.vx, b.vz)
			b.yaw = turnTo(b.yaw, w, 7*dt)
			B.aimYaw = turnTo(B.aimYaw, w, 8*dt)
		}
		B.aimYaw = turnTo(B.aimYaw, b.yaw, 8*dt)
		b.pitch *= 1 - min(1, dt*4)
	}
	// Stuck means: it wants to walk and has not got 35 cm away for 0.9 s. Walking a loop back to the same
	// spot does not count; that once threw away the route out of small houses over and over.
	if !B.moving || math.Hypot(B.wantX, B.wantZ) <= 1 || math.Hypot(b.x-B.sx, b.z-B.sz) > 0.35 {
		B.sx, B.sz, B.stuckT = b.x, b.z, 0
	} else if B.stuckT += dt; B.stuckT > 0.9 {
		B.nav, B.stuckT = nil, 0
		B.steerOff, B.steerT = 1.2+r.rnd.Float64(), 0.6
		if r.rnd.Float64() < 0.5 {
			B.steerOff = -B.steerOff
		}
		if B.state == stRotate {
			B.goal = nil
		} else if B.state == stLoot && B.st > 25 {
			B.state, B.st, B.goal = stRotate, 0, nil
		}
	}
}

func (r *room) keepInside(x, z float64) (float64, float64) {
	if lim, d := r.arena.R-1.2, math.Hypot(x, z); d > lim {
		return x * lim / d, z * lim / d
	}
	return x, z
}
