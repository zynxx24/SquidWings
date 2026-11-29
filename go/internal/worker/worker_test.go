package worker

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
)

func serve(t *testing.T, lines ...string) map[int64]response {
	t.Helper()
	var out bytes.Buffer
	if err := Serve(strings.NewReader(strings.Join(lines, "\n")+"\n"), &out); err != nil {
		t.Fatal(err)
	}
	answers := map[int64]response{}
	for _, line := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		var r response
		if err := json.Unmarshal([]byte(line), &r); err != nil {
			t.Fatalf("bad answer %q: %v", line, err)
		}
		answers[r.ID] = r
	}
	return answers
}

func TestAnswersEachRequestById(t *testing.T) {
	dir := t.TempDir()
	search, _ := json.Marshal(map[string]any{"id": 3, "op": "search", "args": map[string]any{
		"workspace": dir, "pattern": "x", "max_hits": 5, "max_files": 5}})
	got := serve(t,
		`{"id":1,"op":"hello"}`,
		`{"id":2,"op":"extract","args":{"html":"<title>T</title><p>Halo</p>"}}`,
		string(search),
		`{"id":4,"op":"search","args":{"workspace":"/","pattern":"\\bx","regex":true,"max_hits":1,"max_files":1}}`,
		`{"id":5,"op":"nope"}`,
		`not json`,
	)
	if !got[1].OK || got[1].Result.(map[string]any)["protocol"].(float64) != Protocol {
		t.Errorf("hello: %+v", got[1])
	}
	if !got[2].OK || got[2].Result.(map[string]any)["text"] != "Halo" {
		t.Errorf("extract: %+v", got[2])
	}
	if !got[3].OK || got[3].Result.(map[string]any)["hit_count"].(float64) != 0 {
		t.Errorf("search: %+v", got[3])
	}
	if got[4].OK || !got[4].Unsupported {
		t.Errorf("a Python-only regex must say unsupported: %+v", got[4])
	}
	if got[5].OK || !got[5].Unsupported || got[-1].OK {
		t.Errorf("unknown op / bad JSON: %+v %+v", got[5], got[-1])
	}
}
