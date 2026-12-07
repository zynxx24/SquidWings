package mabar

import (
	"encoding/json"
	"math"
	"os"
	"testing"
)

type goldenMap struct {
	Kind                            string
	Seed, Sum                       uint32
	Solids, Buildings, Trees, LootN int
	Loot                            [][2]float64
	Rays                            [][7]float64
	Boxes                           [][5]float64
}

func golden(t *testing.T) (g struct {
	Maps   []goldenMap
	Bodies [][9]float64
	Dmg    [][4]float64
}) {
	t.Helper()
	raw, err := os.ReadFile("testdata/golden.json")
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, &g); err != nil {
		t.Fatal(err)
	}
	return g
}

// The browser and the server must stand on the same map: same walls, same loot spots, same answers.
func TestMapMatchesBrowser(t *testing.T) {
	for _, m := range golden(t).Maps {
		a := newArena(m.Seed, m.Kind)
		if len(a.solids) != m.Solids || len(a.buildings) != m.Buildings || len(a.trees) != m.Trees || len(a.loot) != m.LootN {
			t.Fatalf("%s %d: solids %d/%d buildings %d/%d trees %d/%d loot %d/%d", m.Kind, m.Seed, len(a.solids), m.Solids, len(a.buildings), m.Buildings, len(a.trees), m.Trees, len(a.loot), m.LootN)
		}
		if sum := a.checksum(); sum != m.Sum {
			t.Errorf("%s %d: checksum %d, browser has %d", m.Kind, m.Seed, sum, m.Sum)
		}
		for i, p := range m.Loot {
			if a.loot[i].x != p[0] || a.loot[i].z != p[1] {
				t.Fatalf("%s %d: loot %d at %v, browser %v", m.Kind, m.Seed, i, a.loot[i], p)
			}
		}
		for i, r := range m.Rays {
			got := a.ray(r[0], r[1], r[2], r[3], r[4], r[5], 400)
			if math.IsInf(got, 1) {
				got = -1
			}
			if math.Abs(got-r[6]) > 1e-9 {
				t.Errorf("%s %d: ray %d = %v, browser %v", m.Kind, m.Seed, i, got, r[6])
			}
		}
		for i, b := range m.Boxes {
			if got := a.blockedAt(b[0], b[1], 0.45, b[2], b[2]+1.5); got != (b[3] == 1) {
				t.Errorf("%s %d: blocked %d = %v", m.Kind, m.Seed, i, got)
			}
			if got := a.floorAt(b[0], b[1], 0.3, b[2]); got != b[4] {
				t.Errorf("%s %d: floor %d = %v, browser %v", m.Kind, m.Seed, i, got, b[4])
			}
		}
	}
}

func TestBodyAndDamageMatchBrowser(t *testing.T) {
	g := golden(t)
	for i, b := range g.Bodies {
		dist, head, ok := hitBody(b[0], b[1], b[2], b[3], bodyScale, 0, 1.6, 0, b[4], b[5], b[6])
		if !ok {
			dist = -1
		}
		if math.Abs(dist-b[7]) > 1e-9 || head != (b[8] == 1) {
			t.Errorf("body %d = %v %v, browser %v", i, dist, head, b[7:])
		}
	}
	for _, d := range g.Dmg {
		if body, head := damageAt(int(d[0]), d[1], false), damageAt(int(d[0]), d[1], true); math.Abs(body-d[2]) > 1e-9 || math.Abs(head-d[3]) > 1e-9 {
			t.Errorf("damage %v = %v %v", d, body, head)
		}
	}
}

func BenchmarkMap(b *testing.B) {
	for b.Loop() {
		newArena(1000, "br")
	}
}
