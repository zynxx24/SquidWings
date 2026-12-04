//! markdown-it-py's block parser (`parser_block.py`, `rules_block/*`), rule by rule.

use super::common::{is_str_space, md_trim, normalize_reference};
use super::{Attr, Env, MAX_NESTING, Reference, Token, url};
use crate::pyre;
use std::collections::HashMap;
use std::sync::OnceLock;

#[derive(Clone, Copy, PartialEq)]
enum Rule {
    Table,
    Code,
    Fence,
    Blockquote,
    Hr,
    List,
    Reference,
    HtmlBlock,
    Heading,
    LHeading,
    Paragraph,
}

use Rule::*;

const ALL: [Rule; 11] = [Table, Code, Fence, Blockquote, Hr, List, Reference, HtmlBlock, Heading, LHeading, Paragraph];
/// The rules that end a paragraph, and a reference's continuation lines.
const PARAGRAPH: [Rule; 7] = [Table, Fence, Blockquote, Hr, List, HtmlBlock, Heading];
const BLOCKQUOTE: [Rule; 6] = [Fence, Blockquote, Hr, List, HtmlBlock, Heading];
const LIST: [Rule; 3] = [Fence, Blockquote, Hr];

#[derive(Clone, Copy, PartialEq)]
enum Parent {
    Root,
    Paragraph,
    Blockquote,
    List,
    Table,
    Reference,
}

struct State<'a> {
    src: &'a [char],
    html: bool,
    env: &'a mut Env,
    tokens: Vec<Token>,
    b_marks: Vec<usize>,
    e_marks: Vec<usize>,
    t_shift: Vec<usize>,
    s_count: Vec<i64>,
    bs_count: Vec<i64>,
    blk_indent: i64,
    line: usize,
    line_max: usize,
    tight: bool,
    list_indent: i64,
    parent: Parent,
    level: i64,
}

pub(super) fn parse(src: &[char], html: bool, env: &mut Env) -> Vec<Token> {
    let mut state = State {
        src,
        html,
        env,
        tokens: Vec::new(),
        b_marks: Vec::new(),
        e_marks: Vec::new(),
        t_shift: Vec::new(),
        s_count: Vec::new(),
        bs_count: Vec::new(),
        blk_indent: 0,
        line: 0,
        line_max: 0,
        tight: false,
        list_indent: -1,
        parent: Parent::Root,
        level: 0,
    };
    let length = src.len();
    let mut start = 0;
    while start < length {
        let end = src[start..].iter().position(|&c| c == '\n').map_or(length, |i| start + i);
        let (mut indent, mut offset) = (0usize, 0i64);
        let mut pos = start;
        while pos < end {
            let c = src[pos];
            if !is_str_space(c) {
                break;
            }
            indent += 1;
            if c == '\t' {
                offset += 4 - offset % 4;
            } else {
                offset += 1;
            }
            pos += 1;
        }
        if pos == end && end == length {
            break;
        }
        state.b_marks.push(start);
        state.e_marks.push(end);
        state.t_shift.push(indent);
        state.s_count.push(offset);
        state.bs_count.push(0);
        start = if end < length { end + 1 } else { length };
    }
    state.b_marks.push(length);
    state.e_marks.push(length);
    state.t_shift.push(0);
    state.s_count.push(0);
    state.bs_count.push(0);
    state.line_max = state.b_marks.len() - 1;
    let line_max = state.line_max;
    state.tokenize(state.line, line_max);
    state.tokens
}

fn chars_text(chars: &[char]) -> String {
    chars.iter().collect()
}

fn heading_tag(level: usize) -> &'static str {
    ["h1", "h2", "h3", "h4", "h5", "h6"][level - 1]
}

/// `HTML_OPEN_CLOSE_TAG_STR + "\\s*$"` (html_block's last sequence), in Python's `re`.
fn open_close_tag_line() -> &'static pyre::Regex {
    static RE: OnceLock<pyre::Regex> = OnceLock::new();
    RE.get_or_init(|| {
        let attr_name = "[a-zA-Z_:][a-zA-Z0-9:._-]*";
        let attr_value = "(?:[^\"'=<>`\\x00-\\x20]+|'[^']*'|\"[^\"]*\")";
        let attribute = format!("(?:\\s+{attr_name}(?:\\s*=\\s*{attr_value})?)");
        let open_tag = format!("<[A-Za-z][A-Za-z0-9\\-]*{attribute}*\\s*\\/?>");
        let close_tag = "<\\/[A-Za-z][A-Za-z0-9\\-]*\\s*>";
        pyre::Regex::new(&format!("^(?:{open_tag}|{close_tag})\\s*$"), 0).expect("html_block pattern")
    })
}

const BLOCK_NAMES: [&str; 62] = [
    "address",
    "article",
    "aside",
    "base",
    "basefont",
    "blockquote",
    "body",
    "caption",
    "center",
    "col",
    "colgroup",
    "dd",
    "details",
    "dialog",
    "dir",
    "div",
    "dl",
    "dt",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "frame",
    "frameset",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "head",
    "header",
    "hr",
    "html",
    "iframe",
    "legend",
    "li",
    "link",
    "main",
    "menu",
    "menuitem",
    "nav",
    "noframes",
    "ol",
    "optgroup",
    "option",
    "p",
    "param",
    "search",
    "section",
    "summary",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "title",
    "tr",
    "track",
    "ul",
];

/// `text` starts with `name`, ASCII letters compared without case (`(?a:...)` with IGNORECASE).
fn starts_with_name(text: &[char], name: &str) -> bool {
    text.len() >= name.len() && name.chars().zip(text).all(|(n, &c)| c.is_ascii() && c.to_ascii_lowercase() == n)
}

/// Which of html_block's seven sequences opens at `line` (index into the list, as in Python).
fn html_sequence(line: &[char]) -> Option<usize> {
    if line.first() != Some(&'<') {
        return None;
    }
    let rest = &line[1..];
    // 1. <script|pre|style|textarea followed by a space, '>' or the end
    let ends_tag = |at: usize, slash_ok: bool| match line.get(at) {
        None => true,
        Some('>') => true,
        Some('/') if slash_ok => line.get(at + 1) == Some(&'>'),
        Some(&c) => crate::pytext::is_space(c),
    };
    if ["script", "pre", "style", "textarea"].iter().any(|n| starts_with_name(rest, n) && ends_tag(1 + n.len(), false))
    {
        return Some(0);
    }
    if rest.starts_with(&['!', '-', '-']) {
        return Some(1);
    }
    if rest.first() == Some(&'?') {
        return Some(2);
    }
    if rest.first() == Some(&'!') && rest.get(1).is_some_and(|c| c.is_ascii_alphabetic()) {
        return Some(3);
    }
    if rest.starts_with(&['!', '[', 'C', 'D', 'A', 'T', 'A', '[']) {
        return Some(4);
    }
    let skip = usize::from(rest.first() == Some(&'/'));
    if BLOCK_NAMES.iter().any(|n| starts_with_name(&rest[skip..], n) && ends_tag(1 + skip + n.len(), true)) {
        return Some(5);
    }
    let text = chars_text(line);
    if open_close_tag_line().search(&text).is_some() {
        return Some(6);
    }
    None
}

/// The closing pattern of sequence `seq` found in `line`.
fn html_sequence_ends(seq: usize, line: &[char]) -> bool {
    let has = |needle: &str| {
        let needle: Vec<char> = needle.chars().collect();
        line.windows(needle.len()).any(|w| w == needle.as_slice())
    };
    match seq {
        0 => {
            let lowered: Vec<char> = line.iter().map(|c| c.to_ascii_lowercase()).collect();
            ["</script>", "</pre>", "</style>", "</textarea>"].iter().any(|n| {
                let n: Vec<char> = n.chars().collect();
                lowered.windows(n.len()).any(|w| w == n.as_slice())
            })
        }
        1 => has("-->"),
        2 => has("?>"),
        3 => line.contains(&'>'),
        4 => has("]]>"),
        _ => line.is_empty(),
    }
}

/// `parseLinkDestination` (shared with the inline rules).
pub(super) struct Destination {
    pub ok: bool,
    pub pos: usize,
    pub text: String,
}

pub(super) fn parse_link_destination(string: &[char], start: usize, maximum: usize) -> Destination {
    let mut pos = start;
    let fail = Destination { ok: false, pos: 0, text: String::new() };
    if string.get(pos) == Some(&'<') {
        pos += 1;
        while pos < maximum {
            match string.get(pos) {
                Some('\n') | Some('<') => return fail,
                Some('>') => {
                    return Destination {
                        ok: true,
                        pos: pos + 1,
                        text: super::common::unescape_all(&chars_text(&string[start + 1..pos])),
                    };
                }
                Some('\\') if pos + 1 < maximum => {
                    pos += 2;
                    continue;
                }
                _ => {}
            }
            pos += 1;
        }
        return fail;
    }
    let mut level = 0;
    while pos < maximum {
        let Some(&c) = string.get(pos) else { break };
        let code = c as u32;
        if code <= 0x20 || code == 0x7F {
            break;
        }
        if c == '\\' && pos + 1 < maximum {
            if string.get(pos + 1) == Some(&' ') {
                break;
            }
            pos += 2;
            continue;
        }
        if c == '(' {
            level += 1;
            if level > 32 {
                return fail;
            }
        }
        if c == ')' {
            if level == 0 {
                break;
            }
            level -= 1;
        }
        pos += 1;
    }
    if start == pos || level != 0 {
        return fail;
    }
    Destination { ok: true, pos, text: super::common::unescape_all(&chars_text(&string[start..pos])) }
}

/// `parseLinkTitle`'s state.
#[derive(Clone, Default)]
pub(super) struct Title {
    pub ok: bool,
    pub can_continue: bool,
    pub pos: usize,
    pub text: String,
    marker: char,
}

pub(super) fn parse_link_title(string: &[char], start: usize, maximum: usize, prev: Option<&Title>) -> Title {
    let mut pos = start;
    let mut start = start;
    let mut state = Title::default();
    match prev {
        Some(prev) => {
            state.text = prev.text.clone();
            state.marker = prev.marker;
        }
        None => {
            if pos >= maximum {
                return state;
            }
            let marker = string.get(pos).copied().unwrap_or('\0');
            if marker != '"' && marker != '\'' && marker != '(' {
                return state;
            }
            start += 1;
            pos += 1;
            state.marker = if marker == '(' { ')' } else { marker };
        }
    }
    while pos < maximum {
        let c = string.get(pos).copied();
        if c == Some(state.marker) {
            state.pos = pos + 1;
            state.text.push_str(&super::common::unescape_all(&chars_text(&string[start..pos])));
            state.ok = true;
            return state;
        } else if c == Some('(') && state.marker == ')' {
            return state;
        } else if c == Some('\\') && pos + 1 < maximum {
            pos += 1;
        }
        pos += 1;
    }
    state.can_continue = true;
    state.text.push_str(&super::common::unescape_all(&chars_text(&string[start..pos.min(string.len())])));
    state
}

impl State<'_> {
    fn at(&self, pos: usize) -> Option<char> {
        self.src.get(pos).copied()
    }

    fn push(&mut self, kind: &'static str, tag: &'static str, nesting: i8) -> usize {
        let mut token = Token::new(kind, tag, nesting);
        token.block = true;
        if nesting < 0 {
            self.level -= 1;
        }
        token.level = self.level;
        if nesting > 0 {
            self.level += 1;
        }
        self.tokens.push(token);
        self.tokens.len() - 1
    }

    fn is_empty(&self, line: usize) -> bool {
        self.b_marks[line] + self.t_shift[line] >= self.e_marks[line]
    }

    fn skip_empty_lines(&self, mut from: usize) -> usize {
        while from < self.line_max {
            if self.b_marks[from] + self.t_shift[from] < self.e_marks[from] {
                break;
            }
            from += 1;
        }
        from
    }

    fn skip_spaces(&self, mut pos: usize) -> usize {
        while self.at(pos).is_some_and(is_str_space) {
            pos += 1;
        }
        pos
    }

    fn skip_spaces_back(&self, mut pos: usize, minimum: usize) -> usize {
        if pos <= minimum {
            return pos;
        }
        while pos > minimum {
            pos -= 1;
            if !is_str_space(self.src[pos]) {
                return pos + 1;
            }
        }
        pos
    }

    fn skip_chars(&self, mut pos: usize, c: char) -> usize {
        while self.at(pos) == Some(c) {
            pos += 1;
        }
        pos
    }

    fn skip_chars_back(&self, mut pos: usize, c: char, minimum: usize) -> usize {
        if pos <= minimum {
            return pos;
        }
        while pos > minimum {
            pos -= 1;
            if self.src[pos] != c {
                return pos + 1;
            }
        }
        pos
    }

    fn get_lines(&self, begin: usize, end: usize, indent: i64, keep_last_lf: bool) -> String {
        if begin >= end {
            return String::new();
        }
        let mut out = String::with_capacity(self.e_marks[end - 1] + 1 - self.b_marks[begin].min(self.e_marks[end - 1]));
        for line in begin..end {
            let mut line_indent = 0i64;
            let line_start = self.b_marks[line];
            let mut first = line_start;
            let last = if line + 1 < end || keep_last_lf { self.e_marks[line] + 1 } else { self.e_marks[line] };
            while first < last && line_indent < indent {
                let c = self.src[first];
                if is_str_space(c) {
                    if c == '\t' {
                        line_indent += 4 - (line_indent + self.bs_count[line]).rem_euclid(4);
                    } else {
                        line_indent += 1;
                    }
                } else if first - line_start < self.t_shift[line] {
                    line_indent += 1;
                } else {
                    break;
                }
                first += 1;
            }
            if line_indent > indent {
                out.extend(std::iter::repeat_n(' ', (line_indent - indent) as usize));
            }
            out.extend(&self.src[first.min(self.src.len())..last.min(self.src.len())]);
        }
        out
    }

    fn is_code_block(&self, line: usize) -> bool {
        self.s_count[line] - self.blk_indent >= 4
    }

    fn get_line(&self, line: usize) -> String {
        chars_text(&self.src[self.b_marks[line] + self.t_shift[line]..self.e_marks[line]])
    }

    fn tokenize(&mut self, start_line: usize, end_line: usize) {
        let mut line = start_line;
        let mut has_empty_lines = false;
        while line < end_line {
            line = self.skip_empty_lines(line);
            self.line = line;
            if line >= end_line || self.s_count[line] < self.blk_indent {
                break;
            }
            if self.level >= MAX_NESTING {
                self.line = end_line;
                break;
            }
            for rule in ALL {
                if self.run(rule, line, end_line, false) {
                    break;
                }
            }
            self.tight = !has_empty_lines;
            line = self.line;
            if line >= 1 && line - 1 < end_line && self.is_empty(line - 1) {
                has_empty_lines = true;
            }
            if line < end_line && self.is_empty(line) {
                has_empty_lines = true;
                line += 1;
                self.line = line;
            }
        }
    }

    fn terminates(&mut self, rules: &[Rule], line: usize, end_line: usize) -> bool {
        rules.iter().any(|&rule| self.run(rule, line, end_line, true))
    }

    fn run(&mut self, rule: Rule, start: usize, end: usize, silent: bool) -> bool {
        match rule {
            Table => self.table(start, end, silent),
            Code => self.code(start, end),
            Fence => self.fence(start, end, silent),
            Blockquote => self.blockquote(start, end, silent),
            Hr => self.hr(start, silent),
            List => self.list(start, end, silent),
            Reference => self.reference(start, silent),
            HtmlBlock => self.html_block(start, end, silent),
            Heading => self.heading(start, silent),
            LHeading => self.lheading(start, end),
            Paragraph => self.paragraph(start),
        }
    }

    fn code(&mut self, start: usize, end: usize) -> bool {
        if !self.is_code_block(start) {
            return false;
        }
        let mut next = start + 1;
        let mut last = next;
        while next < end {
            if self.is_empty(next) {
                next += 1;
                continue;
            }
            if self.is_code_block(next) {
                next += 1;
                last = next;
                continue;
            }
            break;
        }
        self.line = last;
        let content = self.get_lines(start, last, 4 + self.blk_indent, false) + "\n";
        let i = self.push("code_block", "code", 0);
        self.tokens[i].content = content;
        self.tokens[i].map = Some([start, self.line]);
        true
    }

    fn fence(&mut self, start: usize, end: usize, silent: bool) -> bool {
        let mut pos = self.b_marks[start] + self.t_shift[start];
        let mut maximum = self.e_marks[start];
        if self.is_code_block(start) || pos + 3 > maximum {
            return false;
        }
        let marker = self.src[pos];
        if marker != '~' && marker != '`' {
            return false;
        }
        let mem = pos;
        pos = self.skip_chars(pos, marker);
        let length = pos - mem;
        if length < 3 {
            return false;
        }
        let markup = chars_text(&self.src[mem..pos]);
        let params = chars_text(&self.src[pos..maximum]);
        if marker == '`' && params.contains('`') {
            return false;
        }
        if silent {
            return true;
        }
        let mut next = start;
        let mut have_end_marker = false;
        loop {
            next += 1;
            if next >= end {
                break;
            }
            pos = self.b_marks[next] + self.t_shift[next];
            let mem = pos;
            maximum = self.e_marks[next];
            if pos < maximum && self.s_count[next] < self.blk_indent {
                break;
            }
            match self.at(pos) {
                None => break,
                Some(c) if c != marker => continue,
                _ => {}
            }
            if self.is_code_block(next) {
                continue;
            }
            pos = self.skip_chars(pos, marker);
            if pos - mem < length {
                continue;
            }
            pos = self.skip_spaces(pos);
            if pos < maximum {
                continue;
            }
            have_end_marker = true;
            break;
        }
        let indent = self.s_count[start];
        self.line = next + usize::from(have_end_marker);
        let content = self.get_lines(start + 1, next, indent, true);
        let i = self.push("fence", "code", 0);
        let token = &mut self.tokens[i];
        token.info = params;
        token.content = content;
        token.markup = markup;
        token.map = Some([start, self.line]);
        true
    }

    /// The spaces after a '>' marker: `(pos, initial, offset, adjust_tab, space_after_marker)`.
    fn quote_marker(&self, line: usize, mut pos: usize) -> (usize, i64, i64, bool, bool) {
        let mut initial = self.s_count[line] + 1;
        let mut offset = initial;
        let mut adjust_tab = false;
        let space_after_marker;
        match self.at(pos) {
            Some(' ') => {
                pos += 1;
                initial += 1;
                offset += 1;
                space_after_marker = true;
            }
            Some('\t') => {
                space_after_marker = true;
                if (self.bs_count[line] + offset).rem_euclid(4) == 3 {
                    pos += 1;
                    initial += 1;
                    offset += 1;
                } else {
                    adjust_tab = true;
                }
            }
            _ => space_after_marker = false,
        }
        (pos, initial, offset, adjust_tab, space_after_marker)
    }

    fn blockquote(&mut self, start: usize, end: usize, silent: bool) -> bool {
        let old_line_max = self.line_max;
        let mut pos = self.b_marks[start] + self.t_shift[start];
        let mut maximum = self.e_marks[start];
        if self.is_code_block(start) || self.at(pos) != Some('>') {
            return false;
        }
        pos += 1;
        if silent {
            return true;
        }
        let (p, initial, mut offset, adjust_tab, space_after_marker) = self.quote_marker(start, pos);
        pos = p;
        let mut old_b_marks = vec![self.b_marks[start]];
        self.b_marks[start] = pos;
        while pos < maximum {
            let c = self.src[pos];
            if !is_str_space(c) {
                break;
            }
            if c == '\t' {
                offset += 4 - (offset + self.bs_count[start] + i64::from(adjust_tab)).rem_euclid(4);
            } else {
                offset += 1;
            }
            pos += 1;
        }
        let mut old_bs_count = vec![self.bs_count[start]];
        self.bs_count[start] = self.s_count[start] + 1 + i64::from(space_after_marker);
        let mut last_line_empty = pos >= maximum;
        let mut old_s_count = vec![self.s_count[start]];
        self.s_count[start] = offset - initial;
        let mut old_t_shift = vec![self.t_shift[start]];
        self.t_shift[start] = pos - self.b_marks[start];
        let old_parent = self.parent;
        self.parent = Parent::Blockquote;
        let mut next = start + 1;
        while next < end {
            let is_outdented = self.s_count[next] < self.blk_indent;
            pos = self.b_marks[next] + self.t_shift[next];
            maximum = self.e_marks[next];
            if pos >= maximum {
                break;
            }
            let evaluates_true = self.src[pos] == '>' && !is_outdented;
            pos += 1;
            if evaluates_true {
                let (p, initial, mut offset, adjust_tab, space_after_marker) = self.quote_marker(next, pos);
                pos = p;
                old_b_marks.push(self.b_marks[next]);
                self.b_marks[next] = pos;
                while pos < maximum {
                    let c = self.src[pos];
                    if !is_str_space(c) {
                        break;
                    }
                    if c == '\t' {
                        offset += 4 - (offset + self.bs_count[next] + i64::from(adjust_tab)).rem_euclid(4);
                    } else {
                        offset += 1;
                    }
                    pos += 1;
                }
                last_line_empty = pos >= maximum;
                old_bs_count.push(self.bs_count[next]);
                self.bs_count[next] = self.s_count[next] + 1 + i64::from(space_after_marker);
                old_s_count.push(self.s_count[next]);
                self.s_count[next] = offset - initial;
                old_t_shift.push(self.t_shift[next]);
                self.t_shift[next] = pos - self.b_marks[next];
                next += 1;
                continue;
            }
            if last_line_empty {
                break;
            }
            if self.terminates(&BLOCKQUOTE, next, end) {
                self.line_max = next;
                if self.blk_indent != 0 {
                    old_b_marks.push(self.b_marks[next]);
                    old_bs_count.push(self.bs_count[next]);
                    old_t_shift.push(self.t_shift[next]);
                    old_s_count.push(self.s_count[next]);
                    self.s_count[next] -= self.blk_indent;
                }
                break;
            }
            old_b_marks.push(self.b_marks[next]);
            old_bs_count.push(self.bs_count[next]);
            old_t_shift.push(self.t_shift[next]);
            old_s_count.push(self.s_count[next]);
            self.s_count[next] = -1;
            next += 1;
        }
        let old_indent = self.blk_indent;
        self.blk_indent = 0;
        let open = self.push("blockquote_open", "blockquote", 1);
        self.tokens[open].markup = ">".into();
        self.tokenize(start, next);
        let close = self.push("blockquote_close", "blockquote", -1);
        self.tokens[close].markup = ">".into();
        self.line_max = old_line_max;
        self.parent = old_parent;
        self.tokens[open].map = Some([start, self.line]);
        for (i, &shift) in old_t_shift.iter().enumerate() {
            self.b_marks[i + start] = old_b_marks[i];
            self.t_shift[i + start] = shift;
            self.s_count[i + start] = old_s_count[i];
            self.bs_count[i + start] = old_bs_count[i];
        }
        self.blk_indent = old_indent;
        true
    }

    fn hr(&mut self, start: usize, silent: bool) -> bool {
        let mut pos = self.b_marks[start] + self.t_shift[start];
        let maximum = self.e_marks[start];
        if self.is_code_block(start) {
            return false;
        }
        let Some(marker) = self.at(pos) else { return false };
        pos += 1;
        if marker != '*' && marker != '-' && marker != '_' {
            return false;
        }
        let mut count = 1;
        while pos < maximum {
            let c = self.src[pos];
            pos += 1;
            if c != marker && !is_str_space(c) {
                return false;
            }
            if c == marker {
                count += 1;
            }
        }
        if count < 3 {
            return false;
        }
        if silent {
            return true;
        }
        self.line = start + 1;
        let i = self.push("hr", "hr", 0);
        self.tokens[i].map = Some([start, self.line]);
        // markdown-it-py writes one marker more than it counted
        self.tokens[i].markup = std::iter::repeat_n(marker, count + 1).collect();
        true
    }

    fn skip_bullet_list_marker(&self, line: usize) -> Option<usize> {
        let mut pos = self.b_marks[line] + self.t_shift[line];
        let maximum = self.e_marks[line];
        let marker = self.at(pos)?;
        pos += 1;
        if marker != '*' && marker != '-' && marker != '+' {
            return None;
        }
        if pos < maximum && !is_str_space(self.src[pos]) {
            return None;
        }
        Some(pos)
    }

    fn skip_ordered_list_marker(&self, line: usize) -> Option<usize> {
        let start = self.b_marks[line] + self.t_shift[line];
        let mut pos = start;
        let maximum = self.e_marks[line];
        if pos + 1 >= maximum {
            return None;
        }
        let c = self.src[pos];
        pos += 1;
        if !c.is_ascii_digit() {
            return None;
        }
        loop {
            if pos >= maximum {
                return None;
            }
            let c = self.src[pos];
            pos += 1;
            if c.is_ascii_digit() {
                if pos - start >= 10 {
                    return None;
                }
                continue;
            }
            if c == ')' || c == '.' {
                break;
            }
            return None;
        }
        if pos < maximum && !is_str_space(self.src[pos]) {
            return None;
        }
        Some(pos)
    }

    fn list(&mut self, start_line: usize, end: usize, silent: bool) -> bool {
        let mut start_line = start_line;
        let mut tight = true;
        if self.is_code_block(start_line) {
            return false;
        }
        if self.list_indent >= 0
            && self.s_count[start_line] - self.list_indent >= 4
            && self.s_count[start_line] < self.blk_indent
        {
            return false;
        }
        let is_terminating_paragraph =
            silent && self.parent == Parent::Paragraph && self.s_count[start_line] >= self.blk_indent;
        let mut start = 0;
        let mut marker_value = 1i64;
        let is_ordered;
        let mut pos_after_marker = match self.skip_ordered_list_marker(start_line) {
            Some(pos) => {
                is_ordered = true;
                start = self.b_marks[start_line] + self.t_shift[start_line];
                marker_value = chars_text(&self.src[start..pos - 1]).parse().unwrap_or(0);
                if is_terminating_paragraph && marker_value != 1 {
                    return false;
                }
                pos
            }
            None => match self.skip_bullet_list_marker(start_line) {
                Some(pos) => {
                    is_ordered = false;
                    pos
                }
                None => return false,
            },
        };
        if is_terminating_paragraph && self.skip_spaces(pos_after_marker) >= self.e_marks[start_line] {
            return false;
        }
        let marker_char = self.src[pos_after_marker - 1];
        if silent {
            return true;
        }
        let list_tok = if is_ordered {
            let i = self.push("ordered_list_open", "ol", 1);
            if marker_value != 1 {
                self.tokens[i].attrs = vec![("start", Attr::Int(marker_value))];
            }
            i
        } else {
            self.push("bullet_list_open", "ul", 1)
        };
        let list_start = start_line;
        self.tokens[list_tok].markup = marker_char.to_string();
        let mut next = start_line;
        let mut prev_empty_end = false;
        let old_parent = self.parent;
        self.parent = Parent::List;
        while next < end {
            let mut pos = pos_after_marker;
            let maximum = self.e_marks[next];
            let initial = self.s_count[next] + pos_after_marker as i64
                - (self.b_marks[start_line] + self.t_shift[start_line]) as i64;
            let mut offset = initial;
            while pos < maximum {
                match self.src[pos] {
                    '\t' => offset += 4 - (offset + self.bs_count[next]).rem_euclid(4),
                    ' ' => offset += 1,
                    _ => break,
                }
                pos += 1;
            }
            let content_start = pos;
            let mut indent_after_marker = if content_start >= maximum { 1 } else { offset - initial };
            if indent_after_marker > 4 {
                indent_after_marker = 1;
            }
            let indent = initial + indent_after_marker;
            let item_start = start_line;
            let item = self.push("list_item_open", "li", 1);
            self.tokens[item].markup = marker_char.to_string();
            if is_ordered {
                self.tokens[item].info = chars_text(&self.src[start..pos_after_marker - 1]);
            }
            let old_tight = self.tight;
            let old_t_shift = self.t_shift[start_line];
            let old_s_count = self.s_count[start_line];
            let old_list_indent = self.list_indent;
            self.list_indent = self.blk_indent;
            self.blk_indent = indent;
            self.tight = true;
            self.t_shift[start_line] = content_start - self.b_marks[start_line];
            self.s_count[start_line] = offset;
            if content_start >= maximum && self.is_empty(start_line + 1) {
                self.line = (self.line + 2).min(end);
            } else {
                self.tokenize(start_line, end);
            }
            if !self.tight || prev_empty_end {
                tight = false;
            }
            prev_empty_end = self.line - start_line > 1 && self.is_empty(self.line - 1);
            self.blk_indent = self.list_indent;
            self.list_indent = old_list_indent;
            self.t_shift[start_line] = old_t_shift;
            self.s_count[start_line] = old_s_count;
            self.tight = old_tight;
            let close = self.push("list_item_close", "li", -1);
            self.tokens[close].markup = marker_char.to_string();
            next = self.line;
            start_line = next;
            self.tokens[item].map = Some([item_start, next]);
            if next >= end {
                break;
            }
            if self.s_count[next] < self.blk_indent || self.is_code_block(start_line) {
                break;
            }
            if self.terminates(&LIST, next, end) {
                break;
            }
            if is_ordered {
                match self.skip_ordered_list_marker(next) {
                    Some(p) => pos_after_marker = p,
                    None => break,
                }
                start = self.b_marks[next] + self.t_shift[next];
            } else {
                match self.skip_bullet_list_marker(next) {
                    Some(p) => pos_after_marker = p,
                    None => break,
                }
            }
            if marker_char != self.src[pos_after_marker - 1] {
                break;
            }
        }
        let close = if is_ordered {
            self.push("ordered_list_close", "ol", -1)
        } else {
            self.push("bullet_list_close", "ul", -1)
        };
        self.tokens[close].markup = marker_char.to_string();
        self.tokens[list_tok].map = Some([list_start, next]);
        self.line = next;
        self.parent = old_parent;
        if tight {
            // markTightParagraphs
            let level = self.level + 2;
            let mut i = list_tok + 2;
            let length = self.tokens.len().saturating_sub(2);
            while i < length {
                if self.tokens[i].level == level && self.tokens[i].kind == "paragraph_open" {
                    self.tokens[i + 2].hidden = true;
                    self.tokens[i].hidden = true;
                    i += 2;
                }
                i += 1;
            }
        }
        true
    }

    /// reference's `getNextLine`: the next line when it continues the definition.
    fn next_reference_line(&mut self, next: usize) -> Option<Vec<char>> {
        let end = self.line_max;
        if next >= end || self.is_empty(next) {
            return None;
        }
        let is_continuation = self.is_code_block(next) || self.s_count[next] < 0;
        if !is_continuation {
            let old_parent = self.parent;
            self.parent = Parent::Reference;
            let terminate = self.terminates(&PARAGRAPH, next, end);
            self.parent = old_parent;
            if terminate {
                return None;
            }
        }
        let pos = self.b_marks[next] + self.t_shift[next];
        let maximum = self.e_marks[next];
        Some(self.src[pos..(maximum + 1).min(self.src.len())].to_vec())
    }

    fn reference(&mut self, start: usize, silent: bool) -> bool {
        let pos = self.b_marks[start] + self.t_shift[start];
        let maximum = self.e_marks[start];
        let mut next = start + 1;
        if self.is_code_block(start) || self.at(pos) != Some('[') {
            return false;
        }
        let mut string: Vec<char> = self.src[pos..(maximum + 1).min(self.src.len())].to_vec();
        let mut maximum = string.len();
        let mut label_end = None;
        let mut pos = 1;
        while pos < maximum {
            match string[pos] {
                '[' => return false,
                ']' => {
                    label_end = Some(pos);
                    break;
                }
                '\n' => {
                    if let Some(more) = self.next_reference_line(next) {
                        string.extend(more);
                        maximum = string.len();
                        next += 1;
                    }
                }
                '\\' => {
                    pos += 1;
                    if pos < maximum
                        && string[pos] == '\n'
                        && let Some(more) = self.next_reference_line(next)
                    {
                        string.extend(more);
                        maximum = string.len();
                        next += 1;
                    }
                }
                _ => {}
            }
            pos += 1;
        }
        let Some(label_end) = label_end else { return false };
        if string.get(label_end + 1) != Some(&':') {
            return false;
        }
        let mut pos = label_end + 2;
        while pos < maximum {
            let c = string[pos];
            if c == '\n' {
                if let Some(more) = self.next_reference_line(next) {
                    string.extend(more);
                    maximum = string.len();
                    next += 1;
                }
            } else if !is_str_space(c) {
                break;
            }
            pos += 1;
        }
        let dest = parse_link_destination(&string, pos, maximum);
        if !dest.ok {
            return false;
        }
        let href = url::normalize_link(&dest.text);
        if !url::validate_link(&href) {
            return false;
        }
        pos = dest.pos;
        let dest_end_pos = pos;
        let dest_end_line = next;
        let start_pos = pos;
        while pos < maximum {
            let c = string[pos];
            if c == '\n' {
                if let Some(more) = self.next_reference_line(next) {
                    string.extend(more);
                    maximum = string.len();
                    next += 1;
                }
            } else if !is_str_space(c) {
                break;
            }
            pos += 1;
        }
        let mut title = parse_link_title(&string, pos, maximum, None);
        while title.can_continue {
            let Some(more) = self.next_reference_line(next) else { break };
            string.extend(more);
            pos = maximum;
            maximum = string.len();
            next += 1;
            title = parse_link_title(&string, pos, maximum, Some(&title));
        }
        let mut title_text;
        if pos < maximum && start_pos != pos && title.ok {
            title_text = title.text;
            pos = title.pos;
        } else {
            title_text = String::new();
            pos = dest_end_pos;
            next = dest_end_line;
        }
        while pos < maximum && is_str_space(string[pos]) {
            pos += 1;
        }
        if pos < maximum && string[pos] != '\n' && !title_text.is_empty() {
            title_text = String::new();
            pos = dest_end_pos;
            next = dest_end_line;
            while pos < maximum && is_str_space(string[pos]) {
                pos += 1;
            }
        }
        if pos < maximum && string[pos] != '\n' {
            return false;
        }
        let label = normalize_reference(&chars_text(&string[1..label_end]));
        if label.is_empty() {
            return false;
        }
        if silent {
            return true;
        }
        let references = self.env.references.get_or_insert_with(HashMap::new);
        self.line = next;
        references.entry(label).or_insert(Reference { href, title: title_text });
        true
    }

    fn html_block(&mut self, start: usize, end: usize, silent: bool) -> bool {
        let pos = self.b_marks[start] + self.t_shift[start];
        let maximum = self.e_marks[start];
        if self.is_code_block(start) || !self.html || self.at(pos) != Some('<') {
            return false;
        }
        let line = &self.src[pos..maximum];
        let Some(seq) = html_sequence(line) else { return false };
        if silent {
            return seq != 6;
        }
        let mut next = start + 1;
        let ends_on_blank_line = seq >= 5;
        if !html_sequence_ends(seq, line) {
            while next < end {
                if self.s_count[next] < self.blk_indent && (ends_on_blank_line || !self.is_empty(next)) {
                    break;
                }
                let pos = self.b_marks[next] + self.t_shift[next];
                let maximum = self.e_marks[next];
                let line = &self.src[pos..maximum];
                if html_sequence_ends(seq, line) {
                    if !line.is_empty() {
                        next += 1;
                    }
                    break;
                }
                next += 1;
            }
        }
        self.line = next;
        let content = self.get_lines(start, next, self.blk_indent, true);
        let i = self.push("html_block", "", 0);
        self.tokens[i].map = Some([start, next]);
        self.tokens[i].content = content;
        true
    }

    fn heading(&mut self, start: usize, silent: bool) -> bool {
        let mut pos = self.b_marks[start] + self.t_shift[start];
        let mut maximum = self.e_marks[start];
        if self.is_code_block(start) {
            return false;
        }
        let Some(c) = self.at(pos) else { return false };
        if c != '#' || pos >= maximum {
            return false;
        }
        let mut level = 1;
        pos += 1;
        let mut c = self.at(pos);
        while c == Some('#') && pos < maximum && level <= 6 {
            level += 1;
            pos += 1;
            c = self.at(pos);
        }
        if level > 6 || (pos < maximum && !c.is_some_and(is_str_space)) {
            return false;
        }
        if silent {
            return true;
        }
        maximum = self.skip_spaces_back(maximum, pos);
        let tmp = self.skip_chars_back(maximum, '#', pos);
        if tmp > pos && is_str_space(self.src[tmp - 1]) {
            maximum = tmp;
        }
        self.line = start + 1;
        let markup: String = "########"[..level].to_string();
        let open = self.push("heading_open", heading_tag(level), 1);
        self.tokens[open].markup = markup.clone();
        self.tokens[open].map = Some([start, self.line]);
        let content = md_trim(&chars_text(&self.src[pos..maximum.max(pos)])).to_string();
        let i = self.push("inline", "", 0);
        self.tokens[i].content = content;
        self.tokens[i].map = Some([start, self.line]);
        self.tokens[i].children = Some(Vec::new());
        let close = self.push("heading_close", heading_tag(level), -1);
        self.tokens[close].markup = markup;
        true
    }

    fn lheading(&mut self, start: usize, end: usize) -> bool {
        let mut level = 0;
        let mut marker = ' ';
        let mut next = start + 1;
        if self.is_code_block(start) {
            return false;
        }
        let old_parent = self.parent;
        // As in markdown-it, the parent type stays "paragraph" when no underline is found.
        self.parent = Parent::Paragraph;
        while next < end && !self.is_empty(next) {
            if self.s_count[next] - self.blk_indent > 3 {
                next += 1;
                continue;
            }
            if self.s_count[next] >= self.blk_indent {
                let mut pos = self.b_marks[next] + self.t_shift[next];
                let maximum = self.e_marks[next];
                if pos < maximum {
                    marker = self.src[pos];
                    if marker == '-' || marker == '=' {
                        pos = self.skip_chars(pos, marker);
                        pos = self.skip_spaces(pos);
                        if pos >= maximum {
                            level = if marker == '=' { 1 } else { 2 };
                            break;
                        }
                    }
                }
            }
            if self.s_count[next] < 0 {
                next += 1;
                continue;
            }
            if self.terminates(&PARAGRAPH, next, end) {
                break;
            }
            next += 1;
        }
        if level == 0 {
            return false;
        }
        let content = md_trim(&self.get_lines(start, next, self.blk_indent, false)).to_string();
        self.line = next + 1;
        let open = self.push("heading_open", heading_tag(level), 1);
        self.tokens[open].markup = marker.to_string();
        self.tokens[open].map = Some([start, self.line]);
        let i = self.push("inline", "", 0);
        self.tokens[i].content = content;
        self.tokens[i].map = Some([start, self.line - 1]);
        self.tokens[i].children = Some(Vec::new());
        let close = self.push("heading_close", heading_tag(level), -1);
        self.tokens[close].markup = marker.to_string();
        self.parent = old_parent;
        true
    }

    fn paragraph(&mut self, start: usize) -> bool {
        let mut next = start + 1;
        let end = self.line_max;
        let old_parent = self.parent;
        self.parent = Parent::Paragraph;
        while next < end {
            if self.is_empty(next) {
                break;
            }
            if self.s_count[next] - self.blk_indent > 3 || self.s_count[next] < 0 {
                next += 1;
                continue;
            }
            if self.terminates(&PARAGRAPH, next, end) {
                break;
            }
            next += 1;
        }
        let content = md_trim(&self.get_lines(start, next, self.blk_indent, false)).to_string();
        self.line = next;
        let open = self.push("paragraph_open", "p", 1);
        self.tokens[open].map = Some([start, self.line]);
        let i = self.push("inline", "", 0);
        self.tokens[i].content = content;
        self.tokens[i].map = Some([start, self.line]);
        self.tokens[i].children = Some(Vec::new());
        self.push("paragraph_close", "p", -1);
        self.parent = old_parent;
        true
    }

    fn table(&mut self, start: usize, end: usize, silent: bool) -> bool {
        if start + 2 > end {
            return false;
        }
        let next = start + 1;
        if self.s_count[next] < self.blk_indent || self.is_code_block(next) {
            return false;
        }
        let mut pos = self.b_marks[next] + self.t_shift[next];
        if pos >= self.e_marks[next] {
            return false;
        }
        let first = self.src[pos];
        pos += 1;
        if !matches!(first, '|' | '-' | ':') || pos >= self.e_marks[next] {
            return false;
        }
        let second = self.src[pos];
        pos += 1;
        if !matches!(second, '|' | '-' | ':') && !is_str_space(second) {
            return false;
        }
        if first == '-' && is_str_space(second) {
            return false;
        }
        while pos < self.e_marks[next] {
            let c = self.src[pos];
            if !matches!(c, '|' | '-' | ':') && !is_str_space(c) {
                return false;
            }
            pos += 1;
        }
        let line_text = self.get_line(start + 1);
        let columns: Vec<&str> = line_text.split('|').collect();
        let mut aligns: Vec<&'static str> = Vec::new();
        for (i, column) in columns.iter().enumerate() {
            let t = md_trim(column);
            if t.is_empty() {
                if i == 0 || i == columns.len() - 1 {
                    continue;
                }
                return false;
            }
            let inner = t.strip_prefix(':').unwrap_or(t);
            let inner = inner.strip_suffix(':').unwrap_or(inner);
            if inner.is_empty() || !inner.chars().all(|c| c == '-') {
                return false;
            }
            aligns.push(if t.ends_with(':') {
                if t.starts_with(':') { "center" } else { "right" }
            } else if t.starts_with(':') {
                "left"
            } else {
                ""
            });
        }
        let head = self.get_line(start);
        let line_text = md_trim(&head);
        if !line_text.contains('|') || self.is_code_block(start) {
            return false;
        }
        let columns = escaped_split(line_text);
        let column_count = columns.len();
        if column_count == 0 || column_count != aligns.len() {
            return false;
        }
        if silent {
            return true;
        }
        let old_parent = self.parent;
        self.parent = Parent::Table;
        let table = self.push("table_open", "table", 1);
        let i = self.push("thead_open", "thead", 1);
        self.tokens[i].map = Some([start, start + 1]);
        let i = self.push("tr_open", "tr", 1);
        self.tokens[i].map = Some([start, start + 1]);
        for (column, align) in columns.iter().zip(&aligns) {
            let i = self.push("th_open", "th", 1);
            if !align.is_empty() {
                self.tokens[i].attrs = vec![("style", Attr::Text(format!("text-align:{align}")))];
            }
            let i = self.push("inline", "", 0);
            self.tokens[i].map = Some([start, start + 1]);
            self.tokens[i].content = md_trim(column).to_string();
            self.tokens[i].children = Some(Vec::new());
            self.push("th_close", "th", -1);
        }
        self.push("tr_close", "tr", -1);
        self.push("thead_close", "thead", -1);
        let mut autocompleted: i64 = 0;
        let mut tbody = None;
        let mut next = start + 2;
        while next < end {
            if self.s_count[next] < self.blk_indent || self.terminates(&BLOCKQUOTE, next, end) {
                break;
            }
            let text = self.get_line(next);
            let line_text = md_trim(&text);
            if line_text.is_empty() || self.is_code_block(next) {
                break;
            }
            let columns = escaped_split(line_text);
            autocompleted += column_count as i64 - columns.len() as i64;
            if autocompleted > 0x10000 {
                break;
            }
            if next == start + 2 {
                tbody = Some(self.push("tbody_open", "tbody", 1));
            }
            let i = self.push("tr_open", "tr", 1);
            self.tokens[i].map = Some([next, next + 1]);
            for (c, align) in aligns.iter().enumerate().take(column_count) {
                let i = self.push("td_open", "td", 1);
                if !align.is_empty() {
                    self.tokens[i].attrs = vec![("style", Attr::Text(format!("text-align:{align}")))];
                }
                let i = self.push("inline", "", 0);
                self.tokens[i].map = Some([next, next + 1]);
                self.tokens[i].content = columns.get(c).map_or(String::new(), |s| md_trim(s).to_string());
                self.tokens[i].children = Some(Vec::new());
                self.push("td_close", "td", -1);
            }
            self.push("tr_close", "tr", -1);
            next += 1;
        }
        if let Some(open) = tbody {
            self.tokens[open].map = Some([start + 2, next]);
            self.push("tbody_close", "tbody", -1);
        }
        self.push("table_close", "table", -1);
        self.tokens[table].map = Some([start, next]);
        self.parent = old_parent;
        self.line = next;
        true
    }
}

/// table's `escapedSplit` with the empty first and last cells dropped.
fn escaped_split(text: &str) -> Vec<String> {
    let chars: Vec<char> = text.chars().collect();
    let mut result = Vec::new();
    let mut is_escaped = false;
    let mut last = 0;
    let mut current = String::new();
    for (pos, &c) in chars.iter().enumerate() {
        if c == '|' {
            if !is_escaped {
                current.extend(&chars[last..pos]);
                result.push(std::mem::take(&mut current));
                last = pos + 1;
            } else {
                current.extend(&chars[last..pos - 1]);
                last = pos;
            }
        }
        is_escaped = c == '\\';
    }
    current.extend(&chars[last..]);
    result.push(current);
    if result.first().is_some_and(|s| s.is_empty()) {
        result.remove(0);
    }
    if result.last().is_some_and(|s| s.is_empty()) {
        result.pop();
    }
    result
}
