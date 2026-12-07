package mabar

import (
	"net/http/httptest"
	"strconv"
	"testing"

	"github.com/coder/websocket"
)

func visitor(t *testing.T, url string) *websocket.Conn {
	t.Helper()
	c, _, err := dial(t, url, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.CloseNow() })
	return c
}

func count(room map[string]any) (humans, total int) {
	for _, e := range room["ents"].([]any) {
		total++
		if e.(map[string]any)["h"] == true {
			humans++
		}
	}
	return humans, total
}

// listed waits until the list of rooms looks as asked.
func listed(t *testing.T, c *websocket.Conn, ok func([]any) bool) []any {
	t.Helper()
	for range 20 {
		if rooms := wait(t, c, "on")["rooms"].([]any); ok(rooms) {
			return rooms
		}
	}
	t.Fatal("the list of rooms never looked right")
	return nil
}

func TestRoomOfAnySizeIsFilledWithBots(t *testing.T) {
	srv := httptest.NewServer(NewHub())
	defer srv.Close()
	a, b, c := visitor(t, srv.URL), visitor(t, srv.URL), visitor(t, srv.URL)
	write(t, a, `{"t":"join","mode":"dm","name":"Ayu","make":true,"size":2}`)
	if h, n := count(wait(t, a, "room")); h != 1 || n != 2 {
		t.Fatalf("room for 2: %d people of %d", h, n)
	}
	rooms := listed(t, b, func(r []any) bool { return len(r) == 1 })
	r := rooms[0].(map[string]any)
	if r["owner"] != "Ayu" || r["size"].(float64) != 2 || r["max"].(float64) != 2 {
		t.Fatalf("listed as %v", r)
	}
	id := strconv.Itoa(int(r["id"].(float64)))
	write(t, b, `{"t":"join","mode":"dm","name":"Budi","room":`+id+`}`)
	if h, n := count(wait(t, b, "room")); h != 2 || n != 2 {
		t.Fatalf("second person: %d people of %d", h, n)
	}
	write(t, c, `{"t":"join","mode":"dm","name":"Citra","room":`+id+`}`)
	if no := wait(t, c, "no"); no["why"] != "taken" {
		t.Fatalf("a full room answered %v", no)
	}
}

func TestRoomThatIsGoneAndSizesOutOfRange(t *testing.T) {
	srv := httptest.NewServer(NewHub())
	defer srv.Close()
	a := visitor(t, srv.URL)
	write(t, a, `{"t":"join","mode":"dm","room":77}`)
	if no := wait(t, a, "no"); no["why"] != "gone" {
		t.Fatalf("a missing room answered %v", no)
	}
	for size, want := range map[string]int{"-5": 2, "1": 2, "9": 9, "9999": dmPlayers} {
		c := visitor(t, srv.URL)
		write(t, c, `{"t":"join","mode":"dm","make":true,"size":`+size+`}`)
		_, n := count(wait(t, c, "room"))
		if size == "-5" {
			want = dmPlayers // not a size: the usual room
		}
		if n != want {
			t.Errorf("size %s gave %d players, want %d", size, n, want)
		}
	}
}

func TestPeopleAreEnemiesUnlessTheRoomSaysSquad(t *testing.T) {
	for _, squad := range []bool{false, true} {
		r := newRoom(NewHub(), 1, "br", daySeedFor("br"), rules{diff: 1, target: 50, size: 12, squad: squad})
		r.setup()
		a, b := newPlayer(t, r.hub), newPlayer(t, r.hub)
		ea, eb := r.enter(a, "Ayu"), r.enter(b, "Budi")
		r.startBR()
		if (ea.team == eb.team) != squad || len(r.ents) != 12 || r.bots() != 10 {
			t.Errorf("squad %v: teams %d and %d, %d players, %d bots", squad, ea.team, eb.team, len(r.ents), r.bots())
		}
	}
}

func TestGroupThatPlaysAgainStaysTogether(t *testing.T) {
	srv := httptest.NewServer(NewHub())
	defer srv.Close()
	a, b, c := visitor(t, srv.URL), visitor(t, srv.URL), visitor(t, srv.URL)
	write(t, c, `{"t":"join","mode":"dm","name":"Citra"}`) // somebody else in the usual room
	wait(t, c, "room")
	write(t, a, `{"t":"join","mode":"dm","name":"Ayu","size":6}`)
	wait(t, a, "room")
	write(t, b, `{"t":"join","mode":"dm","name":"Budi","size":6}`)
	if h, n := count(wait(t, b, "room")); h != 2 || n != 6 {
		t.Fatalf("second round: %d people of %d", h, n)
	}
}
