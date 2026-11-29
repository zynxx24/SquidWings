// Package webextract turns an HTML page into the readable Markdown the agent gets, the Go side of
// tools/web_search/web_reader.py extract_page (docs/GO_MIGRATION.md).
//
// Python ran four libraries for this: BeautifulSoup to parse, its own pass to drop page chrome,
// markdownify to write Markdown, and markdown-it (brain/utils/markdown_compact.py) to shrink it
// again. About 1.6 s for a 600 KB page. Here one walk over the parsed tree writes the compact form
// directly, with the same rules:
//
//   - title from <title>; published date from the same meta names, then <time datetime>;
//   - script, style, nav, footer, aside, forms and the like are dropped, and so is any element
//     whose class or id says nav, menu, sidebar, cookie, ads, share, comments...;
//   - the longest <article>/<main> (or [role=main]) is the body when it holds 500+ characters;
//   - links keep their text, images go, horizontal rules go;
//   - headings "# ", lists "- " and "N. " (nested by indent), quotes "> ", tables "|a|b|", code
//     fenced as written; one blank line between blocks, none after a heading.
package webextract

import (
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"

	"golang.org/x/net/html"
	"golang.org/x/net/html/atom"
)

// Page is what extract_page returns, minus the URL the caller already has.
type Page struct {
	Title     string `json:"title"`
	Text      string `json:"text"`
	Published string `json:"published"`
}

const thinTextChars = 500

var boilerplateTags = map[string]bool{
	"script": true, "style": true, "noscript": true, "svg": true, "canvas": true, "iframe": true, "nav": true,
	"footer": true, "aside": true, "form": true, "button": true, "header": true, "template": true, "dialog": true,
}

var boilerplateRE = regexp.MustCompile(`(?i)(^|[-_ ])(nav|navbar|menu|sidebar|footer|cookie|consent|banner|advert|ads?|promo|related|` +
	`share|social|subscribe|newsletter|breadcrumbs?|comments?|popup|modal)($|[-_ ])`)

var dateMeta = []string{
	"article:published_time", "article:modified_time", "og:updated_time", "datePublished",
	"date", "pubdate", "publish-date", "dc.date", "parsely-pub-date",
}

// blockTags start and end a paragraph of their own (markdownify writes them with blank lines around).
var blockTags = map[string]bool{
	"p": true, "div": true, "section": true, "article": true, "main": true, "figure": true, "figcaption": true,
	"address": true, "dl": true, "dt": true, "dd": true, "details": true, "summary": true, "center": true,
	"fieldset": true, "body": true, "html": true, "hgroup": true, "caption": true,
}

// Extract reads one HTML document.
func Extract(markup string) Page {
	doc, err := html.Parse(strings.NewReader(markup))
	if err != nil {
		return Page{Text: strings.TrimSpace(markup)}
	}
	page := Page{Title: truncateRunes(titleOf(doc), 200), Published: truncateRunes(publishedOf(doc), 40)}
	dropBoilerplate(doc)
	body := mainContent(doc)
	w := &writer{}
	w.blocks(body)
	w.flushParagraph()
	page.Text = strings.TrimSpace(strings.Join(w.lines, "\n"))
	return page
}

func truncateRunes(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	r := []rune(s)
	return string(r[:n])
}

func attr(n *html.Node, key string) (string, bool) {
	for _, a := range n.Attr {
		if a.Key == key {
			return a.Val, true
		}
	}
	return "", false
}

func find(n *html.Node, match func(*html.Node) bool) *html.Node {
	if n.Type == html.ElementNode && match(n) {
		return n
	}
	for c := n.FirstChild; c != nil; c = c.NextSibling {
		if found := find(c, match); found != nil {
			return found
		}
	}
	return nil
}

// titleOf is get_text(" ", strip=True) of the first <title>: each string stripped, joined by a space.
func titleOf(doc *html.Node) string {
	t := find(doc, func(n *html.Node) bool { return n.DataAtom == atom.Title })
	if t == nil {
		return ""
	}
	var parts []string
	for c := t.FirstChild; c != nil; c = c.NextSibling {
		if c.Type == html.TextNode {
			if s := strings.TrimSpace(c.Data); s != "" {
				parts = append(parts, s)
			}
		}
	}
	return strings.Join(parts, " ")
}

func publishedOf(doc *html.Node) string {
	for _, name := range dateMeta {
		for _, key := range []string{"property", "name"} {
			tag := find(doc, func(n *html.Node) bool {
				v, ok := attr(n, key)
				return n.DataAtom == atom.Meta && ok && v == name
			})
			if tag != nil {
				if content, _ := attr(tag, "content"); content != "" {
					return content
				}
				break // bs4: the property match is taken even when empty; then the name match is not tried
			}
		}
	}
	stamp := find(doc, func(n *html.Node) bool {
		_, ok := attr(n, "datetime")
		return n.DataAtom == atom.Time && ok
	})
	if stamp != nil {
		v, _ := attr(stamp, "datetime")
		return v
	}
	return ""
}

// dropBoilerplate removes page chrome: the tags first, then elements whose class or id names it.
func dropBoilerplate(doc *html.Node) {
	var byTag func(n *html.Node)
	byTag = func(n *html.Node) {
		for c := n.FirstChild; c != nil; {
			next := c.NextSibling
			if c.Type == html.ElementNode && boilerplateTags[c.Data] {
				n.RemoveChild(c)
			} else {
				byTag(c)
			}
			c = next
		}
	}
	byTag(doc)
	var byMark func(n *html.Node)
	byMark = func(n *html.Node) {
		for c := n.FirstChild; c != nil; {
			next := c.NextSibling
			if c.Type == html.ElementNode && isChrome(c) {
				n.RemoveChild(c)
			} else {
				byMark(c)
			}
			c = next
		}
	}
	byMark(doc)
}

func isChrome(n *html.Node) bool {
	switch n.Data {
	case "html", "body", "main", "article":
		return false
	}
	class, _ := attr(n, "class")
	id, _ := attr(n, "id")
	marks := strings.Join(append(strings.Fields(class), id), " ")
	return strings.TrimSpace(marks) != "" && boilerplateRE.MatchString(marks)
}

// strippedLen is len(get_text(strip=True)): every string stripped and joined without a separator.
func strippedLen(n *html.Node) int {
	total := 0
	var walk func(*html.Node)
	walk = func(x *html.Node) {
		if x.Type == html.TextNode {
			total += utf8.RuneCountInString(strings.TrimSpace(x.Data))
		}
		for c := x.FirstChild; c != nil; c = c.NextSibling {
			walk(c)
		}
	}
	walk(n)
	return total
}

func mainContent(doc *html.Node) *html.Node {
	var candidates []*html.Node
	var walk func(*html.Node)
	walk = func(n *html.Node) {
		if n.Type == html.ElementNode && (n.DataAtom == atom.Article || n.DataAtom == atom.Main) {
			candidates = append(candidates, n)
		}
		for c := n.FirstChild; c != nil; c = c.NextSibling {
			walk(c)
		}
	}
	walk(doc)
	if len(candidates) == 0 {
		var roles func(*html.Node)
		roles = func(n *html.Node) {
			if v, ok := attr(n, "role"); n.Type == html.ElementNode && ok && v == "main" {
				candidates = append(candidates, n)
			}
			for c := n.FirstChild; c != nil; c = c.NextSibling {
				roles(c)
			}
		}
		roles(doc)
	}
	var best *html.Node
	bestLen := -1
	for _, c := range candidates {
		if l := strippedLen(c); l > bestLen {
			best, bestLen = c, l
		}
	}
	if best != nil && bestLen >= thinTextChars {
		return best
	}
	if body := find(doc, func(n *html.Node) bool { return n.DataAtom == atom.Body }); body != nil {
		return body
	}
	return doc
}

// writer keeps the lines and the prefix stack of brain/utils/markdown_compact.py _render.
type writer struct {
	lines     []string
	prefixes  []string
	pending   []string // list markers waiting for their item's first line
	itemDepth int      // open list items: their paragraphs are tight (no blank line after them)
	inline    strings.Builder
}

func (w *writer) emit(text string) {
	prefix := strings.Join(w.prefixes, "")
	if len(w.pending) > 0 {
		marker := w.pending[len(w.pending)-1]
		w.pending = w.pending[:len(w.pending)-1]
		prefix = strings.Join(w.prefixes[:len(w.prefixes)-1], "") + marker
	}
	w.lines = append(w.lines, prefix+text)
}

func (w *writer) blank() {
	if len(w.lines) > 0 && w.lines[len(w.lines)-1] != "" {
		w.lines = append(w.lines, "")
	}
}

// flushParagraph writes the text gathered since the last block, if any, as one paragraph.
func (w *writer) flushParagraph() {
	text := strings.TrimSpace(w.inline.String())
	w.inline.Reset()
	if text == "" {
		return
	}
	w.emit(text)
	if w.itemDepth == 0 {
		w.blank()
	}
}

// blocks walks block-level content. Inline content collects into w.inline until a block starts.
func (w *writer) blocks(n *html.Node) {
	for c := n.FirstChild; c != nil; c = c.NextSibling {
		w.node(c)
	}
}

func (w *writer) node(n *html.Node) {
	switch n.Type {
	case html.TextNode:
		w.inline.WriteString(collapse(n.Data))
		return
	case html.ElementNode:
	default:
		return
	}
	switch n.DataAtom {
	case atom.H1, atom.H2, atom.H3, atom.H4, atom.H5, atom.H6:
		w.flushParagraph()
		level, _ := strconv.Atoi(n.Data[1:])
		if text := strings.TrimSpace(inlineText(n)); text != "" {
			w.blank()
			w.emit(strings.Repeat("#", level) + " " + text)
		}
	case atom.Ul, atom.Ol:
		w.flushParagraph()
		w.list(n)
	case atom.Blockquote:
		w.flushParagraph()
		w.prefixes = append(w.prefixes, "> ")
		w.blocks(n)
		w.flushParagraph()
		w.prefixes = w.prefixes[:len(w.prefixes)-1]
	case atom.Pre:
		w.flushParagraph()
		w.emit("```")
		code := strings.TrimRight(rawText(n), "\n")
		prefix := strings.Join(w.prefixes, "")
		for _, line := range strings.Split(code, "\n") {
			w.lines = append(w.lines, prefix+line)
		}
		w.lines = append(w.lines, prefix+"```")
		w.blank()
	case atom.Table:
		w.flushParagraph()
		w.table(n)
	case atom.Hr, atom.Img:
		// dropped, as markdown_compact does
	case atom.Br:
		w.inline.WriteString(" ")
	default:
		if blockTags[n.Data] {
			w.flushParagraph()
			w.blocks(n)
			w.flushParagraph()
			return
		}
		w.inline.WriteString(inlineOf(n))
	}
}

func (w *writer) list(n *html.Node) {
	number := -1
	if n.DataAtom == atom.Ol {
		number = 1
		if v, ok := attr(n, "start"); ok {
			if s, err := strconv.Atoi(strings.TrimSpace(v)); err == nil {
				number = s
			}
		}
	}
	for li := n.FirstChild; li != nil; li = li.NextSibling {
		if li.Type != html.ElementNode || li.DataAtom != atom.Li {
			continue
		}
		marker := "- "
		if number >= 0 {
			marker = strconv.Itoa(number) + ". "
			number++
		}
		w.pending = append(w.pending, marker)
		w.prefixes = append(w.prefixes, strings.Repeat(" ", len(marker)))
		w.itemDepth++
		w.blocks(li)
		w.flushParagraph()
		w.itemDepth--
		w.prefixes = w.prefixes[:len(w.prefixes)-1]
		if len(w.pending) > 0 {
			w.pending = w.pending[:len(w.pending)-1] // an empty item writes nothing, as in markdown_compact
		}
	}
	if w.itemDepth == 0 {
		w.blank()
	}
}

func (w *writer) table(n *html.Node) {
	var rows [][]string
	var walk func(*html.Node)
	walk = func(x *html.Node) {
		if x.Type == html.ElementNode && x.DataAtom == atom.Tr {
			var cells []string
			for c := x.FirstChild; c != nil; c = c.NextSibling {
				if c.Type == html.ElementNode && (c.DataAtom == atom.Td || c.DataAtom == atom.Th) {
					cells = append(cells, strings.TrimSpace(inlineText(c)))
				}
			}
			rows = append(rows, cells)
			return
		}
		for c := x.FirstChild; c != nil; c = c.NextSibling {
			walk(c)
		}
	}
	walk(n)
	for i, cells := range rows {
		w.emit("|" + strings.Join(cells, "|") + "|")
		if i == 0 {
			w.emit("|" + strings.Repeat("-|", len(cells)))
		}
	}
	if len(rows) > 0 {
		w.blank()
	}
}

// collapse is markdownify's whitespace rule for text outside <pre>: runs of ASCII whitespace become one space.
func collapse(s string) string {
	var b strings.Builder
	space := false
	for _, r := range s {
		if r == ' ' || r == '\t' || r == '\n' || r == '\r' || r == '\f' {
			if !space {
				b.WriteByte(' ')
				space = true
			}
			continue
		}
		space = false
		b.WriteRune(r)
	}
	return b.String()
}

// inlineText is the inline Markdown of an element's content, blocks inside it flattened to spaces.
func inlineText(n *html.Node) string {
	var b strings.Builder
	for c := n.FirstChild; c != nil; c = c.NextSibling {
		switch {
		case c.Type == html.TextNode:
			b.WriteString(collapse(c.Data))
		case c.Type == html.ElementNode && (blockTags[c.Data] || c.DataAtom == atom.Br):
			b.WriteString(" " + inlineText(c) + " ")
		case c.Type == html.ElementNode:
			b.WriteString(inlineOf(c))
		}
	}
	return collapse(b.String())
}

// inlineOf writes one inline element: emphasis keeps its markers, links keep their text, images go.
func inlineOf(n *html.Node) string {
	switch n.DataAtom {
	case atom.Img, atom.Hr:
		return ""
	case atom.Br:
		return " "
	case atom.Code, atom.Kbd, atom.Samp, atom.Tt:
		text := rawText(n)
		if strings.TrimSpace(text) == "" {
			return text
		}
		return "`" + collapse(text) + "`"
	}
	inner := inlineText(n)
	marker := ""
	switch n.DataAtom {
	case atom.Strong, atom.B:
		marker = "**"
	case atom.Em, atom.I:
		marker = "*"
	case atom.Del, atom.S, atom.Strike:
		marker = "~~"
	}
	if marker == "" {
		return inner
	}
	trimmed := strings.TrimSpace(inner)
	if trimmed == "" {
		return inner
	}
	lead := inner[:len(inner)-len(strings.TrimLeft(inner, " "))]
	tail := inner[len(strings.TrimRight(inner, " ")):]
	return lead + marker + trimmed + marker + tail
}

// rawText is every string under n as written (for <pre> and <code>).
func rawText(n *html.Node) string {
	var b strings.Builder
	var walk func(*html.Node)
	walk = func(x *html.Node) {
		if x.Type == html.TextNode {
			b.WriteString(x.Data)
		}
		if x.Type == html.ElementNode && x.DataAtom == atom.Br {
			b.WriteString("\n")
		}
		for c := x.FirstChild; c != nil; c = c.NextSibling {
			walk(c)
		}
	}
	walk(n)
	return b.String()
}
