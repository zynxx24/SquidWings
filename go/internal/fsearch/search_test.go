package fsearch

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func tree(t *testing.T, files map[string]string) string {
	t.Helper()
	root := t.TempDir()
	for name, body := range files {
		path := filepath.Join(root, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return root
}

func run(t *testing.T, root, pattern, glob string, regex, cs bool, maxHits, maxFiles int) Result {
	t.Helper()
	re, err := Compile(pattern, regex, cs)
	if err != nil {
		t.Fatalf("compile %q: %v", pattern, err)
	}
	return Search(Request{Workspace: root, Pattern: pattern, Glob: glob, Regex: regex, CaseSensitive: cs, MaxHits: maxHits, MaxFiles: maxFiles}, re)
}

func TestCountsSkipsAndLines(t *testing.T) {
	root := tree(t, map[string]string{
		"a.py":       "import os\nTODO: satu\r\nx = 1\rtodo dua",
		"b/c.md":     "tidak ada\n",
		"bin.dat":    "TODO\x00binary",
		".hidden/h":  "TODO tersembunyi\n",
		"big.txt":    strings.Repeat("TODO\n", 0),
		"utf8.txt":   "caf\xe9 TODO\n",
		"deep/x/y.z": "TODO " + strings.Repeat("x", 500) + "\n",
	})
	if err := os.WriteFile(filepath.Join(root, "huge.txt"), make([]byte, maxFileBytes+1), 0o644); err != nil {
		t.Fatal(err)
	}
	res := run(t, root, "todo", "", false, false, 100, 100)
	if res.SkippedBinary != 1 || res.SkippedLarge != 1 {
		t.Errorf("skips: binary %d large %d", res.SkippedBinary, res.SkippedLarge)
	}
	got := map[string][]int{}
	for _, h := range res.Hits {
		got[h.File] = append(got[h.File], h.Line)
	}
	if want := []int{2, 4}; !equal(got["a.py"], want) {
		t.Errorf("a.py lines %v, want %v (\\r\\n, \\r and \\n all end a line)", got["a.py"], want)
	}
	if len(got[".hidden/h"]) != 1 {
		t.Error("hidden folders are searched, as rglob does")
	}
	for _, h := range res.Hits {
		if h.File == "utf8.txt" && h.Text != "caf� TODO" {
			t.Errorf("bad bytes become U+FFFD: %q", h.Text)
		}
		if h.File == "deep/x/y.z" && len([]rune(h.Text)) != maxLineRunes {
			t.Errorf("hit text is cut at %d characters, got %d", maxLineRunes, len([]rune(h.Text)))
		}
	}
}

func TestLimitsAndGlob(t *testing.T) {
	files := map[string]string{}
	for _, n := range []string{"a", "b", "c", "d"} {
		files["src/"+n+".py"] = "hit\nhit\n"
		files["docs/"+n+".md"] = "hit\n"
	}
	root := tree(t, files)
	if res := run(t, root, "hit", "*.py", false, true, 100, 100); res.HitCount != 8 || res.ScannedFiles != 4 {
		t.Errorf("glob *.py: %d hits in %d files", res.HitCount, res.ScannedFiles)
	}
	if res := run(t, root, "hit", "src/*.py", false, true, 100, 100); res.HitCount != 8 {
		t.Errorf("glob src/*.py: %d hits", res.HitCount)
	}
	res := run(t, root, "hit", "", false, true, 3, 100)
	if res.HitCount != 3 || !res.Truncated || res.Hits[0].File != "docs/a.md" {
		t.Errorf("max_hits: %+v", res)
	}
	if res := run(t, root, "hit", "", false, true, 100, 2); res.ScannedFiles != 2 || res.Truncated {
		t.Errorf("max_files: %+v", res)
	}
}

// Python searched each line with its "\n" still on it, so "$", "\s" and "[^x]" see that newline.
func TestRegexMeansWhatPythonsMeans(t *testing.T) {
	root := tree(t, map[string]string{"f.txt": "abc\nkata akhir \nnaïve word\n123-45\nlast"})
	cases := []struct {
		pattern string
		lines   []int
	}{
		{`c$`, []int{1}},
		{`\s$`, []int{1, 2, 3, 4}}, // the newline itself is whitespace; "last" has none
		{`t$`, []int{5}},
		{`^\w+ve`, []int{3}}, // \w is Unicode: "naïve"
		{`\d{3}-\d{2}`, []int{4}},
		{`[^a-z]$`, []int{1, 2, 3, 4}},
	}
	for _, c := range cases {
		res := run(t, root, c.pattern, "", true, true, 100, 100)
		var lines []int
		for _, h := range res.Hits {
			lines = append(lines, h.Line)
		}
		if !equal(lines, c.lines) {
			t.Errorf("%q: lines %v, want %v", c.pattern, lines, c.lines)
		}
	}
}

func TestPatternsOnlyPythonReadsTheSameWayAreUnsupported(t *testing.T) {
	for _, p := range []string{`\bword\b`, `(?=x)y`, `(a)\1`, `\Aabc`, `[\W]`, `(unclosed`} {
		if _, err := Compile(p, true, false); err != ErrUnsupported {
			t.Errorf("%q should go to Python, got %v", p, err)
		}
	}
	if _, err := Compile(`a.b(c)*`, true, false); err != nil {
		t.Errorf("plain regex: %v", err)
	}
	if _, err := Compile(`[(\b`, false, false); err != nil {
		t.Errorf("a literal search never needs Python: %v", err)
	}
}

func equal(a, b []int) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}
