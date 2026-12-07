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
	burst, mag, meds, pi, dropID     int
	path                             []point
	goal, lastSeen                   *point
	tgt                              *ent
	wantX, wantZ                     float64
	moving                           bool
}

func (r *room) randWeapon() int {
	switch k := r.rnd.Float64(); {
	case k < 0.5:
		return ar
	case k < 0.72:
		return shotgun
	case k < 0.86:
		return pistol
	}
	return amr
}

func (r *room) randGearLv() int {
	switch k := r.rnd.Float64(); {
	case k < 0.45:
		return 0
	case k < 0.8:
		return 1
	case k < 0.96:
		return 2
	}
	return 3
}

// makeBot turns a slot into a fresh bot. In the battle royale bots parachute to buildings.
func (r *room) makeBot(e *ent, name string, at point, air bool) {
	R := r.rnd.Float64
	skill := (0.3 + R()*0.62) * r.diff.skill
	w := r.randWeapon()
	*e = ent{slot: e.slot, name: name, team: -1 - e.slot, look: e.look, kills: e.kills, deaths: e.deaths, hist: e.hist,
		x: at.x, z: at.z, yaw: R() * twoPi, hp: 100 * r.diff.hp, alive: true, wid: w,
		vest: newGear(r.randGearLv(), &vests), helm: newGear(r.randGearLv(), &helmets)}
	e.brain = brain{state: stRotate, skill: skill, run: 4.1 + skill*0.7, mag: weapons[w].mag, meds: 1 + r.rnd.IntN(2), strafe: 1, scanT: R() * 0.3,
		sx: at.x, sz: at.z, dropID: -1, t0: -100, aimYaw: e.yaw}
	if air {
		e.air = 4 + R()*12
		e.brain.state, e.brain.st, e.brain.t0 = stLand, R()*5+0.5, r.time
	}
}

// noise: a shot or footsteps point the bots nearby at their source.
func (r *room) noise(x, z, radius float64, src *ent) {
	for _, b := range r.ents {
		if !b.alive || b.human() || b == src || b.brain.tgt != nil {
			continue
		}
		if d := math.Hypot(b.x-x, b.z-z); d < radius && d > 4 && r.rnd.Float64() < 0.4 {
			b.brain.alertT, b.brain.hunt = 5, 5
			b.brain.lastSeen = &point{x + (r.rnd.Float64()-0.5)*8, z + (r.rnd.Float64()-0.5)*8}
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
	return r.zoneSoon() && math.Hypot(b.x-z.next.cx, b.z-z.next.cz) > z.next.r-4
}

func (r *room) think(b *ent, dt float64) {
	B, W := &b.brain, &weapons[b.wid]
	if b.air > 0 {
		b.air -= dt
		b.y = max(0, b.air*8)
		B.moving, B.t0 = false, r.time
		return
	}
	b.y = 0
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
				B.state, B.st, B.goal = stDrop, 0, &point{d.x, d.z}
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
			r.goTo(b, d.x, d.z, run, false, dt)
		}
	case stLand:
		B.moving = false
		if B.st > 1.5+float64(b.slot%6) {
			r.chooseLoot(b)
		}
	case stLoot:
		r.doLoot(b, dt)
	case stRotate:
		r.doRotate(b, dt, needRot)
	case stHunt:
		B.hunt -= dt
		if B.lastSeen != nil {
			r.goTo(b, B.lastSeen.x, B.lastSeen.z, B.run*0.9, false, dt)
		} else {
			B.moving = false
			b.yaw += (float64(b.slot%2)*2 - 1) * 1.6 * dt
			B.aimYaw = b.yaw
		}
		if B.hunt <= 0 || (B.lastSeen != nil && math.Hypot(b.x-B.lastSeen.x, b.z-B.lastSeen.z) < 2) {
			B.st, B.path = 0, nil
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
			r.goTo(b, B.goal.x, B.goal.z, B.run+0.4, false, dt)
		} else {
			B.state, B.healT, B.moving = stHeal, 0, false
		}
	case stEngage:
		r.engage(b, dt, W)
	}
	if needRot && (B.state == stLoot || B.state == stLand || B.state == stHeal) {
		B.state, B.st, B.path = stRotate, 0, nil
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
		if d > 40 && o != B.tgt && r.rnd.Float64() > 0.55-d/300 {
			continue
		}
		eff := d
		if o == B.tgt {
			eff *= 0.7
		}
		if eff >= bd || (!r.arena.los(b.x, 1.55, b.z, o.x, o.y+1.2-o.crouch*0.4, o.z) && !r.arena.los(b.x, 1.55, b.z, o.x, o.y+1.62, o.z)) {
			continue
		}
		best, bd = o, eff
	}
	if best != nil {
		if B.tgt != best {
			B.tgt, B.seenT = best, 0
			B.react = (0.28 + (1-B.skill)*0.55) * r.diff.react
		}
		B.lastSeen, B.lostT = &point{best.x, best.z}, 0
	} else if B.tgt != nil {
		if B.lostT += 0.25; B.lostT > 0.6 {
			B.hunt, B.tgt = 4, nil
		}
	}
}

func (r *room) chooseLoot(b *ent) {
	var best *building
	bs := 1e9
	for range 4 {
		bd := &r.arena.buildings[r.rnd.IntN(len(r.arena.buildings))]
		d := math.Hypot(bd.cx-b.x, bd.cz-b.z) + r.rnd.Float64()*25
		if d < bs && (r.mode != "br" || math.Hypot(bd.cx-r.zone.cx, bd.cz-r.zone.cz) < r.zone.r-6) {
			best, bs = bd, d
		}
	}
	B := &b.brain
	B.st = 0
	if best == nil {
		B.state = stRotate
		return
	}
	d := best.door
	B.state, B.pi, B.lootT = stLoot, 0, 0
	B.path = []point{{d.ox, d.oz}, {d.x, d.z}, {d.ix, d.iz}, {best.cx, best.cz}}
}

func (r *room) doLoot(b *ent, dt float64) {
	B := &b.brain
	if B.pi >= len(B.path) {
		B.moving = false
		B.aimYaw = turnTo(B.aimYaw, b.yaw+math.Sin(r.time*0.7+float64(b.slot))*0.8, dt*1.2)
		if B.lootT -= dt; B.lootT <= 0 {
			if r.rnd.Float64() < 0.45 {
				r.chooseLoot(b)
			} else {
				B.state, B.st, B.path, B.goal = stRotate, 0, nil, nil
			}
		}
		return
	}
	p := B.path[B.pi]
	reach, speed := 1.1, B.run*0.8
	if B.pi == 1 {
		reach = 0.7
	}
	if B.pi >= 1 {
		speed = 2.4
	}
	if math.Hypot(p.x-b.x, p.z-b.z) < reach {
		if B.pi++; B.pi >= len(B.path) {
			B.lootT = 2 + r.rnd.Float64()*4
		}
		return
	}
	r.goTo(b, p.x, p.z, speed, B.pi >= 1, dt)
	if B.st > 40 {
		B.state, B.st = stRotate, 0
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
		p := point{cx + math.Cos(a)*d, cz + math.Sin(a)*d}
		if r.arena.blockedAt(p.x, p.z, 0.8, 0, 3.4) {
			p = point{cx + math.Cos(a+0.7)*d*0.8, cz + math.Sin(a+0.7)*d*0.8}
		}
		B.goal, B.rotT = &p, 0
	}
	speed := B.run * 0.85
	if needRot {
		speed = B.run + 0.8
	}
	r.goTo(b, B.goal.x, B.goal.z, speed, false, dt)
	if !needRot && B.st > 6 {
		r.chooseLoot(b)
	}
}

func (r *room) pickCover(b *ent) {
	B := &b.brain
	thr := point{b.x - 10, b.z}
	if B.lastSeen != nil {
		thr = *B.lastSeen
	}
	var best *point
	bs := 1e9
	r.near = r.arena.groupsNear(b.x, b.z, 32, r.near)
	for _, g := range r.near {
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
			best, bs = &p, d0
		}
	}
	if best == nil {
		best = &point{b.x + (b.x - thr.x), b.z + (b.z - thr.z)}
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
	b.pitch += (math.Atan2(t.y+high-1.4, d) - b.pitch) * min(1, dt*9)

	if B.strafeT -= dt; B.strafeT <= 0 {
		B.strafe, B.strafeT = 1, 0.6+R()*1.1
		if R() < 0.5 {
			B.strafe = -1
		}
		if R() < 0.18+B.skill*0.15 {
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
	if b.wid == amr {
		side *= 0.2
	}
	ahead := 3.0
	if d > W.prefHi+25 {
		ahead = B.run
	}
	B.wantX, B.wantZ = -uz*B.strafe*side+ux*fwd*ahead, ux*B.strafe*side+uz*fwd*ahead
	if b.wid == shotgun && d > 8 {
		B.wantX, B.wantZ = ux*B.run-uz*B.strafe*1.4, uz*B.run+ux*B.strafe*1.4
	}
	B.moving = true
	b.crouch = 0
	if b.wid == amr && d > 50 {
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
	if b.wid == amr {
		need = 0.012
	}
	if B.react > 0 || B.cd > 0 || aimErr > need {
		return
	}
	if B.burstPause > 0 {
		B.burstPause -= dt
		return
	}
	if !r.arena.los(b.x, 1.4, b.z, t.x, t.y+1.2, t.z) && !r.arena.los(b.x, 1.4, b.z, t.x, t.y+1.6, t.z) {
		return
	}
	r.botFire(b, W)
	B.cd = 1 / W.rate * (0.9 + R()*0.25)
	switch b.wid {
	case ar:
		if B.burst++; B.burst >= 3+r.rnd.IntN(5) {
			B.burst, B.burstPause = 0, (0.18+R()*0.45*(1.2-B.skill))*r.diff.pause
		}
	case pistol:
		B.cd += 0.05 + (1-B.skill)*0.25
	}
}

func (r *room) botFire(b *ent, W *weapon) {
	B, R := &b.brain, r.rnd.Float64
	B.mag--
	ox, oy, oz := b.x, 1.38-b.crouch*0.4, b.z
	spread := W.spread * r.diff.spread * (1 + 2.4*(1-B.skill)) * (1 + min(1.5, b.speed/3.5)*1.3) * (1 + 1.6*math.Exp(-B.seenT*1.4))
	cp, sp := math.Cos(b.pitch), math.Sin(b.pitch)
	fx, fz := -math.Sin(B.aimYaw), -math.Cos(B.aimYaw)
	ends := make([]shotEnd, 0, 3)
	for range W.pellets {
		a, rad := R()*twoPi, spread*math.Sqrt(R())
		dx, dy, dz := fx*cp-fz*math.Cos(a)*rad, sp+math.Sin(a)*rad, fz*cp+fx*math.Cos(a)*rad
		l := math.Sqrt(dx*dx + dy*dy + dz*dz)
		dx, dy, dz = dx/l, dy/l, dz/l
		best := r.wallDist(ox, oy, oz, dx, dy, dz, 260)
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
	r.noise(b.x, b.z, 42, b)
}

func (r *room) wallDist(ox, oy, oz, dx, dy, dz, maxT float64) float64 {
	t := r.arena.ray(ox, oy, oz, dx, dy, dz, maxT)
	if dy < -1e-5 {
		t = min(t, -oy/dy)
	}
	return min(t, maxT)
}

var steerOffsets = [...]float64{0, 0.45, -0.45, 0.9, -0.9, 1.4, -1.4, 2.0, -2.0}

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
	x, z := r.arena.push(b.x+b.vx*dt, b.z+b.vz*dt, 0.38, 0.25, 1.7)
	b.x, b.z = r.keepInside(x, z)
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
	if B.stuckT += dt; B.stuckT > 0.9 {
		if B.moving && math.Hypot(B.wantX, B.wantZ) > 1 && math.Hypot(b.x-B.sx, b.z-B.sz) < 0.35 {
			B.steerOff, B.steerT = 1.2+r.rnd.Float64(), 0.6
			if r.rnd.Float64() < 0.5 {
				B.steerOff = -B.steerOff
			}
			if B.state == stRotate {
				B.goal = nil
			} else if B.state == stLoot && B.st > 8 {
				B.state, B.st = stRotate, 0
			}
		}
		B.sx, B.sz, B.stuckT = b.x, b.z, 0
	}
}

func (r *room) keepInside(x, z float64) (float64, float64) {
	if lim, d := r.arena.R-1.2, math.Hypot(x, z); d > lim {
		return x * lim / d, z * lim / d
	}
	return x, z
}
