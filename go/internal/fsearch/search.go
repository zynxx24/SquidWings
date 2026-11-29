// Package fsearch is the Go side of the file_search tool (tools/local_ops/local_ops_tool.py
// _file_search_sync): find lines matching a text or a regex in the files of a workspace.
//
// Same rules as Python: files over 2 MB and files with a NUL byte in their first 8 KB are
// skipped and counted, a line is read as UTF-8 with bad bytes replaced, a hit shows at most 400
// characters, and the search stops at max_files scanned files or max_hits hits. Files are visited
// in name order (Python visited them in directory order) and read in parallel, while hits are
// counted in that order, so the same limits cut the same way every time.
//
// The workspace path arrives already checked by Python (path_guard.resolve_workspace).
package fsearch

import (
	"bytes"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"unicode/utf8"
)

const (
	maxFileBytes = 2 * 1024 * 1024
	probeBytes   = 8192
	maxLineRunes = 400
	batchSize    = 256
	firstBatch   = 16 // grows to batchSize: early stops waste little, long searches stay parallel
)

// ErrUnsupported marks a regex only Python's re understands (look-around, back-references, \b with
// Unicode words, ...). The caller then runs the Python search instead.
var ErrUnsupported = errors.New("pattern needs Python's regex engine")

// Request mirrors file_search's arguments after Python clamped them.
type Request struct {
	Workspace     string `json:"workspace"`
	Pattern       string `json:"pattern"`
	Glob          string `json:"glob"`
	Regex         bool   `json:"regex"`
	CaseSensitive bool   `json:"case_sensitive"`
	MaxHits       int    `json:"max_hits"`
	MaxFiles      int    `json:"max_files"`
}

// Hit is one matching line.
type Hit struct {
	File string `json:"file"`
	Line int    `json:"line"`
	Text string `json:"text"`
}

// Result has the keys of the Python tool's answer.
type Result struct {
	OK            bool   `json:"ok"`
	Pattern       string `json:"pattern"`
	Regex         bool   `json:"regex"`
	CaseSensitive bool   `json:"case_sensitive"`
	ScannedFiles  int    `json:"scanned_files"`
	SkippedBinary int    `json:"skipped_binary"`
	SkippedLarge  int    `json:"skipped_large"`
	HitCount      int    `json:"hit_count"`
	Truncated     bool   `json:"truncated"`
	Hits          []Hit  `json:"hits"`
}

// Compile turns the Python pattern into a Go regexp, or ErrUnsupported when the meaning would change.
func Compile(pattern string, regex, caseSensitive bool) (*regexp.Regexp, error) {
	source := regexp.QuoteMeta(pattern)
	if regex {
		translated, ok := translate(pattern)
		if !ok {
			return nil, ErrUnsupported
		}
		source = translated
	}
	if !caseSensitive {
		source = "(?i)" + source
	}
	re, err := regexp.Compile(source)
	if err != nil {
		return nil, ErrUnsupported // Python decides whether it is valid at all, and says so in its own words
	}
	return re, nil
}

// translate maps a Python pattern to RE2 with the same meaning on one line that still ends in its
// "\n" (Python searched "text\n"): \w \d \s become Unicode classes, "$" matches at the end or before
// that final newline. Anything RE2 would read differently is unsupported: \b \B (ASCII-only in
// RE2), \A \Z, back-references, and the negated classes \W \D \S inside [...]. Look-around fails
// to compile in RE2 and is unsupported that way.
func translate(p string) (string, bool) {
	var b strings.Builder
	inClass := false
	for i := 0; i < len(p); i++ {
		c := p[i]
		switch {
		case c == '\\' && i+1 < len(p):
			i++
			e := p[i]
			switch {
			case e == 'w' && inClass:
				b.WriteString(`\p{L}\p{N}_`)
			case e == 'w':
				b.WriteString(`[\p{L}\p{N}_]`)
			case e == 'W' && !inClass:
				b.WriteString(`[^\p{L}\p{N}_]`)
			case e == 'd':
				b.WriteString(`\p{Nd}`)
			case e == 'D' && !inClass:
				b.WriteString(`\P{Nd}`)
			case e == 's' && inClass:
				b.WriteString(`\s\p{Z}\x{85}\x{1c}-\x{1f}`)
			case e == 's':
				b.WriteString(`[\s\p{Z}\x{85}\x{1c}-\x{1f}]`)
			case e == 'S' && !inClass:
				b.WriteString(`[^\s\p{Z}\x{85}\x{1c}-\x{1f}]`)
			case strings.IndexByte("WDSbBAZgnr", e) >= 0, e >= '1' && e <= '9':
				return "", false
			default:
				b.WriteByte('\\')
				b.WriteByte(e)
			}
		case c == '[' && !inClass:
			inClass = true
			b.WriteByte(c)
			// "[]" and "[^]" start a class whose first member is "]"
			if i+1 < len(p) && p[i+1] == '^' {
				b.WriteByte('^')
				i++
			}
			if i+1 < len(p) && p[i+1] == ']' {
				b.WriteString(`\]`)
				i++
			}
		case c == ']' && inClass:
			inClass = false
			b.WriteByte(c)
		case c == '$' && !inClass:
			b.WriteString(`(?:\n?\z)`)
		default:
			b.WriteByte(c)
		}
	}
	return b.String(), true
}

// Search runs one file_search. Files are listed while they are scanned, and listing stops as
// soon as the limits are reached, as Python's lazy rglob did.
func Search(req Request, re *regexp.Regexp) Result {
	res := Result{OK: true, Pattern: req.Pattern, Regex: req.Regex, CaseSensitive: req.CaseSensitive, Hits: []Hit{}}
	paths, stop := streamFiles(req.Workspace, req.Glob)
	defer stop()
	lit := literalOf(req)
	prefix := prefixOf(req, re)
	size := firstBatch
	batch := make([]string, 0, batchSize)
	for {
		batch = batch[:0]
		for path := range paths {
			batch = append(batch, path)
			if len(batch) == size {
				break
			}
		}
		if len(batch) == 0 {
			return finish(res, req)
		}
		size = min(size*2, batchSize)
		outcomes := scanBatch(batch, re, lit, prefix, req.MaxHits)
		for i, out := range outcomes {
			if res.ScannedFiles >= req.MaxFiles || len(res.Hits) >= req.MaxHits {
				return finish(res, req)
			}
			switch out.state {
			case stateGone:
				continue
			case stateLarge:
				res.SkippedLarge++
				continue
			case stateBinary:
				res.SkippedBinary++
				continue
			}
			res.ScannedFiles++
			rel := filepath.ToSlash(relPath(req.Workspace, batch[i]))
			for _, h := range out.hits {
				res.Hits = append(res.Hits, Hit{File: rel, Line: h.Line, Text: h.Text})
				if len(res.Hits) >= req.MaxHits {
					break
				}
			}
		}
	}
}

func finish(res Result, req Request) Result {
	res.HitCount = len(res.Hits)
	res.Truncated = len(res.Hits) >= req.MaxHits
	return res
}

func relPath(root, path string) string {
	rel, err := filepath.Rel(root, path)
	if err != nil {
		return path
	}
	return rel
}

// streamFiles is Path.rglob(glob or "*") keeping files, in name order: every folder, hidden ones
// too, without following links to folders; a link to a file counts as a file, as is_file() does.
// stop ends the walk early.
func streamFiles(root, glob string) (<-chan string, func()) {
	matcher := newGlob(glob)
	out := make(chan string, batchSize)
	done := make(chan struct{})
	go func() {
		defer close(out)
		_ = filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
			select {
			case <-done:
				return fs.SkipAll
			default:
			}
			if err != nil {
				if d != nil && d.IsDir() && path != root {
					return fs.SkipDir
				}
				return nil
			}
			if path == root || d.IsDir() {
				return nil
			}
			if d.Type()&fs.ModeSymlink != 0 {
				info, statErr := os.Stat(path)
				if statErr != nil || !info.Mode().IsRegular() {
					return nil
				}
			} else if !d.Type().IsRegular() {
				return nil
			}
			if matcher.match(filepath.ToSlash(relPath(root, path))) {
				select {
				case out <- path:
				case <-done:
					return fs.SkipAll
				}
			}
			return nil
		})
	}()
	var once sync.Once
	return out, func() {
		once.Do(func() { close(done) })
		for range out { // let the walker finish so it does not leak
		}
	}
}

type fileState int

const (
	stateText fileState = iota
	stateLarge
	stateBinary
	stateGone
)

type outcome struct {
	state fileState
	hits  []Hit
}

// literal is a plain-text search that needs no regex: case-sensitive, or ASCII without case.
type literal struct {
	needle []byte
	fold   bool // compare lowercased ASCII
}

func literalOf(req Request) *literal {
	if req.Regex || req.Pattern == "" {
		return nil
	}
	if req.CaseSensitive {
		return &literal{needle: []byte(req.Pattern)}
	}
	for i := 0; i < len(req.Pattern); i++ {
		if req.Pattern[i] >= utf8.RuneSelf {
			return nil // Unicode case folding: the regex (?i) does it the way Python's re does
		}
	}
	return &literal{needle: bytes.ToLower([]byte(req.Pattern)), fold: true}
}

// lowerASCII lowercases A-Z only, keeping every other byte (and so every byte offset) as it is.
func lowerASCII(b []byte) []byte {
	out := make([]byte, len(b))
	for i, c := range b {
		if c >= 'A' && c <= 'Z' {
			c += 'a' - 'A'
		}
		out[i] = c
	}
	return out
}

// prefixOf is the text every match of a case-sensitive regex starts with ("def " in "def \\w+"):
// a file without it cannot hold a hit, so the regex never runs on its lines.
func prefixOf(req Request, re *regexp.Regexp) []byte {
	if !req.Regex || !req.CaseSensitive || re == nil {
		return nil
	}
	prefix, _ := re.LiteralPrefix()
	return []byte(prefix)
}

func scanBatch(files []string, re *regexp.Regexp, lit *literal, prefix []byte, maxHits int) []outcome {
	out := make([]outcome, len(files))
	jobs := make(chan int)
	var wg sync.WaitGroup
	for w := 0; w < min(runtime.NumCPU(), len(files)); w++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := range jobs {
				out[i] = scanFile(files[i], re, lit, prefix, maxHits)
			}
		}()
	}
	for i := range files {
		jobs <- i
	}
	close(jobs)
	wg.Wait()
	return out
}

func scanFile(path string, re *regexp.Regexp, lit *literal, prefix []byte, maxHits int) outcome {
	info, err := os.Stat(path)
	if err != nil {
		return outcome{state: stateGone}
	}
	if info.Size() > maxFileBytes {
		return outcome{state: stateLarge}
	}
	data, err := os.ReadFile(path)
	if err != nil {
		// is_binary_file treats an unreadable file as binary.
		return outcome{state: stateBinary}
	}
	if bytes.IndexByte(data[:min(len(data), probeBytes)], 0) >= 0 {
		return outcome{state: stateBinary}
	}
	haystack := data
	if lit != nil {
		if lit.fold {
			haystack = lowerASCII(data)
		}
		if !bytes.Contains(haystack, lit.needle) {
			return outcome{state: stateText} // most files: one pass, no line work at all
		}
	} else if len(prefix) > 0 && !bytes.Contains(data, prefix) {
		return outcome{state: stateText}
	}
	var hits []Hit
	lineNo := 0
	for pos := 0; pos < len(data) && len(hits) < maxHits; {
		lineNo++
		end, next, terminated := lineEnd(data, pos)
		var matched bool
		if lit != nil {
			matched = bytes.Contains(haystack[pos:end], lit.needle)
		} else {
			subject := decodeReplace(data[pos:end])
			if terminated {
				subject += "\n" // Python matched the line with its newline still on it
			}
			matched = re.MatchString(subject)
		}
		if matched {
			hits = append(hits, Hit{Line: lineNo, Text: truncate(decodeReplace(data[pos:end]))})
		}
		pos = next
	}
	return outcome{state: stateText, hits: hits}
}

// lineEnd finds where the line at pos ends, as Python's universal newlines do ("\r\n", "\r" or
// "\n"): the end of its text, where the next line starts, and whether it had an ending at all.
func lineEnd(data []byte, pos int) (end, next int, terminated bool) {
	i := bytes.IndexAny(data[pos:], "\r\n")
	if i < 0 {
		return len(data), len(data), false
	}
	end = pos + i
	if data[end] == '\r' && end+1 < len(data) && data[end+1] == '\n' {
		return end, end + 2, true
	}
	return end, end + 1, true
}

// decodeReplace reads bytes as UTF-8 with each bad byte replaced by U+FFFD (errors="replace").
func decodeReplace(b []byte) string {
	if utf8.Valid(b) {
		return string(b)
	}
	var sb strings.Builder
	for len(b) > 0 {
		r, size := utf8.DecodeRune(b)
		if r == utf8.RuneError && size == 1 {
			sb.WriteRune('�')
		} else {
			sb.WriteRune(r)
		}
		b = b[size:]
	}
	return sb.String()
}

func truncate(s string) string {
	if utf8.RuneCountInString(s) <= maxLineRunes {
		return s
	}
	return string([]rune(s)[:maxLineRunes])
}

// glob is pathlib's rglob pattern: matched against the path's last segments, "**" spanning folders.
type glob struct {
	segments []*regexp.Regexp // nil entry = "**"
	all      bool
}

func newGlob(pattern string) glob {
	pattern = strings.Trim(filepath.ToSlash(pattern), "/")
	if pattern == "" || pattern == "*" || pattern == "**" || pattern == "**/*" {
		return glob{all: true}
	}
	var g glob
	for _, part := range strings.Split("**/"+pattern, "/") {
		if part == "**" {
			g.segments = append(g.segments, nil)
			continue
		}
		g.segments = append(g.segments, regexp.MustCompile("^"+fnmatch(part)+"$"))
	}
	return g
}

func (g glob) match(rel string) bool {
	if g.all {
		return true
	}
	return matchSegments(g.segments, strings.Split(rel, "/"))
}

func matchSegments(pattern []*regexp.Regexp, parts []string) bool {
	if len(pattern) == 0 {
		return len(parts) == 0
	}
	if pattern[0] == nil {
		for skip := 0; skip <= len(parts); skip++ {
			if matchSegments(pattern[1:], parts[skip:]) {
				return true
			}
		}
		return false
	}
	return len(parts) > 0 && pattern[0].MatchString(parts[0]) && matchSegments(pattern[1:], parts[1:])
}

// fnmatch translates one segment of a shell pattern the way Python's fnmatch does.
func fnmatch(seg string) string {
	var b strings.Builder
	for i := 0; i < len(seg); i++ {
		c := seg[i]
		switch c {
		case '*':
			b.WriteString(`.*`)
		case '?':
			b.WriteString(`.`)
		case '[':
			j := i + 1
			if j < len(seg) && seg[j] == '!' {
				j++
			}
			if j < len(seg) && seg[j] == ']' {
				j++
			}
			for j < len(seg) && seg[j] != ']' {
				j++
			}
			if j >= len(seg) {
				b.WriteString(`\[`)
				continue
			}
			class := strings.ReplaceAll(seg[i+1:j], `\`, `\\`)
			if strings.HasPrefix(class, "!") {
				class = "^" + class[1:]
			} else if strings.HasPrefix(class, "^") {
				class = `\` + class
			}
			b.WriteString("[" + class + "]")
			i = j
		default:
			b.WriteString(regexp.QuoteMeta(string(c)))
		}
	}
	return b.String()
}
