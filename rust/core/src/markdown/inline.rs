//! markdown-it-py's inline parser (`parser_inline.py`, `rules_inline/*`), rule by rule, with the second
//! pass (`balance_pairs`, strikethrough and emphasis post-processing, `fragments_join`).

use super::block::{parse_link_destination, parse_link_title};
use super::common::{
    entity, from_code_point, is_link_close, is_link_open, is_md_ascii_punct, is_punct_char, is_str_space,
    is_valid_entity_code, is_white_space, normalize_reference,
};
use super::{Attr, Env, MAX_NESTING, Token, url};
use crate::pyre;
use std::collections::HashMap;
use std::sync::OnceLock;

struct Delimiter {
    marker: char,
    length: i64,
    token: i64,
    end: i64,
    open: bool,
    close: bool,
}

#[derive(Clone, Copy)]
enum Rule {
    Text,
    Newline,
    Escape,
    Backticks,
    Strikethrough,
    Emphasis,
    Link,
    Image,
    Autolink,
    HtmlInline,
    Entity,
}

const RULES: [Rule; 11] = [
    Rule::Text,
    Rule::Newline,
    Rule::Escape,
    Rule::Backticks,
    Rule::Strikethrough,
    Rule::Emphasis,
    Rule::Link,
    Rule::Image,
    Rule::Autolink,
    Rule::HtmlInline,
    Rule::Entity,
];

fn is_terminator(c: char) -> bool {
    matches!(
        c,
        '\n' | '!'
            | '#'
            | '$'
            | '%'
            | '&'
            | '*'
            | '+'
            | '-'
            | ':'
            | '<'
            | '='
            | '>'
            | '@'
            | '['
            | '\\'
            | ']'
            | '^'
            | '_'
            | '`'
            | '{'
            | '}'
            | '~'
    )
}

fn regex(cell: &'static OnceLock<pyre::Regex>, pattern: impl FnOnce() -> String) -> &'static pyre::Regex {
    cell.get_or_init(|| pyre::Regex::new(&pattern(), 0).expect("markdown inline pattern"))
}

/// common/html_re.py's HTML_TAG_RE.
fn html_tag() -> &'static pyre::Regex {
    static RE: OnceLock<pyre::Regex> = OnceLock::new();
    regex(&RE, || {
        let attr_name = "[a-zA-Z_:][a-zA-Z0-9:._-]*";
        let attr_value = "(?:[^\"'=<>`\\x00-\\x20]+|'[^']*'|\"[^\"]*\")";
        let attribute = format!("(?:\\s+{attr_name}(?:\\s*=\\s*{attr_value})?)");
        let open_tag = format!("<[A-Za-z][A-Za-z0-9\\-]*{attribute}*\\s*\\/?>");
        let close_tag = "<\\/[A-Za-z][A-Za-z0-9\\-]*\\s*>";
        let comment = "<!---?>|<!--(?:[^-]|-[^-]|--[^>])*-->";
        let processing = "<[?][\\s\\S]*?[?]>";
        let declaration = "<![A-Za-z][^>]*>";
        let cdata = "<!\\[CDATA\\[[\\s\\S]*?\\]\\]>";
        format!("(?:{open_tag}|{close_tag}|{comment}|{processing}|{declaration}|{cdata})")
    })
}

fn email() -> &'static pyre::Regex {
    static RE: OnceLock<pyre::Regex> = OnceLock::new();
    regex(&RE, || {
        "^([a-zA-Z0-9.!#$%&\\'*+\\/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*)$".into()
    })
}

fn autolink_url() -> &'static pyre::Regex {
    static RE: OnceLock<pyre::Regex> = OnceLock::new();
    regex(&RE, || "^([a-zA-Z][a-zA-Z0-9+.\\-]{1,31}):([^<>\\x00-\\x20]*)$".into())
}

struct State<'a> {
    src: &'a [char],
    html: bool,
    env: &'a Env,
    tokens: Vec<Token>,
    tokens_meta: Vec<Option<usize>>,
    pos: usize,
    pos_max: usize,
    level: i64,
    pending: String,
    pending_level: i64,
    cache: HashMap<usize, usize>,
    lists: Vec<Vec<Delimiter>>,
    delimiters: usize,
    prev_delimiters: Vec<usize>,
    backticks: Option<HashMap<usize, usize>>,
    link_level: i64,
    html_terms: HashMap<&'static str, Option<usize>>,
}

/// `ParserInline.parse(src)`: the tokens of one inline token's content.
pub(super) fn parse(src: &[char], html: bool, env: &Env) -> Vec<Token> {
    let mut state = State {
        src,
        html,
        env,
        tokens: Vec::new(),
        tokens_meta: Vec::new(),
        pos: 0,
        pos_max: src.len(),
        level: 0,
        pending: String::new(),
        pending_level: 0,
        cache: HashMap::new(),
        lists: vec![Vec::new()],
        delimiters: 0,
        prev_delimiters: Vec::new(),
        backticks: None,
        link_level: 0,
        html_terms: HashMap::new(),
    };
    state.tokenize();
    state.for_each_list(State::balance_pairs);
    state.for_each_list(State::strikethrough_post);
    state.for_each_list(State::emphasis_post);
    state.fragments_join();
    state.tokens
}

fn text(chars: &[char]) -> String {
    chars.iter().collect()
}

impl State<'_> {
    fn push_pending(&mut self) {
        let mut token = Token::new("text", "", 0);
        // A copy of the exact size, so `pending` keeps its room for the next run of text.
        token.content = self.pending.clone();
        self.pending.clear();
        token.level = self.pending_level;
        self.tokens.push(token);
    }

    fn push(&mut self, kind: &'static str, tag: &'static str, nesting: i8) -> usize {
        if !self.pending.is_empty() {
            self.push_pending();
        }
        let mut token = Token::new(kind, tag, nesting);
        let mut meta = None;
        if nesting < 0 {
            self.level -= 1;
            self.delimiters = self.prev_delimiters.pop().unwrap_or(0);
        }
        token.level = self.level;
        if nesting > 0 {
            self.level += 1;
            self.prev_delimiters.push(self.delimiters);
            self.lists.push(Vec::new());
            self.delimiters = self.lists.len() - 1;
            meta = Some(self.delimiters);
        }
        self.pending_level = self.level;
        self.tokens.push(token);
        self.tokens_meta.push(meta);
        self.tokens.len() - 1
    }

    fn push_delimiter(&mut self, delimiter: Delimiter) {
        let current = self.delimiters;
        self.lists[current].push(delimiter);
    }

    /// `scanDelims(start, canSplitWord)`: `(can_open, can_close, length)`.
    fn scan_delims(&self, start: usize, can_split_word: bool) -> (bool, bool, usize) {
        let marker = self.src[start];
        let last = if start > 0 { self.src[start - 1] } else { ' ' };
        let mut pos = start;
        while pos < self.pos_max && self.src[pos] == marker {
            pos += 1;
        }
        let next = if pos < self.pos_max { self.src[pos] } else { ' ' };
        let last_punct = is_md_ascii_punct(last) || is_punct_char(last);
        let next_punct = is_md_ascii_punct(next) || is_punct_char(next);
        let last_space = is_white_space(last);
        let next_space = is_white_space(next);
        let left = !(next_space || (next_punct && !(last_space || last_punct)));
        let right = !(last_space || (last_punct && !(next_space || next_punct)));
        let can_open = left && (can_split_word || !right || last_punct);
        let can_close = right && (can_split_word || !left || next_punct);
        (can_open, can_close, pos - start)
    }

    fn tokenize(&mut self) {
        let end = self.pos_max;
        while self.pos < end {
            let mut ok = false;
            if self.level < MAX_NESTING {
                for rule in RULES {
                    if self.run(rule, false) {
                        ok = true;
                        break;
                    }
                }
            }
            if ok {
                if self.pos >= end {
                    break;
                }
                continue;
            }
            let c = self.src[self.pos];
            self.pending.push(c);
            self.pos += 1;
        }
        if !self.pending.is_empty() {
            self.push_pending();
        }
    }

    fn skip_token(&mut self) {
        let pos = self.pos;
        if let Some(&cached) = self.cache.get(&pos) {
            self.pos = cached;
            return;
        }
        let mut ok = false;
        if self.level < MAX_NESTING {
            for rule in RULES {
                self.level += 1;
                ok = self.run(rule, true);
                self.level -= 1;
                if ok {
                    break;
                }
            }
        } else {
            self.pos = self.pos_max;
        }
        if !ok {
            self.pos += 1;
        }
        self.cache.insert(pos, self.pos);
    }

    fn run(&mut self, rule: Rule, silent: bool) -> bool {
        match rule {
            Rule::Text => self.text(silent),
            Rule::Newline => self.newline(silent),
            Rule::Escape => self.escape(silent),
            Rule::Backticks => self.backticks(silent),
            Rule::Strikethrough => !silent && self.strikethrough(),
            Rule::Emphasis => !silent && self.emphasis(),
            Rule::Link => self.link(silent),
            Rule::Image => self.image(silent),
            Rule::Autolink => self.autolink(silent),
            Rule::HtmlInline => self.html_inline(silent),
            Rule::Entity => self.entity(silent),
        }
    }

    fn text(&mut self, silent: bool) -> bool {
        let start = self.pos;
        let pos = self.src[start..].iter().position(|&c| is_terminator(c)).map_or(self.pos_max, |i| start + i);
        if pos == start {
            return false;
        }
        if !silent {
            self.pending.extend(&self.src[start..pos]);
        }
        self.pos = pos;
        true
    }

    fn newline(&mut self, silent: bool) -> bool {
        let mut pos = self.pos;
        if self.src[pos] != '\n' {
            return false;
        }
        if !silent {
            if self.pending.ends_with(' ') {
                if self.pending.ends_with("  ") {
                    let kept = self.pending.trim_end_matches(' ').len();
                    self.pending.truncate(kept);
                    self.push("hardbreak", "br", 0);
                } else {
                    self.pending.pop();
                    self.push("softbreak", "br", 0);
                }
            } else {
                self.push("softbreak", "br", 0);
            }
        }
        pos += 1;
        while pos < self.pos_max && is_str_space(self.src[pos]) {
            pos += 1;
        }
        self.pos = pos;
        true
    }

    fn escape(&mut self, silent: bool) -> bool {
        let mut pos = self.pos;
        if self.src[pos] != '\\' {
            return false;
        }
        pos += 1;
        if pos >= self.pos_max {
            return false;
        }
        let c = self.src[pos];
        if c == '\n' {
            if !silent {
                self.push("hardbreak", "br", 0);
            }
            pos += 1;
            while pos < self.pos_max && is_str_space(self.src[pos]) {
                pos += 1;
            }
            self.pos = pos;
            return true;
        }
        if !silent {
            let i = self.push("text_special", "", 0);
            let original = format!("\\{c}");
            let token = &mut self.tokens[i];
            token.content = if c.is_ascii_punctuation() { c.to_string() } else { original.clone() };
            token.markup = original;
            token.info = "escape".into();
        }
        self.pos = pos + 1;
        true
    }

    fn backticks(&mut self, silent: bool) -> bool {
        let start = self.pos;
        if self.src[start] != '`' {
            return false;
        }
        let maximum = self.pos_max;
        let mut pos = start + 1;
        while pos < maximum && self.src[pos] == '`' {
            pos += 1;
        }
        let opener_length = pos - start;
        let runs = self.backticks.get_or_insert_with(|| {
            // _build_last_runs: where the last run of each length starts, over the whole source
            let mut runs = HashMap::new();
            let mut at = 0;
            while let Some(found) = self.src[at..].iter().position(|&c| c == '`') {
                let run_start = at + found;
                at = run_start + 1;
                while at < self.src.len() && self.src[at] == '`' {
                    at += 1;
                }
                runs.insert(at - run_start, run_start);
            }
            runs
        });
        if runs.get(&opener_length).is_some_and(|&last| last >= pos) {
            let mut match_end = pos;
            while let Some(found) = self.src[match_end..].iter().position(|&c| c == '`') {
                let match_start = match_end + found;
                if match_start >= maximum {
                    break;
                }
                match_end = match_start + 1;
                while match_end < self.src.len() && self.src[match_end] == '`' {
                    match_end += 1;
                }
                if match_end > maximum {
                    break;
                }
                if match_end - match_start == opener_length {
                    if !silent {
                        let marker = text(&self.src[start..pos]);
                        let mut content: String =
                            self.src[pos..match_start].iter().map(|&c| if c == '\n' { ' ' } else { c }).collect();
                        if content.starts_with(' ') && content.ends_with(' ') && content.chars().any(|c| c != ' ') {
                            content = content[1..content.len() - 1].to_string();
                        }
                        let i = self.push("code_inline", "code", 0);
                        self.tokens[i].markup = marker;
                        self.tokens[i].content = content;
                    }
                    self.pos = match_end;
                    return true;
                }
            }
        }
        if !silent {
            self.pending.extend(&self.src[start..pos]);
        }
        self.pos = pos;
        true
    }

    fn emphasis(&mut self) -> bool {
        let start = self.pos;
        let marker = self.src[start];
        if marker != '_' && marker != '*' {
            return false;
        }
        let (open, close, length) = self.scan_delims(start, marker == '*');
        for _ in 0..length {
            let i = self.push("text", "", 0);
            self.tokens[i].content = marker.to_string();
            self.push_delimiter(Delimiter { marker, length: length as i64, token: i as i64, end: -1, open, close });
        }
        self.pos += length;
        true
    }

    fn strikethrough(&mut self) -> bool {
        let start = self.pos;
        if self.src[start] != '~' {
            return false;
        }
        let (open, close, scanned) = self.scan_delims(start, true);
        let mut length = scanned;
        if length < 2 {
            return false;
        }
        if length % 2 == 1 {
            let i = self.push("text", "", 0);
            self.tokens[i].content = "~".into();
            length -= 1;
        }
        let mut i = 0;
        while i < length {
            let t = self.push("text", "", 0);
            self.tokens[t].content = "~~".into();
            self.push_delimiter(Delimiter { marker: '~', length: 0, token: t as i64, end: -1, open, close });
            i += 2;
        }
        self.pos += scanned;
        true
    }

    /// `parseLinkLabel(state, start, disableNested)`: where the label's ']' is, or None.
    fn parse_link_label(&mut self, start: usize, disable_nested: bool) -> Option<usize> {
        let old_pos = self.pos;
        let mut found = false;
        self.pos = start + 1;
        let mut level = 1;
        while self.pos < self.pos_max {
            let marker = self.src[self.pos];
            if marker == ']' {
                level -= 1;
                if level == 0 {
                    found = true;
                    break;
                }
            }
            let prev = self.pos;
            self.skip_token();
            if marker == '[' {
                if prev == self.pos - 1 {
                    level += 1;
                } else if disable_nested {
                    self.pos = old_pos;
                    return None;
                }
            }
        }
        let end = if found { Some(self.pos) } else { None };
        self.pos = old_pos;
        end
    }

    fn skip_link_space(&self, mut pos: usize, maximum: usize) -> usize {
        while pos < maximum {
            let c = self.src[pos];
            if !is_str_space(c) && c != '\n' {
                break;
            }
            pos += 1;
        }
        pos
    }

    /// The reference a `[label]` or `[text][label]` points at: `(href, title, end)`.
    fn reference(&mut self, label_start: usize, label_end: usize, mut pos: usize) -> Option<(String, String, usize)> {
        let references = self.env.references.as_ref()?;
        let maximum = self.pos_max;
        let mut label = String::new();
        if pos < maximum && self.src[pos] == '[' {
            let start = pos + 1;
            match self.parse_link_label(pos, false) {
                Some(end) => {
                    label = text(&self.src[start..end]);
                    pos = end + 1;
                }
                None => pos = label_end + 1,
            }
        } else {
            pos = label_end + 1;
        }
        if label.is_empty() {
            label = text(&self.src[label_start..label_end]);
        }
        let found = references.get(&normalize_reference(&label))?;
        Some((found.href.clone(), found.title.clone(), pos))
    }

    fn link(&mut self, silent: bool) -> bool {
        let old_pos = self.pos;
        let maximum = self.pos_max;
        if self.src[self.pos] != '[' {
            return false;
        }
        let label_start = self.pos + 1;
        let Some(label_end) = self.parse_link_label(self.pos, true) else { return false };
        let mut pos = label_end + 1;
        let mut href = String::new();
        let mut title = String::new();
        let mut parse_reference = true;
        if pos < maximum && self.src[pos] == '(' {
            parse_reference = false;
            pos = self.skip_link_space(pos + 1, maximum);
            if pos >= maximum {
                return false;
            }
            let dest = parse_link_destination(self.src, pos, self.pos_max);
            if dest.ok {
                href = url::normalize_link(&dest.text);
                if url::validate_link(&href) {
                    pos = dest.pos;
                } else {
                    href = String::new();
                }
                let start = pos;
                pos = self.skip_link_space(pos, maximum);
                let res = parse_link_title(self.src, pos, self.pos_max, None);
                if pos < maximum && start != pos && res.ok {
                    title = res.text;
                    pos = self.skip_link_space(res.pos, maximum);
                }
            }
            if pos >= maximum || self.src[pos] != ')' {
                parse_reference = true;
            }
            pos += 1;
        }
        if parse_reference {
            if self.env.references.is_none() {
                return false;
            }
            match self.reference(label_start, label_end, pos) {
                Some((h, t, end)) => {
                    href = h;
                    title = t;
                    pos = end;
                }
                None => {
                    self.pos = old_pos;
                    return false;
                }
            }
        }
        if !silent {
            self.pos = label_start;
            self.pos_max = label_end;
            let i = self.push("link_open", "a", 1);
            self.tokens[i].attrs = vec![("href", Attr::Text(href))];
            if !title.is_empty() {
                self.tokens[i].set_attr("title", Attr::Text(title));
            }
            self.link_level += 1;
            self.tokenize();
            self.link_level -= 1;
            self.push("link_close", "a", -1);
        }
        self.pos = pos;
        self.pos_max = maximum;
        true
    }

    fn image(&mut self, silent: bool) -> bool {
        let old_pos = self.pos;
        let maximum = self.pos_max;
        if self.src[self.pos] != '!' {
            return false;
        }
        if self.pos + 1 < self.pos_max && self.src[self.pos + 1] != '[' {
            return false;
        }
        let label_start = self.pos + 2;
        let Some(label_end) = self.parse_link_label(self.pos + 1, false) else { return false };
        let mut pos = label_end + 1;
        let mut href = String::new();
        let title;
        if pos < maximum && self.src[pos] == '(' {
            pos = self.skip_link_space(pos + 1, maximum);
            if pos >= maximum {
                return false;
            }
            let dest = parse_link_destination(self.src, pos, self.pos_max);
            if dest.ok {
                href = url::normalize_link(&dest.text);
                if url::validate_link(&href) {
                    pos = dest.pos;
                } else {
                    href = String::new();
                }
            }
            let start = pos;
            pos = self.skip_link_space(pos, maximum);
            let res = parse_link_title(self.src, pos, self.pos_max, None);
            if pos < maximum && start != pos && res.ok {
                title = res.text;
                pos = self.skip_link_space(res.pos, maximum);
            } else {
                title = String::new();
            }
            if pos >= maximum || self.src[pos] != ')' {
                self.pos = old_pos;
                return false;
            }
            pos += 1;
        } else {
            if self.env.references.is_none() {
                return false;
            }
            match self.reference(label_start, label_end, pos) {
                Some((h, t, end)) => {
                    href = h;
                    title = t;
                    pos = end;
                }
                None => {
                    self.pos = old_pos;
                    return false;
                }
            }
        }
        if !silent {
            let content = &self.src[label_start..label_end];
            let children = parse(content, self.html, self.env);
            let i = self.push("image", "img", 0);
            let token = &mut self.tokens[i];
            token.attrs = vec![("src", Attr::Text(href)), ("alt", Attr::Text(String::new()))];
            token.children = if children.is_empty() { None } else { Some(children) };
            token.content = text(content);
            if !title.is_empty() {
                token.set_attr("title", Attr::Text(title));
            }
        }
        self.pos = pos;
        self.pos_max = maximum;
        true
    }

    fn autolink(&mut self, silent: bool) -> bool {
        let mut pos = self.pos;
        if self.src[pos] != '<' {
            return false;
        }
        let start = self.pos;
        loop {
            pos += 1;
            if pos >= self.pos_max {
                return false;
            }
            match self.src[pos] {
                '<' => return false,
                '>' => break,
                _ => {}
            }
        }
        let link = text(&self.src[start + 1..pos]);
        let full = if autolink_url().search(&link).is_some() {
            url::normalize_link(&link)
        } else if email().search(&link).is_some() {
            url::normalize_link(&format!("mailto:{link}"))
        } else {
            return false;
        };
        if !url::validate_link(&full) {
            return false;
        }
        if !silent {
            let i = self.push("link_open", "a", 1);
            let token = &mut self.tokens[i];
            token.attrs = vec![("href", Attr::Text(full))];
            token.markup = "autolink".into();
            token.info = "auto".into();
            let i = self.push("text", "", 0);
            self.tokens[i].content = url::normalize_link_text(&link);
            let i = self.push("link_close", "a", -1);
            self.tokens[i].markup = "autolink".into();
            self.tokens[i].info = "auto".into();
        }
        self.pos += pos - start + 1;
        true
    }

    /// `html_terminator_last(term)`: where `term` last starts in the whole source.
    fn last(&mut self, term: &'static str) -> i64 {
        if let Some(found) = self.html_terms.get(term) {
            return found.map_or(-1, |p| p as i64);
        }
        let needle: Vec<char> = term.chars().collect();
        let found = self.src.windows(needle.len()).rposition(|w| w == needle.as_slice());
        self.html_terms.insert(term, found);
        found.map_or(-1, |p| p as i64)
    }

    fn html_inline(&mut self, silent: bool) -> bool {
        let pos = self.pos;
        if !self.html || self.src[pos] != '<' || pos + 2 >= self.pos_max {
            return false;
        }
        let c = self.src[pos + 1];
        if c != '!' && c != '?' && c != '/' && !c.is_ascii_alphabetic() {
            return false;
        }
        let starts = |s: &str| s.chars().enumerate().all(|(i, x)| self.src.get(pos + i) == Some(&x));
        let at = pos as i64;
        if starts("<!--") {
            if self.last(">") < at + 4 {
                return false;
            }
            if !starts("<!-->") && !starts("<!--->") && self.last("-->") < at + 4 {
                return false;
            }
        } else if starts("<![CDATA[") {
            if self.last("]]>") < at + 9 {
                return false;
            }
        } else if c == '?' {
            if self.last("?>") < at + 2 {
                return false;
            }
        } else if c == '!' {
            if self.last(">") < at + 3 {
                return false;
            }
        } else if self.last(">") < at + 2 {
            return false;
        }
        let Some(found) = html_tag().match_at(self.src, pos) else { return false };
        let length = found.end() - found.start();
        if !silent {
            let content = text(&self.src[pos..pos + length]);
            if is_link_open(&content) {
                self.link_level += 1;
            }
            if is_link_close(&content) {
                self.link_level -= 1;
            }
            let i = self.push("html_inline", "", 0);
            self.tokens[i].content = content;
        }
        self.pos += length;
        true
    }

    fn entity(&mut self, silent: bool) -> bool {
        let pos = self.pos;
        if self.src[pos] != '&' || pos + 1 >= self.pos_max {
            return false;
        }
        let rest = &self.src[pos + 1..];
        let (content, length) = if rest[0] == '#' {
            // &#((?:x[a-f0-9]{1,6}|[0-9]{1,7}));
            let (digits, radix, skip) = if matches!(rest.get(1), Some('x' | 'X')) {
                (rest[2..].iter().take_while(|c| c.is_ascii_hexdigit()).count(), 16, 2)
            } else {
                (rest[1..].iter().take_while(|c| c.is_ascii_digit()).count(), 10, 1)
            };
            let limit = if radix == 16 { 6 } else { 7 };
            if digits == 0 || digits > limit || rest.get(skip + digits) != Some(&';') {
                return false;
            }
            let code = u64::from_str_radix(&text(&rest[skip..skip + digits]), radix).unwrap_or(0);
            let c = if is_valid_entity_code(code) { from_code_point(code) } else { '\u{FFFD}' };
            (c.to_string(), 1 + skip + digits + 1)
        } else {
            // &([a-z][a-z0-9]{1,31}); with the name a known entity
            if !rest[0].is_ascii_alphabetic() {
                return false;
            }
            let run = rest[1..].iter().take_while(|c| c.is_ascii_alphanumeric()).count();
            if !(1..=31).contains(&run) || rest.get(1 + run) != Some(&';') {
                return false;
            }
            match entity(&text(&rest[..1 + run])) {
                Some(found) => (found.to_string(), 1 + 1 + run + 1),
                None => return false,
            }
        };
        if !silent {
            let markup = text(&self.src[pos..pos + length]);
            let i = self.push("text_special", "", 0);
            let token = &mut self.tokens[i];
            token.content = content;
            token.markup = markup;
            token.info = "entity".into();
        }
        self.pos += length;
        true
    }

    // ── second pass ─────────────────────────────────────────────────────────────────────────────────

    /// Run `f` on the top-level delimiters, then on each opening token's own list, in token order.
    fn for_each_list(&mut self, f: fn(&mut Self, usize)) {
        f(self, self.delimiters);
        let metas: Vec<usize> = self.tokens_meta.iter().flatten().copied().collect();
        for list in metas {
            f(self, list);
        }
    }

    /// balance_pairs' `processDelimiters`.
    fn balance_pairs(&mut self, list: usize) {
        let delimiters = &mut self.lists[list];
        if delimiters.is_empty() {
            return;
        }
        let mut openers_bottom: HashMap<char, [i64; 6]> = HashMap::new();
        let maximum = delimiters.len() as i64;
        let mut header_idx: i64 = 0;
        let mut last_token_idx: i64 = -2;
        let mut jumps: Vec<i64> = Vec::new();
        let mut closer_idx: i64 = 0;
        while closer_idx < maximum {
            let ci = closer_idx as usize;
            jumps.push(0);
            if delimiters[header_idx as usize].marker != delimiters[ci].marker
                || last_token_idx != delimiters[ci].token - 1
            {
                header_idx = closer_idx;
            }
            last_token_idx = delimiters[ci].token;
            if !delimiters[ci].close {
                closer_idx += 1;
                continue;
            }
            let marker = delimiters[ci].marker;
            let bottom = openers_bottom.entry(marker).or_insert([-1; 6]);
            let slot = |d: &Delimiter| (if d.open { 3 } else { 0 }) + d.length.rem_euclid(3) as usize;
            let min_opener_idx = bottom[slot(&delimiters[ci])];
            let mut opener_idx = header_idx - jumps[header_idx as usize] - 1;
            let mut new_min_opener_idx = opener_idx;
            while opener_idx > min_opener_idx {
                let oi = opener_idx as usize;
                if delimiters[oi].marker != marker {
                    opener_idx -= jumps[oi] + 1;
                    continue;
                }
                if delimiters[oi].open && delimiters[oi].end < 0 {
                    let (opener, closer) = (&delimiters[oi], &delimiters[ci]);
                    let odd_match = (opener.close || closer.open)
                        && (opener.length + closer.length).rem_euclid(3) == 0
                        && (opener.length.rem_euclid(3) != 0 || closer.length.rem_euclid(3) != 0);
                    if !odd_match {
                        let last_jump = if oi > 0 && !delimiters[oi - 1].open { jumps[oi - 1] + 1 } else { 0 };
                        jumps[ci] = closer_idx - opener_idx + last_jump;
                        jumps[oi] = last_jump;
                        delimiters[ci].open = false;
                        delimiters[oi].end = closer_idx;
                        delimiters[oi].close = false;
                        new_min_opener_idx = -1;
                        last_token_idx = -2;
                        break;
                    }
                }
                opener_idx -= jumps[oi] + 1;
            }
            if new_min_opener_idx != -1 {
                let s = slot(&delimiters[ci]);
                openers_bottom.get_mut(&marker).expect("set above")[s] = new_min_opener_idx;
            }
            closer_idx += 1;
        }
    }

    fn strikethrough_post(&mut self, list: usize) {
        let mut lone_markers = Vec::new();
        let count = self.lists[list].len();
        for i in 0..count {
            let (marker, start_token, end) = {
                let d = &self.lists[list][i];
                (d.marker, d.token as usize, d.end)
            };
            if marker != '~' || end == -1 {
                continue;
            }
            let end_token = self.lists[list][end as usize].token as usize;
            let markup = self.tokens[start_token].content.clone();
            let token = &mut self.tokens[start_token];
            token.kind = "s_open";
            token.tag = "s";
            token.nesting = 1;
            token.markup = markup.clone();
            token.content = String::new();
            let token = &mut self.tokens[end_token];
            token.kind = "s_close";
            token.tag = "s";
            token.nesting = -1;
            token.markup = markup;
            token.content = String::new();
            let before = &self.tokens[end_token - 1];
            if before.kind == "text" && before.content == "~" {
                lone_markers.push(end_token - 1);
            }
        }
        while let Some(i) = lone_markers.pop() {
            let mut j = i + 1;
            while j < self.tokens.len() && self.tokens[j].kind == "s_close" {
                j += 1;
            }
            j -= 1;
            if i != j {
                self.tokens.swap(i, j);
            }
        }
    }

    fn emphasis_post(&mut self, list: usize) {
        let delimiters = &self.lists[list];
        let mut i = delimiters.len() as i64 - 1;
        while i >= 0 {
            let d = &delimiters[i as usize];
            if (d.marker != '_' && d.marker != '*') || d.end == -1 {
                i -= 1;
                continue;
            }
            let end = &delimiters[d.end as usize];
            let is_strong = i > 0 && {
                let prev = &delimiters[i as usize - 1];
                prev.end == d.end + 1
                    && prev.marker == d.marker
                    && prev.token == d.token - 1
                    && delimiters[(d.end + 1) as usize].token == end.token + 1
            };
            let marker = d.marker.to_string();
            let markup = if is_strong { marker.repeat(2) } else { marker };
            let token = &mut self.tokens[d.token as usize];
            token.kind = if is_strong { "strong_open" } else { "em_open" };
            token.tag = if is_strong { "strong" } else { "em" };
            token.nesting = 1;
            token.markup = markup.clone();
            token.content = String::new();
            let token = &mut self.tokens[end.token as usize];
            token.kind = if is_strong { "strong_close" } else { "em_close" };
            token.tag = if is_strong { "strong" } else { "em" };
            token.nesting = -1;
            token.markup = markup;
            token.content = String::new();
            if is_strong {
                self.tokens[delimiters[i as usize - 1].token as usize].content = String::new();
                self.tokens[delimiters[(d.end + 1) as usize].token as usize].content = String::new();
                i -= 1;
            }
            i -= 1;
        }
    }

    fn fragments_join(&mut self) {
        let mut level = 0i64;
        for token in self.tokens.iter_mut() {
            if token.nesting < 0 {
                level -= 1;
            }
            token.level = level;
            if token.nesting > 0 {
                level += 1;
            }
        }
        // A run of text becomes its last token holding the run's text, merged in place.
        self.tokens.dedup_by(|next, kept| {
            let merge = next.kind == "text" && kept.kind == "text";
            if merge {
                let mut content = std::mem::take(&mut kept.content);
                content.push_str(&next.content);
                std::mem::swap(kept, next);
                kept.content = content;
            }
            merge
        });
    }
}
