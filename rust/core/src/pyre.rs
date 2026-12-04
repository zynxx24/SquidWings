//! Python's `re` for str patterns, ported from CPython 3.14: `Lib/re/_parser.py` (parsing), `Lib/re/_compiler.py`
//! (code generation, character-set building with its case folding) and `Modules/_sre/sre_lib.h` (the matcher).
//!
//! Ported code that used `re` must find the same matches, the same group spans and the same `sub`/`split`/
//! `findall` results, so this is the same machine, not a lookalike: the same opcodes, the same backtracking
//! order, the same mark bookkeeping (`lastmark`, MARK_PUSH/POP, zero-width repeat protection), the same
//! `must_advance` rule between successive matches, and the same case folding (`_sre.unicode_tolower`,
//! `_PyUnicode_ToUppercase`, `_sre.unicode_iscased`, `_EXTRA_CASES`; tables in pyre_tables.rs generated from
//! Python). Like `_sre`, the matcher keeps its frames on a heap stack, so long inputs do not overflow the
//! native stack.
//!
//! Positions are in characters (code points), as in Python. Not supported (none of the ported code uses them):
//! LOCALE, VERBOSE, ASCII, atomic groups, possessive repeats and conditional groups; they are rejected.

use crate::pyre_tables::{CASED, EXTRA_CASES, LOWER, UPPER};
use crate::pytext;
use std::collections::HashMap;

pub const IGNORECASE: u32 = 2;
pub const LOCALE: u32 = 4;
pub const MULTILINE: u32 = 8;
pub const DOTALL: u32 = 16;
pub const UNICODE: u32 = 32;
pub const VERBOSE: u32 = 64;
pub const ASCII: u32 = 256;
const MAXREPEAT: u32 = u32::MAX;
const MAXGROUPS: usize = (u32::MAX / 2) as usize;

/// `re.error`: the message Python gives and where in the pattern.
#[derive(Clone, Debug, PartialEq)]
pub struct Error {
    pub msg: String,
    pub pos: Option<usize>,
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self.pos {
            Some(p) => write!(f, "{} at position {p}", self.msg),
            None => f.write_str(&self.msg),
        }
    }
}

fn err(msg: impl Into<String>, pos: usize) -> Error {
    Error { msg: msg.into(), pos: Some(pos) }
}

// ── case folding, exactly as _sre ─────────────────────────────────────────────

fn table_lookup(table: &[(u32, u32)], c: u32) -> u32 {
    table.binary_search_by_key(&c, |e| e.0).map_or(c, |i| table[i].1)
}

/// `sre_lower_unicode`: the first character of the full lowercase mapping.
pub fn lower(c: u32) -> u32 {
    if c < 128 {
        return if (b'A' as u32..=b'Z' as u32).contains(&c) { c + 32 } else { c };
    }
    table_lookup(&LOWER, c)
}

/// `sre_upper_unicode`.
fn upper(c: u32) -> u32 {
    table_lookup(&UPPER, c)
}

fn iscased(c: u32) -> bool {
    if c < 128 {
        return (c as u8).is_ascii_alphabetic();
    }
    let i = CASED.partition_point(|r| r.1 < c);
    i < CASED.len() && CASED[i].0 <= c
}

fn fixes(c: u32) -> Option<&'static [u32]> {
    EXTRA_CASES.binary_search_by_key(&c, |e| e.0).ok().map(|i| EXTRA_CASES[i].1)
}

// ── parsed form (_parser.py) ──────────────────────────────────────────────────

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Cat {
    Digit,
    NotDigit,
    Space,
    NotSpace,
    Word,
    NotWord,
}

impl Cat {
    fn negated(self) -> Cat {
        match self {
            Cat::Digit => Cat::NotDigit,
            Cat::NotDigit => Cat::Digit,
            Cat::Space => Cat::NotSpace,
            Cat::NotSpace => Cat::Space,
            Cat::Word => Cat::NotWord,
            Cat::NotWord => Cat::Word,
        }
    }

    fn test(self, c: u32) -> bool {
        match self {
            Cat::Digit => is_digit(c),
            Cat::NotDigit => !is_digit(c),
            Cat::Space => is_space(c),
            Cat::NotSpace => !is_space(c),
            Cat::Word => is_word(c),
            Cat::NotWord => !is_word(c),
        }
    }
}

/// `\d`: `str.isdecimal`.
fn is_digit(c: u32) -> bool {
    if c < 128 {
        return (c as u8).is_ascii_digit();
    }
    char::from_u32(c).is_some_and(pytext::is_decimal)
}

/// `\s`: `str.isspace` (on ASCII: tab to carriage return, the separators 0x1c to 0x1f, and space).
fn is_space(c: u32) -> bool {
    if c < 128 {
        return matches!(c, 9..=13 | 28..=32);
    }
    char::from_u32(c).is_some_and(pytext::is_space)
}

/// `\w`: `str.isalnum` or the underscore.
fn is_word(c: u32) -> bool {
    if c < 128 {
        return (c as u8).is_ascii_alphanumeric() || c == b'_' as u32;
    }
    char::from_u32(c).is_some_and(pytext::is_word)
}

#[derive(Clone, Debug, PartialEq, Eq)]
enum SetItem {
    Negate,
    Literal(u32),
    Range(u32, u32),
    Category(Cat),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum At {
    Beginning,
    BeginningLine,
    BeginningString,
    Boundary,
    NonBoundary,
    End,
    EndLine,
    EndString,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Rep {
    Max,
    Min,
    Possessive,
}

#[derive(Clone, Debug, PartialEq)]
enum Item {
    Literal(u32),
    NotLiteral(u32),
    Any,
    In(Vec<SetItem>),
    At(At),
    Branch(Vec<Vec<Item>>),
    Repeat { kind: Rep, min: u32, max: u32, item: Vec<Item> },
    Subpattern { group: Option<usize>, add: u32, del: u32, p: Vec<Item> },
    Assert { behind: bool, p: Vec<Item> },
    AssertNot { behind: bool, p: Vec<Item> },
    GroupRef(usize),
    Failure,
}

const MAXWIDTH: u128 = 1 << 64;

struct ParseState {
    flags: u32,
    groupdict: HashMap<String, usize>,
    groupwidths: Vec<Option<(u128, u128)>>,
    lookbehindgroups: Option<usize>,
}

impl ParseState {
    fn groups(&self) -> usize {
        self.groupwidths.len()
    }

    fn checkgroup(&self, gid: usize) -> bool {
        gid < self.groups() && self.groupwidths[gid].is_some()
    }
}

fn width(items: &[Item], state: &ParseState) -> (u128, u128) {
    let (mut lo, mut hi): (u128, u128) = (0, 0);
    for item in items {
        match item {
            Item::Branch(alts) => {
                let (mut i, mut j) = (MAXWIDTH, 0);
                for alt in alts {
                    let (l, h) = width(alt, state);
                    i = i.min(l);
                    j = j.max(h);
                }
                lo += i;
                hi += j;
            }
            Item::Subpattern { p, .. } => {
                let (i, j) = width(p, state);
                lo += i;
                hi += j;
            }
            Item::Repeat { min, max, item, .. } => {
                let (i, j) = width(item, state);
                lo += i * *min as u128;
                if *max == MAXREPEAT && j > 0 {
                    hi = MAXWIDTH;
                } else {
                    hi += j * *max as u128;
                }
            }
            Item::Literal(_) | Item::NotLiteral(_) | Item::Any | Item::In(_) => {
                lo += 1;
                hi += 1;
            }
            Item::GroupRef(g) => {
                let (i, j) = state.groupwidths[*g].unwrap_or((0, 0));
                lo += i;
                hi += j;
            }
            _ => {}
        }
        lo = lo.min(MAXWIDTH);
        hi = hi.min(MAXWIDTH);
    }
    (lo.min(MAXWIDTH), hi.min(MAXWIDTH))
}

/// `Tokenizer`: `next` is one character, or a backslash and the character after it.
struct Tokenizer {
    chars: Vec<char>,
    index: usize,
    next: Option<String>,
}

impl Tokenizer {
    fn new(pattern: &str) -> Result<Tokenizer, Error> {
        let mut t = Tokenizer { chars: pattern.chars().collect(), index: 0, next: None };
        t.advance()?;
        Ok(t)
    }

    fn advance(&mut self) -> Result<(), Error> {
        let Some(&c) = self.chars.get(self.index) else {
            self.next = None;
            return Ok(());
        };
        let mut token = c.to_string();
        let mut index = self.index;
        if c == '\\' {
            index += 1;
            match self.chars.get(index) {
                Some(&d) => token.push(d),
                None => return Err(err("bad escape (end of pattern)", self.chars.len() - 1)),
            }
        }
        self.index = index + 1;
        self.next = Some(token);
        Ok(())
    }

    fn next_is(&self, s: &str) -> bool {
        self.next.as_deref() == Some(s)
    }

    fn next_in(&self, set: &str) -> bool {
        self.next.as_deref().is_some_and(|n| n.chars().count() == 1 && set.contains(n))
    }

    fn matches(&mut self, s: &str) -> Result<bool, Error> {
        if self.next_is(s) {
            self.advance()?;
            Ok(true)
        } else {
            Ok(false)
        }
    }

    fn get(&mut self) -> Result<Option<String>, Error> {
        let this = self.next.take();
        self.advance()?;
        Ok(this)
    }

    fn getwhile(&mut self, n: usize, set: &str) -> Result<String, Error> {
        let mut out = String::new();
        for _ in 0..n {
            if !self.next_in(set) {
                break;
            }
            out.push_str(self.next.as_deref().unwrap_or(""));
            self.advance()?;
        }
        Ok(out)
    }

    fn getuntil(&mut self, terminator: &str, name: &str) -> Result<String, Error> {
        let mut out = String::new();
        loop {
            let c = self.next.clone();
            self.advance()?;
            match c {
                None => {
                    return Err(if out.is_empty() {
                        err(format!("missing {name}"), self.tell())
                    } else {
                        err(format!("missing {terminator}, unterminated name"), self.tell() - out.chars().count())
                    });
                }
                Some(c) if c == terminator => {
                    if out.is_empty() {
                        return Err(err(format!("missing {name}"), self.tell() - 1));
                    }
                    return Ok(out);
                }
                Some(c) => out.push_str(&c),
            }
        }
    }

    fn tell(&self) -> usize {
        self.index - self.next.as_ref().map_or(0, |n| n.chars().count())
    }

    fn seek(&mut self, index: usize) -> Result<(), Error> {
        self.index = index;
        self.advance()
    }

    fn error(&self, msg: impl Into<String>, offset: usize) -> Error {
        err(msg, self.tell().saturating_sub(offset))
    }
}

const SPECIAL: &str = ".\\[{()*+?^$|";
const DIGITS: &str = "0123456789";
const OCTDIGITS: &str = "01234567";
const HEXDIGITS: &str = "0123456789abcdefABCDEF";

fn first(s: &str) -> char {
    s.chars().next().unwrap_or('\0')
}

fn second(s: &str) -> char {
    s.chars().nth(1).unwrap_or('\0')
}

fn escape_code(escape: &str) -> Option<u32> {
    Some(match escape {
        "\\a" => 7,
        "\\b" => 8,
        "\\f" => 12,
        "\\n" => 10,
        "\\r" => 13,
        "\\t" => 9,
        "\\v" => 11,
        "\\\\" => 92,
        _ => return None,
    })
}

fn category(escape: &str) -> Option<Item> {
    Some(match escape {
        "\\A" => Item::At(At::BeginningString),
        "\\b" => Item::At(At::Boundary),
        "\\B" => Item::At(At::NonBoundary),
        "\\d" => Item::In(vec![SetItem::Category(Cat::Digit)]),
        "\\D" => Item::In(vec![SetItem::Category(Cat::NotDigit)]),
        "\\s" => Item::In(vec![SetItem::Category(Cat::Space)]),
        "\\S" => Item::In(vec![SetItem::Category(Cat::NotSpace)]),
        "\\w" => Item::In(vec![SetItem::Category(Cat::Word)]),
        "\\W" => Item::In(vec![SetItem::Category(Cat::NotWord)]),
        "\\z" | "\\Z" => Item::At(At::EndString),
        _ => return None,
    })
}

/// The \x, \u, \U escapes shared by both escape readers; None when `c` is not one of them.
fn hex_escape(source: &mut Tokenizer, escape: &mut String, c: char) -> Result<Option<u32>, Error> {
    let digits = match c {
        'x' => 2,
        'u' => 4,
        'U' => 8,
        _ => return Ok(None),
    };
    escape.push_str(&source.getwhile(digits, HEXDIGITS)?);
    if escape.chars().count() != digits + 2 {
        return Err(source.error(format!("incomplete escape {escape}"), escape.chars().count()));
    }
    let value = u32::from_str_radix(&escape[2..], 16).unwrap_or(u32::MAX);
    if c == 'U' && char::from_u32(value).is_none() && value > 0x10ffff {
        return Err(source.error(format!("bad escape {escape}"), escape.chars().count()));
    }
    Ok(Some(value))
}

fn class_escape(source: &mut Tokenizer, escape: &str) -> Result<SetItemOrIn, Error> {
    if let Some(code) = escape_code(escape) {
        return Ok(SetItemOrIn::Literal(code));
    }
    if let Some(Item::In(items)) = category(escape) {
        return Ok(SetItemOrIn::In(items));
    }
    let mut escape = escape.to_string();
    let c = second(&escape);
    if let Some(v) = hex_escape(source, &mut escape, c)? {
        return Ok(SetItemOrIn::Literal(v));
    }
    if c == 'N' {
        return Err(source.error("\\N{...} escapes are not supported", escape.chars().count()));
    }
    if OCTDIGITS.contains(c) {
        escape.push_str(&source.getwhile(2, OCTDIGITS)?);
        let v = u32::from_str_radix(&escape[1..], 8).unwrap_or(0);
        if v > 0o377 {
            return Err(
                source.error(format!("octal escape value {escape} outside of range 0-0o377"), escape.chars().count())
            );
        }
        return Ok(SetItemOrIn::Literal(v));
    }
    if !DIGITS.contains(c) && escape.chars().count() == 2 {
        if c.is_ascii_alphabetic() {
            return Err(source.error(format!("bad escape {escape}"), escape.chars().count()));
        }
        return Ok(SetItemOrIn::Literal(c as u32));
    }
    Err(source.error(format!("bad escape {escape}"), escape.chars().count()))
}

enum SetItemOrIn {
    Literal(u32),
    In(Vec<SetItem>),
}

fn escape_item(source: &mut Tokenizer, escape: &str, state: &ParseState) -> Result<Item, Error> {
    if let Some(item) = category(escape) {
        return Ok(item);
    }
    if let Some(code) = escape_code(escape) {
        return Ok(Item::Literal(code));
    }
    let mut escape = escape.to_string();
    let c = second(&escape);
    if let Some(v) = hex_escape(source, &mut escape, c)? {
        return Ok(Item::Literal(v));
    }
    if c == 'N' {
        return Err(source.error("\\N{...} escapes are not supported", escape.chars().count()));
    }
    if c == '0' {
        escape.push_str(&source.getwhile(2, OCTDIGITS)?);
        return Ok(Item::Literal(u32::from_str_radix(&escape[1..], 8).unwrap_or(0)));
    }
    if DIGITS.contains(c) {
        if source.next_in(DIGITS) {
            escape.push_str(&source.get()?.unwrap_or_default());
            let chars: Vec<char> = escape.chars().collect();
            if OCTDIGITS.contains(chars[1]) && OCTDIGITS.contains(chars[2]) && source.next_in(OCTDIGITS) {
                escape.push_str(&source.get()?.unwrap_or_default());
                let v = u32::from_str_radix(&escape[1..], 8).unwrap_or(0);
                if v > 0o377 {
                    return Err(source.error(
                        format!("octal escape value {escape} outside of range 0-0o377"),
                        escape.chars().count(),
                    ));
                }
                return Ok(Item::Literal(v));
            }
        }
        let group: usize = escape[1..].parse().unwrap_or(usize::MAX);
        if group < state.groups() {
            if !state.checkgroup(group) {
                return Err(source.error("cannot refer to an open group", escape.chars().count()));
            }
            checklookbehindgroup(state, group, source)?;
            return Ok(Item::GroupRef(group));
        }
        return Err(source.error(format!("invalid group reference {group}"), escape.chars().count() - 1));
    }
    if escape.chars().count() == 2 {
        if c.is_ascii_alphabetic() {
            return Err(source.error(format!("bad escape {escape}"), escape.chars().count()));
        }
        return Ok(Item::Literal(c as u32));
    }
    Err(source.error(format!("bad escape {escape}"), escape.chars().count()))
}

fn checklookbehindgroup(state: &ParseState, gid: usize, source: &Tokenizer) -> Result<(), Error> {
    if let Some(lb) = state.lookbehindgroups {
        if !state.checkgroup(gid) {
            return Err(source.error("cannot refer to an open group", 0));
        }
        if gid >= lb {
            return Err(source.error("cannot refer to group defined in the same lookbehind subpattern", 0));
        }
    }
    Ok(())
}

fn uniq<T: PartialEq + Clone>(items: Vec<T>) -> Vec<T> {
    let mut out: Vec<T> = Vec::with_capacity(items.len());
    for item in items {
        if !out.contains(&item) {
            out.push(item);
        }
    }
    out
}

fn same_simple(a: &Item, b: &Item) -> bool {
    match (a, b) {
        (Item::Literal(x), Item::Literal(y)) | (Item::NotLiteral(x), Item::NotLiteral(y)) => x == y,
        (Item::Any, Item::Any) | (Item::Failure, Item::Failure) => true,
        (Item::In(x), Item::In(y)) => x == y,
        (Item::At(x), Item::At(y)) => x == y,
        (Item::GroupRef(x), Item::GroupRef(y)) => x == y,
        _ => false,
    }
}

fn parse_sub(source: &mut Tokenizer, state: &mut ParseState, nested: usize) -> Result<Vec<Item>, Error> {
    let mut items: Vec<Vec<Item>> = Vec::new();
    loop {
        let first = nested == 0 && items.is_empty();
        items.push(parse_one(source, state, nested + 1, first)?);
        if !source.matches("|")? {
            break;
        }
    }
    if items.len() == 1 {
        return Ok(items.pop().unwrap_or_default());
    }
    let mut out = Vec::new();
    // a prefix every alternative shares moves out of the branch (items holding a subpattern compare by
    // identity in Python, so they never count as shared)
    while let Some(prefix) = items[0].first().cloned() {
        if !items.iter().all(|i| i.first().is_some_and(|f| same_simple(f, &prefix))) {
            break;
        }
        for item in &mut items {
            item.remove(0);
        }
        out.push(prefix);
    }
    // a branch of single characters is a character set
    let mut set = Vec::new();
    let mut all_chars = true;
    for item in &items {
        if item.len() != 1 {
            all_chars = false;
            break;
        }
        match &item[0] {
            Item::Literal(c) => set.push(SetItem::Literal(*c)),
            Item::In(av) if av.first() != Some(&SetItem::Negate) => set.extend(av.iter().cloned()),
            _ => {
                all_chars = false;
                break;
            }
        }
    }
    if all_chars {
        out.push(Item::In(uniq(set)));
    } else {
        out.push(Item::Branch(items));
    }
    Ok(out)
}

fn parse_flags(source: &mut Tokenizer, state: &mut ParseState, mut ch: String) -> Result<Option<(u32, u32)>, Error> {
    let flag_of = |c: &str| -> Option<u32> {
        Some(match c {
            "i" => IGNORECASE,
            "L" => LOCALE,
            "m" => MULTILINE,
            "s" => DOTALL,
            "x" => VERBOSE,
            "a" => ASCII,
            "u" => UNICODE,
            _ => return None,
        })
    };
    let (mut add, mut del) = (0u32, 0u32);
    if ch != "-" {
        loop {
            if ch == "L" {
                return Err(source.error("bad inline flags: cannot use 'L' flag with a str pattern", 0));
            }
            let flag = flag_of(&ch).unwrap_or(0);
            add |= flag;
            let type_flags = ASCII | LOCALE | UNICODE;
            if flag & type_flags != 0 && add & type_flags != flag {
                return Err(source.error("bad inline flags: flags 'a', 'u' and 'L' are incompatible", 0));
            }
            ch = match source.get()? {
                Some(c) => c,
                None => return Err(source.error("missing -, : or )", 0)),
            };
            if ch == ")" || ch == "-" || ch == ":" {
                break;
            }
            if flag_of(&ch).is_none() {
                let alpha = ch.chars().count() == 1 && first(&ch).is_alphabetic();
                return Err(source.error(if alpha { "unknown flag" } else { "missing -, : or )" }, ch.chars().count()));
            }
        }
    }
    if ch == ")" {
        state.flags |= add;
        return Ok(None);
    }
    if ch == "-" {
        ch = match source.get()? {
            Some(c) => c,
            None => return Err(source.error("missing flag", 0)),
        };
        if flag_of(&ch).is_none() {
            let alpha = ch.chars().count() == 1 && first(&ch).is_alphabetic();
            return Err(source.error(if alpha { "unknown flag" } else { "missing flag" }, ch.chars().count()));
        }
        loop {
            let flag = flag_of(&ch).unwrap_or(0);
            if flag & (ASCII | LOCALE | UNICODE) != 0 {
                return Err(source.error("bad inline flags: cannot turn off flags 'a', 'u' and 'L'", 0));
            }
            del |= flag;
            ch = match source.get()? {
                Some(c) => c,
                None => return Err(source.error("missing :", 0)),
            };
            if ch == ":" {
                break;
            }
            if flag_of(&ch).is_none() {
                let alpha = ch.chars().count() == 1 && first(&ch).is_alphabetic();
                return Err(source.error(if alpha { "unknown flag" } else { "missing :" }, ch.chars().count()));
            }
        }
    }
    if add & del != 0 {
        return Err(source.error("bad inline flags: flag turned on and off", 1));
    }
    Ok(Some((add, del)))
}

fn parse_one(
    source: &mut Tokenizer,
    state: &mut ParseState,
    nested: usize,
    first_item: bool,
) -> Result<Vec<Item>, Error> {
    let mut sub: Vec<Item> = Vec::new();
    while let Some(this) = source.next.clone() {
        if this == "|" || this == ")" {
            break;
        }
        source.get()?;
        if this.starts_with('\\') {
            sub.push(escape_item(source, &this, state)?);
        } else if !SPECIAL.contains(first(&this)) {
            sub.push(Item::Literal(first(&this) as u32));
        } else if this == "[" {
            let here = source.tell() - 1;
            let mut set: Vec<SetItem> = Vec::new();
            let negate = source.matches("^")?;
            loop {
                let Some(this) = source.get()? else {
                    return Err(err("unterminated character set", here));
                };
                if this == "]" && !set.is_empty() {
                    break;
                }
                let code1 = if this.starts_with('\\') {
                    class_escape(source, &this)?
                } else {
                    SetItemOrIn::Literal(first(&this) as u32)
                };
                if source.matches("-")? {
                    let Some(that) = source.get()? else {
                        return Err(err("unterminated character set", here));
                    };
                    if that == "]" {
                        match code1 {
                            SetItemOrIn::In(items) => set.push(items[0].clone()),
                            SetItemOrIn::Literal(c) => set.push(SetItem::Literal(c)),
                        }
                        set.push(SetItem::Literal('-' as u32));
                        break;
                    }
                    let code2 = if that.starts_with('\\') {
                        class_escape(source, &that)?
                    } else {
                        SetItemOrIn::Literal(first(&that) as u32)
                    };
                    let bad = || {
                        source_error_at(
                            source,
                            format!("bad character range {this}-{that}"),
                            this.chars().count() + 1 + that.chars().count(),
                        )
                    };
                    let (SetItemOrIn::Literal(lo), SetItemOrIn::Literal(hi)) = (&code1, &code2) else {
                        return Err(bad());
                    };
                    if hi < lo {
                        return Err(bad());
                    }
                    set.push(SetItem::Range(*lo, *hi));
                } else {
                    match code1 {
                        SetItemOrIn::In(items) => set.push(items[0].clone()),
                        SetItemOrIn::Literal(c) => set.push(SetItem::Literal(c)),
                    }
                }
            }
            let mut set = uniq(set);
            if set.len() == 1
                && let SetItem::Literal(c) = set[0]
            {
                sub.push(if negate { Item::NotLiteral(c) } else { Item::Literal(c) });
            } else {
                if negate {
                    set.insert(0, SetItem::Negate);
                }
                sub.push(Item::In(set));
            }
        } else if "*+?{".contains(first(&this)) {
            let here = source.tell();
            let (mut min, mut max) = (0u32, MAXREPEAT);
            match this.as_str() {
                "?" => max = 1,
                "*" => {}
                "+" => min = 1,
                _ => {
                    if source.next_is("}") {
                        sub.push(Item::Literal('{' as u32));
                        continue;
                    }
                    let mut lo = String::new();
                    let mut hi = String::new();
                    while source.next_in(DIGITS) {
                        lo.push_str(&source.get()?.unwrap_or_default());
                    }
                    if source.matches(",")? {
                        while source.next_in(DIGITS) {
                            hi.push_str(&source.get()?.unwrap_or_default());
                        }
                    } else {
                        hi = lo.clone();
                    }
                    if !source.matches("}")? {
                        sub.push(Item::Literal('{' as u32));
                        source.seek(here)?;
                        continue;
                    }
                    if !lo.is_empty() {
                        min = lo
                            .parse::<u64>()
                            .ok()
                            .filter(|v| *v < MAXREPEAT as u64)
                            .ok_or_else(|| Error { msg: "the repetition number is too large".into(), pos: None })?
                            as u32;
                    }
                    if !hi.is_empty() {
                        max = hi
                            .parse::<u64>()
                            .ok()
                            .filter(|v| *v < MAXREPEAT as u64)
                            .ok_or_else(|| Error { msg: "the repetition number is too large".into(), pos: None })?
                            as u32;
                        if max < min {
                            return Err(source.error("min repeat greater than max repeat", source.tell() - here));
                        }
                    }
                }
            }
            let Some(last) = sub.last().cloned() else {
                return Err(source.error("nothing to repeat", source.tell() - here + this.chars().count()));
            };
            if matches!(last, Item::At(_)) {
                return Err(source.error("nothing to repeat", source.tell() - here + this.chars().count()));
            }
            if matches!(last, Item::Repeat { .. }) {
                return Err(source.error("multiple repeat", source.tell() - here + this.chars().count()));
            }
            let item = match last {
                Item::Subpattern { group: None, add: 0, del: 0, p } => p,
                other => vec![other],
            };
            let kind = if source.matches("?")? {
                Rep::Min
            } else if source.matches("+")? {
                Rep::Possessive
            } else {
                Rep::Max
            };
            let n = sub.len();
            sub[n - 1] = Item::Repeat { kind, min, max, item };
        } else if this == "." {
            sub.push(Item::Any);
        } else if this == "(" {
            let start = source.tell() - 1;
            let mut capture = true;
            let mut name: Option<String> = None;
            let (mut add, mut del) = (0u32, 0u32);
            if source.matches("?")? {
                let Some(ch) = source.get()? else {
                    return Err(source.error("unexpected end of pattern", 0));
                };
                if ch == "P" {
                    if source.matches("<")? {
                        let n = source.getuntil(">", "group name")?;
                        check_group_name(source, &n, 1)?;
                        name = Some(n);
                    } else if source.matches("=")? {
                        let n = source.getuntil(")", "group name")?;
                        check_group_name(source, &n, 1)?;
                        let Some(&gid) = state.groupdict.get(&n) else {
                            return Err(
                                source.error(format!("unknown group name {}", pytext::repr(&n)), n.chars().count() + 1)
                            );
                        };
                        if !state.checkgroup(gid) {
                            return Err(source.error("cannot refer to an open group", n.chars().count() + 1));
                        }
                        checklookbehindgroup(state, gid, source)?;
                        sub.push(Item::GroupRef(gid));
                        continue;
                    } else {
                        let Some(ch) = source.get()? else {
                            return Err(source.error("unexpected end of pattern", 0));
                        };
                        return Err(source.error(format!("unknown extension ?P{ch}"), ch.chars().count() + 2));
                    }
                } else if ch == ":" {
                    capture = false;
                } else if ch == "#" {
                    loop {
                        if source.next.is_none() {
                            return Err(source.error("missing ), unterminated comment", source.tell() - start));
                        }
                        if source.get()?.as_deref() == Some(")") {
                            break;
                        }
                    }
                    continue;
                } else if ch == "=" || ch == "!" || ch == "<" {
                    let mut ch = ch;
                    let mut behind = false;
                    let mut saved_lb = None;
                    if ch == "<" {
                        ch = match source.get()? {
                            Some(c) => c,
                            None => return Err(source.error("unexpected end of pattern", 0)),
                        };
                        if ch != "=" && ch != "!" {
                            return Err(source.error(format!("unknown extension ?<{ch}"), ch.chars().count() + 2));
                        }
                        behind = true;
                        saved_lb = Some(state.lookbehindgroups);
                        if state.lookbehindgroups.is_none() {
                            state.lookbehindgroups = Some(state.groups());
                        }
                    }
                    let p = parse_sub(source, state, nested + 1)?;
                    if let Some(None) = saved_lb {
                        state.lookbehindgroups = None;
                    }
                    if !source.matches(")")? {
                        return Err(source.error("missing ), unterminated subpattern", source.tell() - start));
                    }
                    if ch == "=" {
                        sub.push(Item::Assert { behind, p });
                    } else if !p.is_empty() {
                        sub.push(Item::AssertNot { behind, p });
                    } else {
                        sub.push(Item::Failure);
                    }
                    continue;
                } else if ch == "(" {
                    return Err(source.error("conditional groups are not supported", 0));
                } else if ch == ">" {
                    return Err(source.error("atomic groups are not supported", 0));
                } else if "iLmsxau-".contains(first(&ch)) && ch.chars().count() == 1 {
                    match parse_flags(source, state, ch)? {
                        None => {
                            if !first_item || !sub.is_empty() {
                                return Err(source
                                    .error("global flags not at the start of the expression", source.tell() - start));
                            }
                            continue;
                        }
                        Some((a, d)) => {
                            add = a;
                            del = d;
                            capture = false;
                        }
                    }
                } else {
                    return Err(source.error(format!("unknown extension ?{ch}"), ch.chars().count() + 1));
                }
            }
            let group = if capture {
                let gid = state.groups();
                if gid > MAXGROUPS {
                    return Err(source.error("too many groups", 0));
                }
                state.groupwidths.push(None);
                if let Some(n) = &name {
                    if let Some(&og) = state.groupdict.get(n) {
                        return Err(source.error(
                            format!("redefinition of group name {} as group {gid}; was group {og}", pytext::repr(n)),
                            n.chars().count() + 1,
                        ));
                    }
                    state.groupdict.insert(n.clone(), gid);
                }
                Some(gid)
            } else {
                None
            };
            let p = parse_sub(source, state, nested + 1)?;
            if !source.matches(")")? {
                return Err(source.error("missing ), unterminated subpattern", source.tell() - start));
            }
            if let Some(g) = group {
                let w = width(&p, state);
                state.groupwidths[g] = Some(w);
            }
            sub.push(Item::Subpattern { group, add, del, p });
        } else if this == "^" {
            sub.push(Item::At(At::Beginning));
        } else if this == "$" {
            sub.push(Item::At(At::End));
        }
    }
    // non-capturing groups without flags are unpacked into the sequence
    let mut out = Vec::with_capacity(sub.len());
    for item in sub {
        match item {
            Item::Subpattern { group: None, add: 0, del: 0, p } => out.extend(p),
            other => out.push(other),
        }
    }
    Ok(out)
}

fn source_error_at(source: &Tokenizer, msg: String, offset: usize) -> Error {
    source.error(msg, offset)
}

fn check_group_name(source: &Tokenizer, name: &str, offset: usize) -> Result<(), Error> {
    let mut chars = name.chars();
    let ok =
        chars.next().is_some_and(|c| c == '_' || c.is_alphabetic()) && chars.all(|c| c == '_' || c.is_alphanumeric());
    if !ok {
        return Err(
            source.error(format!("bad character in group name {}", pytext::repr(name)), name.chars().count() + offset)
        );
    }
    Ok(())
}

// ── compiled form (_compiler.py) ──────────────────────────────────────────────

mod op {
    pub const FAILURE: u32 = 0;
    pub const SUCCESS: u32 = 1;
    pub const ANY: u32 = 2;
    pub const ANY_ALL: u32 = 3;
    pub const ASSERT: u32 = 4;
    pub const ASSERT_NOT: u32 = 5;
    pub const AT: u32 = 6;
    pub const BRANCH: u32 = 7;
    pub const GROUPREF: u32 = 11;
    pub const GROUPREF_UNI_IGNORE: u32 = 12;
    pub const IN: u32 = 13;
    pub const IN_UNI_IGNORE: u32 = 14;
    pub const JUMP: u32 = 15;
    pub const LITERAL: u32 = 16;
    pub const LITERAL_UNI_IGNORE: u32 = 17;
    pub const MARK: u32 = 18;
    pub const MAX_UNTIL: u32 = 19;
    pub const MIN_UNTIL: u32 = 20;
    pub const NOT_LITERAL: u32 = 21;
    pub const NOT_LITERAL_UNI_IGNORE: u32 = 22;
    pub const REPEAT: u32 = 24;
    pub const REPEAT_ONE: u32 = 25;
    pub const MIN_REPEAT_ONE: u32 = 26;
}

#[derive(Clone, Debug)]
enum Tail {
    Literal(u32),
    Range(u32, u32),
    RangeUniIgnore(u32, u32),
    Category(Cat),
}

/// A compiled character set: membership is `negate XOR (bmp ∋ c or any tail item matches c)`, the meaning of
/// `_optimize_charset`'s output (`c` already lowercased for IN_UNI_IGNORE).
#[derive(Clone, Debug)]
struct CharSet {
    negate: bool,
    bmp: Vec<(u32, u32)>,
    tail: Vec<Tail>,
    /// `contains` for the 128 ASCII characters, worked out once.
    ascii: u128,
}

impl CharSet {
    fn new(negate: bool, bmp: Vec<(u32, u32)>, tail: Vec<Tail>) -> CharSet {
        let mut set = CharSet { negate, bmp, tail, ascii: 0 };
        set.ascii = (0..128u32).filter(|&c| set.lookup(c)).fold(0u128, |m, c| m | (1 << c));
        set
    }

    fn contains(&self, c: u32) -> bool {
        if c < 128 {
            return self.ascii >> c & 1 == 1;
        }
        self.lookup(c)
    }

    fn lookup(&self, c: u32) -> bool {
        let i = self.bmp.partition_point(|r| r.1 < c);
        let found = (i < self.bmp.len() && self.bmp[i].0 <= c)
            || self.tail.iter().any(|t| match *t {
                Tail::Literal(l) => c == l,
                Tail::Range(lo, hi) => lo <= c && c <= hi,
                Tail::RangeUniIgnore(lo, hi) => {
                    (lo <= c && c <= hi) || {
                        let u = upper(c);
                        lo <= u && u <= hi
                    }
                }
                Tail::Category(cat) => cat.test(c),
            });
        found != self.negate
    }
}

enum Built {
    Set(CharSet, bool),
    All,
    Nothing,
}

/// `_optimize_charset` with the case folding of `_compile` (IGNORECASE: lowered, plus `_EXTRA_CASES`).
fn build_set(items: &[SetItem], ignorecase: bool) -> Built {
    let mut negate = false;
    let mut map: Vec<bool> = Vec::new();
    let set_bmp = |map: &mut Vec<bool>, c: u32| {
        if map.is_empty() {
            map.resize(0x10000, false);
        }
        map[c as usize] = true;
    };
    let mut tail: Vec<Tail> = Vec::new();
    let mut hascased = false;
    for item in items {
        match *item {
            SetItem::Negate => negate = true,
            SetItem::Literal(c) => {
                if ignorecase {
                    let lo = lower(c);
                    if lo < 0x10000 {
                        set_bmp(&mut map, lo);
                        if let Some(f) = fixes(lo) {
                            for &k in f {
                                set_bmp(&mut map, k);
                            }
                        }
                        if !hascased && iscased(lo) {
                            hascased = true;
                        }
                    } else {
                        if !hascased && iscased(lo) {
                            hascased = true;
                        }
                        tail.push(Tail::Literal(lo));
                    }
                } else if c < 0x10000 {
                    set_bmp(&mut map, c);
                } else {
                    tail.push(Tail::Literal(c));
                }
            }
            SetItem::Range(a, b) => {
                if ignorecase {
                    let mut overflow = false;
                    for c in a..=b {
                        let lo = lower(c);
                        if lo >= 0x10000 {
                            overflow = true;
                            break;
                        }
                        set_bmp(&mut map, lo);
                        if let Some(f) = fixes(lo) {
                            for &k in f {
                                set_bmp(&mut map, k);
                            }
                        }
                    }
                    if overflow {
                        hascased = true;
                        tail.push(Tail::RangeUniIgnore(a, b));
                    } else if !hascased {
                        hascased = (a..=b).any(iscased);
                    }
                } else {
                    for c in a..=b.min(0xffff) {
                        set_bmp(&mut map, c);
                    }
                    if b >= 0x10000 {
                        tail.push(Tail::Range(a, b));
                    }
                }
            }
            SetItem::Category(cat) => {
                if tail.iter().any(|t| matches!(t, Tail::Category(x) if *x == cat.negated())) {
                    return if negate { Built::Nothing } else { Built::All };
                }
                tail.push(Tail::Category(cat));
            }
        }
    }
    let mut bmp = Vec::new();
    let mut c = 0usize;
    while c < map.len() {
        if map[c] {
            let start = c;
            while c < map.len() && map[c] {
                c += 1;
            }
            bmp.push((start as u32, (c - 1) as u32));
        } else {
            c += 1;
        }
    }
    Built::Set(CharSet::new(negate, bmp, tail), hascased)
}

fn simple(item: &[Item]) -> bool {
    if item.len() != 1 {
        return false;
    }
    match &item[0] {
        Item::Subpattern { group: None, p, .. } => simple(p),
        Item::Literal(_) | Item::NotLiteral(_) | Item::Any | Item::In(_) => true,
        _ => false,
    }
}

struct Compiler {
    code: Vec<u32>,
    sets: Vec<CharSet>,
    groupwidths: Vec<Option<(u128, u128)>>,
    /// Where each REPEAT_ONE / MIN_REPEAT_ONE operand starts (the opcode's position + 1).
    repeat_ones: Vec<usize>,
}

impl Compiler {
    fn emit(&mut self, w: u32) {
        self.code.push(w);
    }

    fn skip_here(&mut self) -> usize {
        self.code.push(0);
        self.code.len() - 1
    }

    fn patch(&mut self, at: usize) {
        self.code[at] = (self.code.len() - at) as u32;
    }

    fn compile(&mut self, items: &[Item], flags: u32) -> Result<(), Error> {
        let ic = flags & IGNORECASE != 0;
        for item in items {
            match item {
                Item::Literal(c) | Item::NotLiteral(c) => {
                    let not = matches!(item, Item::NotLiteral(_));
                    if !ic || !iscased(*c) {
                        self.emit(if not { op::NOT_LITERAL } else { op::LITERAL });
                        self.emit(*c);
                    } else {
                        let lo = lower(*c);
                        match fixes(lo) {
                            None => {
                                self.emit(if not { op::NOT_LITERAL_UNI_IGNORE } else { op::LITERAL_UNI_IGNORE });
                                self.emit(lo);
                            }
                            Some(f) => {
                                let mut members = vec![lo];
                                members.extend_from_slice(f);
                                let mut bmp: Vec<(u32, u32)> = members.iter().map(|&m| (m, m)).collect();
                                bmp.sort_unstable();
                                self.sets.push(CharSet::new(not, bmp, Vec::new()));
                                self.emit(op::IN_UNI_IGNORE);
                                self.emit(2);
                                self.emit((self.sets.len() - 1) as u32);
                            }
                        }
                    }
                }
                Item::In(av) => match build_set(av, ic) {
                    Built::Nothing => self.emit(op::FAILURE),
                    Built::All => self.emit(op::ANY_ALL),
                    Built::Set(set, hascased) => {
                        self.sets.push(set);
                        self.emit(if hascased { op::IN_UNI_IGNORE } else { op::IN });
                        self.emit(2);
                        self.emit((self.sets.len() - 1) as u32);
                    }
                },
                Item::Any => self.emit(if flags & DOTALL != 0 { op::ANY_ALL } else { op::ANY }),
                Item::Repeat { kind, min, max, item } => {
                    if *kind == Rep::Possessive {
                        return Err(Error { msg: "possessive repeats are not supported".into(), pos: None });
                    }
                    if simple(item) {
                        self.emit(if *kind == Rep::Max { op::REPEAT_ONE } else { op::MIN_REPEAT_ONE });
                        let skip = self.skip_here();
                        self.repeat_ones.push(skip);
                        self.emit(*min);
                        self.emit(*max);
                        self.compile(item, flags)?;
                        self.emit(op::SUCCESS);
                        self.patch(skip);
                    } else {
                        self.emit(op::REPEAT);
                        let skip = self.skip_here();
                        self.emit(*min);
                        self.emit(*max);
                        self.compile(item, flags)?;
                        self.patch(skip);
                        self.emit(if *kind == Rep::Max { op::MAX_UNTIL } else { op::MIN_UNTIL });
                    }
                }
                Item::Subpattern { group, add, del, p } => {
                    if let Some(g) = group {
                        self.emit(op::MARK);
                        self.emit(((g - 1) * 2) as u32);
                    }
                    self.compile(p, (flags | add) & !del)?;
                    if let Some(g) = group {
                        self.emit(op::MARK);
                        self.emit(((g - 1) * 2 + 1) as u32);
                    }
                }
                Item::Failure => self.emit(op::FAILURE),
                Item::Assert { behind, p } | Item::AssertNot { behind, p } => {
                    self.emit(if matches!(item, Item::Assert { .. }) { op::ASSERT } else { op::ASSERT_NOT });
                    let skip = self.skip_here();
                    if *behind {
                        let st = ParseState {
                            flags: 0,
                            groupdict: HashMap::new(),
                            groupwidths: self.groupwidths.clone(),
                            lookbehindgroups: None,
                        };
                        let (lo, hi) = width(p, &st);
                        if lo != hi {
                            return Err(Error { msg: "look-behind requires fixed-width pattern".into(), pos: None });
                        }
                        if lo > u32::MAX as u128 {
                            return Err(Error { msg: "looks too much behind".into(), pos: None });
                        }
                        self.emit(lo as u32);
                    } else {
                        self.emit(0);
                    }
                    self.compile(p, flags)?;
                    self.emit(op::SUCCESS);
                    self.patch(skip);
                }
                Item::At(at) => {
                    self.emit(op::AT);
                    let at = if flags & MULTILINE != 0 {
                        match at {
                            At::Beginning => At::BeginningLine,
                            At::End => At::EndLine,
                            other => *other,
                        }
                    } else {
                        *at
                    };
                    self.emit(at as u32);
                }
                Item::Branch(alts) => {
                    self.emit(op::BRANCH);
                    let mut tails = Vec::new();
                    for alt in alts {
                        let skip = self.skip_here();
                        self.compile(alt, flags)?;
                        self.emit(op::JUMP);
                        tails.push(self.skip_here());
                        self.patch(skip);
                    }
                    self.emit(op::FAILURE);
                    for t in tails {
                        self.patch(t);
                    }
                }
                Item::GroupRef(g) => {
                    self.emit(if ic { op::GROUPREF_UNI_IGNORE } else { op::GROUPREF });
                    self.emit((g - 1) as u32);
                }
            }
        }
        Ok(())
    }
}

/// The items whose one character can start a match of `items`, into `out`; Some(true) when `items` can also
/// match the empty string, None when that cannot be known (a back-reference).
fn first_items(items: &[Item], flags: u32, out: &mut Vec<(Item, u32)>) -> Option<bool> {
    for item in items {
        match item {
            Item::Literal(_) | Item::NotLiteral(_) | Item::Any | Item::In(_) => {
                out.push((item.clone(), flags));
                return Some(false);
            }
            Item::Failure => return Some(false),
            Item::At(_) | Item::Assert { .. } | Item::AssertNot { .. } => {}
            Item::Subpattern { add, del, p, .. } => {
                if !first_items(p, (flags | add) & !del, out)? {
                    return Some(false);
                }
            }
            Item::Branch(alts) => {
                let mut empty = false;
                for alt in alts {
                    empty |= first_items(alt, flags, out)?;
                }
                if !empty {
                    return Some(false);
                }
            }
            Item::Repeat { min, item, .. } => {
                if !first_items(item, flags, out)? && *min > 0 {
                    return Some(false);
                }
            }
            Item::GroupRef(_) => return None,
        }
    }
    Some(true)
}

/// The one-character tests one of which the character at the start of the code at `pc` must pass, reading
/// only through zero-width position checks and alternatives (nothing that sets a group or changes state).
/// None when the code may match without reading a character, or reaches anything else first.
fn code_first(code: &[u32], pc: usize) -> Option<Vec<(u32, u32)>> {
    match code[pc] {
        op::LITERAL | op::NOT_LITERAL | op::LITERAL_UNI_IGNORE | op::NOT_LITERAL_UNI_IGNORE => {
            Some(vec![(code[pc], code[pc + 1])])
        }
        op::IN | op::IN_UNI_IGNORE => Some(vec![(code[pc], code[pc + 2])]),
        op::ANY | op::ANY_ALL => Some(vec![(code[pc], 0)]),
        op::FAILURE => Some(Vec::new()),
        op::AT => code_first(code, pc + 2),
        op::BRANCH => {
            let mut out = Vec::new();
            let mut alt = pc + 1;
            while code[alt] != 0 {
                out.extend(code_first(code, alt + 1)?);
                alt += code[alt] as usize;
            }
            Some(out)
        }
        _ => None,
    }
}

/// A zero-width position check, as `SRE(at)` does it on text.
fn at_pos(s: &[char], ptr: usize, code: u32) -> bool {
    let end = s.len();
    let word = |i: usize| is_word(s[i] as u32);
    match code {
        x if x == At::Beginning as u32 || x == At::BeginningString as u32 => ptr == 0,
        x if x == At::BeginningLine as u32 => ptr == 0 || s[ptr - 1] == '\n',
        x if x == At::End as u32 => (end - ptr == 1 && s[ptr] == '\n') || ptr == end,
        x if x == At::EndLine as u32 => ptr == end || s[ptr] == '\n',
        x if x == At::EndString as u32 => ptr == end,
        x if x == At::Boundary as u32 => (ptr > 0 && word(ptr - 1)) != (ptr < end && word(ptr)),
        x if x == At::NonBoundary as u32 => (ptr > 0 && word(ptr - 1)) == (ptr < end && word(ptr)),
        _ => false,
    }
}

/// Does the character at `ptr` pass one of `tests` (false at the end of the text)?
fn any_test(re: &Regex, tests: &[(u32, u32)], s: &[char], ptr: usize) -> bool {
    ptr < s.len() && tests.iter().any(|&(o, a)| single(re, o, a, s[ptr] as u32))
}

/// Collect the literal runs on the mandatory path of `items` and keep the longest in `best`. A literal whose
/// case is folded (IGNORECASE on a cased character) breaks a run; zero-width items do not (the characters
/// around them are still next to each other in the text).
fn literal_runs(items: &[Item], flags: u32, run: &mut Vec<char>, best: &mut Vec<char>) {
    fn flush(run: &mut Vec<char>, best: &mut Vec<char>) {
        if run.len() > best.len() {
            *best = run.clone();
        }
        run.clear();
    }
    for item in items {
        match item {
            Item::Literal(c) if flags & IGNORECASE == 0 || !iscased(*c) => match char::from_u32(*c) {
                Some(ch) => run.push(ch),
                None => flush(run, best),
            },
            Item::At(_) | Item::Assert { .. } | Item::AssertNot { .. } => {}
            Item::Subpattern { add, del, p, .. } => {
                flush(run, best);
                literal_runs(p, (flags | add) & !del, run, best);
                flush(run, best);
            }
            Item::Repeat { min, item, .. } if *min >= 1 => {
                flush(run, best);
                literal_runs(item, flags, run, best);
                flush(run, best);
            }
            _ => flush(run, best),
        }
    }
    flush(run, best);
}

/// Does `hay` contain `needle` as a run of characters?
fn contains_run(hay: &[char], needle: &[char]) -> bool {
    let Some((&first, rest)) = needle.split_first() else { return true };
    if hay.len() < needle.len() {
        return false;
    }
    let last = hay.len() - needle.len();
    let mut i = 0;
    while i <= last {
        match hay[i..=last].iter().position(|&c| c == first) {
            None => return false,
            Some(k) => {
                i += k;
                if hay[i + 1..i + needle.len()] == *rest {
                    return true;
                }
                i += 1;
            }
        }
    }
    false
}

/// One single-character opcode (as `SRE(count)` tests them) on the character `c`.
fn single(re: &Regex, opcode: u32, arg: u32, c: u32) -> bool {
    match opcode {
        op::IN => re.sets[arg as usize].contains(c),
        op::IN_UNI_IGNORE => re.sets[arg as usize].contains(lower(c)),
        op::ANY => c != '\n' as u32,
        op::ANY_ALL => true,
        op::LITERAL => c == arg,
        op::LITERAL_UNI_IGNORE => lower(c) == arg,
        op::NOT_LITERAL => c != arg,
        op::NOT_LITERAL_UNI_IGNORE => lower(c) != arg,
        _ => false,
    }
}

// ── the pattern ───────────────────────────────────────────────────────────────

/// One-character tests (opcode, argument), any of which may pass.
type Tests = Box<[(u32, u32)]>;

/// A compiled pattern.
#[derive(Clone, Debug)]
pub struct Regex {
    code: Vec<u32>,
    sets: Vec<CharSet>,
    /// The one-character tests one of which the first character of any match passes (opcode, argument), or None
    /// when a match may be empty or start with a back-reference. A search skips positions no test accepts:
    /// a match cannot start there, so the answer is the same, found sooner.
    first: Option<Vec<(u32, u32)>>,
    /// A run of characters every match must contain (the longest case-exact literal run on the pattern's
    /// mandatory path). A search of text without it ends at once: no match can exist there.
    required: Vec<char>,
    /// The zero-width position checks (`\b`, `^` ...) the pattern opens with: a search tests them before
    /// starting the matcher at a position. They have no side effects, so this only saves the attempt.
    lead_at: Vec<u32>,
    /// For each REPEAT_ONE / MIN_REPEAT_ONE operand: the one-character tests one of which the character after
    /// the repeat must pass for the rest of the pattern to start, when that is known without running anything
    /// that leaves a trace (only `\b`-like checks and alternatives on the way). A repeat count whose next
    /// character fails them is skipped: the rest would fail on its first character, as `_sre` already does
    /// for a literal.
    tail_first: Vec<Option<Tests>>,
    /// Capturing groups (not counting group 0).
    pub groups: usize,
    pub groupindex: HashMap<String, usize>,
    pub flags: u32,
}

/// A match: the span of group 0 and of every group (None when it did not take part), in characters.
#[derive(Clone, Debug, PartialEq)]
pub struct Match {
    pub spans: Vec<Option<(usize, usize)>>,
}

impl Match {
    pub fn start(&self) -> usize {
        self.spans[0].map_or(0, |s| s.0)
    }

    pub fn end(&self) -> usize {
        self.spans[0].map_or(0, |s| s.1)
    }

    pub fn span(&self, group: usize) -> Option<(usize, usize)> {
        self.spans.get(group).copied().flatten()
    }

    /// The text of a group, None when it did not take part.
    pub fn group(&self, chars: &[char], group: usize) -> Option<String> {
        self.span(group).map(|(a, b)| chars[a..b].iter().collect())
    }
}

impl Regex {
    /// `re.compile(pattern, flags)` for a str pattern.
    pub fn new(pattern: &str, flags: u32) -> Result<Regex, Error> {
        if flags & (LOCALE | VERBOSE | ASCII) != 0 {
            return Err(Error { msg: "LOCALE, VERBOSE and ASCII are not supported".into(), pos: None });
        }
        let mut source = Tokenizer::new(pattern)?;
        let mut state =
            ParseState { flags, groupdict: HashMap::new(), groupwidths: vec![None], lookbehindgroups: None };
        let items = parse_sub(&mut source, &mut state, 0)?;
        if state.flags & (LOCALE | VERBOSE | ASCII) != 0 {
            return Err(Error { msg: "LOCALE, VERBOSE and ASCII are not supported".into(), pos: None });
        }
        if source.next.is_some() {
            return Err(source.error("unbalanced parenthesis", 0));
        }
        let flags = state.flags | flags | UNICODE;
        let mut c = Compiler {
            code: Vec::new(),
            sets: Vec::new(),
            groupwidths: state.groupwidths.clone(),
            repeat_ones: Vec::new(),
        };
        c.compile(&items, flags)?;
        c.emit(op::SUCCESS);
        let mut firsts = Vec::new();
        let first = match first_items(&items, flags, &mut firsts) {
            Some(false) => {
                let mut tests = Vec::with_capacity(firsts.len());
                for (item, fl) in firsts {
                    let at = c.code.len();
                    c.compile(&[item], fl)?;
                    let opcode = c.code[at];
                    let arg = match opcode {
                        op::IN | op::IN_UNI_IGNORE => c.code[at + 2],
                        op::FAILURE | op::ANY | op::ANY_ALL => 0,
                        _ => c.code[at + 1],
                    };
                    c.code.truncate(at);
                    tests.push((opcode, arg));
                }
                Some(tests)
            }
            _ => None,
        };
        let mut required = Vec::new();
        literal_runs(&items, flags, &mut Vec::new(), &mut required);
        let mut tail_first = vec![None; c.code.len()];
        for &p in &c.repeat_ones {
            tail_first[p] = code_first(&c.code, p + c.code[p] as usize).map(Vec::into_boxed_slice);
        }
        let mut lead_at = Vec::new();
        let mut pc = 0;
        while c.code[pc] == op::AT {
            lead_at.push(c.code[pc + 1]);
            pc += 2;
        }
        Ok(Regex {
            code: c.code,
            sets: c.sets,
            first,
            required,
            lead_at,
            tail_first,
            groups: state.groups() - 1,
            groupindex: state.groupdict,
            flags,
        })
    }

    fn run(&self, chars: &[char], start: usize, search: bool, match_all: bool, must_advance: bool) -> Option<Match> {
        let scratch = SCRATCH.with(|cell| cell.borrow_mut().take()).unwrap_or_default();
        let mut st = State::new(chars, self.groups, start, scratch);
        st.match_all = match_all;
        st.must_advance = must_advance;
        let found = if search { self.search_state(&mut st) } else { Machine { re: self, st: &mut st }.run(0, true) };
        let out = found.then(|| st.result(self.groups));
        let scratch = st.into_scratch();
        SCRATCH.with(|cell| *cell.borrow_mut() = Some(scratch));
        out
    }

    fn search_state(&self, st: &mut State) -> bool {
        let end = st.s.len();
        let mut ptr = st.start;
        if ptr > end || !contains_run(&st.s[ptr..], &self.required) {
            return false;
        }
        let s = st.s;
        // the cheap one-character test first, then the position checks
        let can_start = |p: usize| {
            let first = match &self.first {
                None => true,
                Some(tests) => any_test(self, tests, s, p),
            };
            first && self.lead_at.iter().all(|&a| at_pos(s, p, a))
        };
        st.ptr = ptr;
        let mut status = can_start(ptr) && Machine { re: self, st: &mut *st }.run(0, true);
        st.must_advance = false;
        if !status
            && self.code[0] == op::AT
            && (self.code[1] == At::Beginning as u32 || self.code[1] == At::BeginningString as u32)
        {
            st.start = end;
            st.ptr = end;
            return false;
        }
        while !status && ptr < end {
            ptr += 1;
            if !can_start(ptr) {
                continue;
            }
            st.lastmark = -1;
            st.lastindex = -1;
            st.start = ptr;
            st.ptr = ptr;
            status = Machine { re: self, st: &mut *st }.run(0, false);
        }
        status
    }

    /// `pattern.search(text)` on characters, from `pos`.
    pub fn search_at(&self, chars: &[char], pos: usize) -> Option<Match> {
        self.run(chars, pos, true, false, false)
    }

    pub fn search(&self, text: &str) -> Option<Match> {
        let chars: Vec<char> = text.chars().collect();
        self.search_at(&chars, 0)
    }

    pub fn is_match(&self, text: &str) -> bool {
        self.search(text).is_some()
    }

    /// `pattern.match(text)`: anchored at the start.
    pub fn match_at(&self, chars: &[char], pos: usize) -> Option<Match> {
        self.run(chars, pos, false, false, false)
    }

    /// `pattern.fullmatch(text)`.
    pub fn fullmatch_at(&self, chars: &[char], pos: usize) -> Option<Match> {
        self.run(chars, pos, false, true, false)
    }

    /// The successive matches `finditer`, `findall`, `sub` and `split` walk, with Python's rule that an
    /// empty match right where the last match ended is not taken.
    pub fn matches(&self, chars: &[char], limit: usize) -> Vec<Match> {
        let mut out = Vec::new();
        let mut start = 0;
        let mut must_advance = false;
        while start <= chars.len() && (limit == 0 || out.len() < limit) {
            let Some(m) = self.run(chars, start, true, false, must_advance) else { break };
            must_advance = m.end() == m.start();
            start = m.end();
            out.push(m);
        }
        out
    }

    pub fn finditer(&self, text: &str) -> Vec<Match> {
        let chars: Vec<char> = text.chars().collect();
        self.matches(&chars, 0)
    }

    /// `pattern.findall(text)`: whole matches, the one group, or every group ("" when a group did not take part).
    pub fn findall(&self, text: &str) -> Vec<Vec<String>> {
        let chars: Vec<char> = text.chars().collect();
        self.matches(&chars, 0)
            .iter()
            .map(|m| {
                if self.groups == 0 {
                    vec![m.group(&chars, 0).unwrap_or_default()]
                } else {
                    (1..=self.groups).map(|g| m.group(&chars, g).unwrap_or_default()).collect()
                }
            })
            .collect()
    }

    /// `pattern.split(text, maxsplit)`: pieces, with every group in between (None when it did not take part).
    pub fn split(&self, text: &str, maxsplit: usize) -> Vec<Option<String>> {
        let chars: Vec<char> = text.chars().collect();
        let mut out = Vec::new();
        let mut last = 0;
        for m in self.matches(&chars, maxsplit) {
            out.push(Some(chars[last..m.start()].iter().collect()));
            for g in 1..=self.groups {
                out.push(m.group(&chars, g));
            }
            last = m.end();
        }
        out.push(Some(chars[last..].iter().collect()));
        out
    }

    /// `pattern.sub(f, text, count)` with a function for the replacement.
    pub fn sub_with(&self, text: &str, count: usize, f: impl FnMut(&[char], &Match) -> String) -> String {
        let chars: Vec<char> = text.chars().collect();
        self.sub_with_chars(&chars, count, f)
    }

    /// `sub_with` on text already split into characters.
    pub fn sub_with_chars(&self, chars: &[char], count: usize, mut f: impl FnMut(&[char], &Match) -> String) -> String {
        let mut out = String::with_capacity(chars.len());
        let mut i = 0;
        for m in self.matches(chars, count) {
            out.extend(&chars[i..m.start()]);
            out.push_str(&f(chars, &m));
            i = m.end();
        }
        out.extend(&chars[i..]);
        out
    }

    /// `pattern.sub(repl, text, count)` with a template (`\1`, `\g<name>`, escapes), as Python expands it.
    pub fn sub(&self, repl: &str, text: &str, count: usize) -> Result<String, Error> {
        let chars: Vec<char> = text.chars().collect();
        self.sub_chars(repl, &chars, count)
    }

    /// `sub` on text already split into characters.
    pub fn sub_chars(&self, repl: &str, chars: &[char], count: usize) -> Result<String, Error> {
        let template = self.template(repl)?;
        Ok(self.sub_with_chars(chars, count, |chars, m| {
            let mut s = String::new();
            for piece in &template {
                match piece {
                    Piece::Text(t) => s.push_str(t),
                    Piece::Group(g) => {
                        if let Some(t) = m.group(chars, *g) {
                            s.push_str(&t);
                        }
                    }
                }
            }
            s
        }))
    }

    /// `parse_template`.
    fn template(&self, repl: &str) -> Result<Vec<Piece>, Error> {
        if !repl.contains('\\') {
            return Ok(vec![Piece::Text(repl.to_string())]);
        }
        let mut s = Tokenizer::new(repl)?;
        let mut out = Vec::new();
        let mut literal = String::new();
        let add_group = |out: &mut Vec<Piece>, literal: &mut String, index: usize, pos: usize, s: &Tokenizer| {
            if index > self.groups {
                return Err(s.error(format!("invalid group reference {index}"), pos));
            }
            out.push(Piece::Text(std::mem::take(literal)));
            out.push(Piece::Group(index));
            Ok(())
        };
        while let Some(this) = s.get()? {
            if !this.starts_with('\\') {
                literal.push_str(&this);
                continue;
            }
            let c = second(&this);
            if c == 'g' {
                if !s.matches("<")? {
                    return Err(s.error("missing <", 0));
                }
                let name = s.getuntil(">", "group name")?;
                let index = if name.chars().all(|ch| ch.is_ascii_digit()) {
                    let index: usize = name.parse().unwrap_or(usize::MAX);
                    if index >= MAXGROUPS {
                        return Err(s.error(format!("invalid group reference {index}"), name.chars().count() + 1));
                    }
                    index
                } else {
                    check_group_name(&s, &name, 1)?;
                    *self.groupindex.get(&name).ok_or_else(|| Error {
                        msg: format!("unknown group name {}", pytext::repr(&name)),
                        pos: None,
                    })?
                };
                add_group(&mut out, &mut literal, index, name.chars().count() + 1, &s)?;
            } else if c == '0' {
                let mut this = this;
                if s.next_in(OCTDIGITS) {
                    this.push_str(&s.get()?.unwrap_or_default());
                    if s.next_in(OCTDIGITS) {
                        this.push_str(&s.get()?.unwrap_or_default());
                    }
                }
                let v = u32::from_str_radix(&this[1..], 8).unwrap_or(0) & 0xff;
                literal.push(char::from_u32(v).unwrap_or('\0'));
            } else if c.is_ascii_digit() {
                let mut this = this;
                let mut octal = false;
                if s.next_in(DIGITS) {
                    this.push_str(&s.get()?.unwrap_or_default());
                    let third = this.chars().nth(2).unwrap_or('\0');
                    if OCTDIGITS.contains(c) && OCTDIGITS.contains(third) && s.next_in(OCTDIGITS) {
                        this.push_str(&s.get()?.unwrap_or_default());
                        octal = true;
                        let v = u32::from_str_radix(&this[1..], 8).unwrap_or(0);
                        if v > 0o377 {
                            return Err(s.error(
                                format!("octal escape value {this} outside of range 0-0o377"),
                                this.chars().count(),
                            ));
                        }
                        literal.push(char::from_u32(v).unwrap_or('\0'));
                    }
                }
                if !octal {
                    let index: usize = this[1..].parse().unwrap_or(usize::MAX);
                    add_group(&mut out, &mut literal, index, this.chars().count() - 1, &s)?;
                }
            } else if let Some(code) = escape_code(&this) {
                literal.push(char::from_u32(code).unwrap_or('\0'));
            } else {
                if c.is_ascii_alphabetic() {
                    return Err(s.error(format!("bad escape {this}"), this.chars().count()));
                }
                literal.push_str(&this);
            }
        }
        out.push(Piece::Text(literal));
        Ok(out)
    }
}

enum Piece {
    Text(String),
    Group(usize),
}

// ── the matcher (sre_lib.h) ───────────────────────────────────────────────────

struct Repeat {
    count: isize,
    pattern: usize,
    prev: Option<usize>,
    last_ptr: Option<usize>,
}

enum Data {
    Marks(Vec<Option<usize>>),
    Ptr(Option<usize>),
}

/// The matcher's working buffers, kept per thread between searches so a search allocates nothing.
#[derive(Default)]
struct Scratch {
    marks: Vec<Option<usize>>,
    repeats: Vec<Repeat>,
    free: Vec<usize>,
    data: Vec<Data>,
    frames: Vec<Frame>,
}

thread_local! {
    static SCRATCH: std::cell::RefCell<Option<Scratch>> = const { std::cell::RefCell::new(None) };
}

struct State<'t> {
    s: &'t [char],
    start: usize,
    ptr: usize,
    marks: Vec<Option<usize>>,
    lastmark: isize,
    lastindex: isize,
    repeat: Option<usize>,
    repeats: Vec<Repeat>,
    free: Vec<usize>,
    data: Vec<Data>,
    frames: Vec<Frame>,
    match_all: bool,
    must_advance: bool,
}

impl<'t> State<'t> {
    fn new(s: &'t [char], groups: usize, start: usize, mut scratch: Scratch) -> State<'t> {
        scratch.marks.clear();
        scratch.marks.resize(groups * 2 + 2, None);
        scratch.repeats.clear();
        scratch.free.clear();
        scratch.data.clear();
        scratch.frames.clear();
        State {
            s,
            start,
            ptr: start,
            marks: scratch.marks,
            lastmark: -1,
            lastindex: -1,
            repeat: None,
            repeats: scratch.repeats,
            free: scratch.free,
            data: scratch.data,
            frames: scratch.frames,
            match_all: false,
            must_advance: false,
        }
    }

    fn into_scratch(self) -> Scratch {
        Scratch { marks: self.marks, repeats: self.repeats, free: self.free, data: self.data, frames: self.frames }
    }

    fn result(&self, groups: usize) -> Match {
        let mut spans = vec![Some((self.start, self.ptr))];
        for g in 0..groups {
            let j = 2 * g;
            let valid = (j as isize) < self.lastmark;
            spans.push(match (valid, self.marks[j], self.marks[j + 1]) {
                (true, Some(a), Some(b)) => Some((a, b)),
                _ => None,
            });
        }
        Match { spans }
    }

    fn mark_push(&mut self, lastmark: isize) {
        if lastmark >= 0 {
            self.data.push(Data::Marks(self.marks[..=lastmark as usize].to_vec()));
        }
    }

    fn mark_pop(&mut self, lastmark: isize, keep: bool) {
        if lastmark >= 0 {
            let n = lastmark as usize + 1;
            if let Some(Data::Marks(saved)) = self.data.last() {
                self.marks[..n].copy_from_slice(&saved[..n]);
            }
            if !keep {
                self.data.pop();
            }
        }
    }

    fn mark_discard(&mut self, lastmark: isize) {
        if lastmark >= 0 {
            self.data.pop();
        }
    }

    fn ch(&self, i: usize) -> u32 {
        self.s[i] as u32
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Jump {
    None,
    MaxUntil1,
    MaxUntil2,
    MaxUntil3,
    MinUntil1,
    MinUntil2,
    MinUntil3,
    Repeat,
    RepeatOne1,
    RepeatOne2,
    MinRepeatOne,
    Branch,
    Assert,
    AssertNot,
}

struct Frame {
    pattern: usize,
    ptr: usize,
    toplevel: bool,
    jump: Jump,
    count: isize,
    base: usize,
    rep: usize,
    chr: u32,
    lastmark: isize,
    lastindex: isize,
}

impl Frame {
    fn new(pattern: usize, ptr: usize, toplevel: bool) -> Frame {
        Frame {
            pattern,
            ptr,
            toplevel,
            jump: Jump::None,
            count: 0,
            base: 0,
            rep: 0,
            chr: 0,
            lastmark: -1,
            lastindex: -1,
        }
    }
}

enum Step {
    Dispatch,
    Call(Jump, usize, bool),
    Ret(bool),
}

struct Machine<'r, 's, 't> {
    re: &'r Regex,
    st: &'s mut State<'t>,
}

impl Machine<'_, '_, '_> {
    fn at(&self, ptr: usize, code: u32) -> bool {
        at_pos(self.st.s, ptr, code)
    }

    /// `SRE(count)`: how many times the one-character item at `pc` matches from `state.ptr`, at most `max`.
    fn count(&self, pc: usize, max: u32) -> usize {
        let code = &self.re.code;
        let s = self.st.s;
        let ptr = self.st.ptr;
        let mut end = s.len();
        if (max as usize) < end - ptr && max != MAXREPEAT {
            end = ptr + max as usize;
        }
        let opcode = code[pc];
        let arg = if opcode == op::IN || opcode == op::IN_UNI_IGNORE { code[pc + 2] } else { code[pc + 1] };
        let test = |c: char| single(self.re, opcode, arg, c as u32);
        s[ptr..end].iter().take_while(|c| test(**c)).count()
    }

    fn run(&mut self, start: usize, toplevel: bool) -> bool {
        let mut frames = std::mem::take(&mut self.st.frames);
        frames.clear();
        frames.push(Frame::new(start, self.st.ptr, toplevel));
        let mut resume: Option<(Jump, bool)> = None;
        loop {
            let top = frames.len() - 1;
            let step = {
                let f = &mut frames[top];
                let step = match resume.take() {
                    Some((jump, ret)) => self.resume(f, jump, ret),
                    None => Step::Dispatch,
                };
                match step {
                    Step::Dispatch => self.dispatch(f),
                    other => other,
                }
            };
            match step {
                Step::Call(jump, next, top_level) => {
                    frames[top].jump = jump;
                    frames.push(Frame::new(next, self.st.ptr, top_level));
                }
                Step::Ret(ret) => {
                    frames.pop();
                    match frames.last() {
                        None => {
                            self.st.frames = frames;
                            return ret;
                        }
                        Some(parent) => resume = Some((parent.jump, ret)),
                    }
                }
                Step::Dispatch => unreachable!("dispatch ends in a call or a return"),
            }
        }
    }

    fn dispatch(&mut self, f: &mut Frame) -> Step {
        let re = self.re;
        let code = &re.code;
        let end = self.st.s.len();
        loop {
            let opcode = code[f.pattern];
            f.pattern += 1;
            match opcode {
                op::MARK => {
                    let i = code[f.pattern] as isize;
                    if i & 1 != 0 {
                        self.st.lastindex = i / 2 + 1;
                    }
                    if i > self.st.lastmark {
                        for j in (self.st.lastmark + 1)..i {
                            self.st.marks[j as usize] = None;
                        }
                        self.st.lastmark = i;
                    }
                    self.st.marks[i as usize] = Some(f.ptr);
                    f.pattern += 1;
                }
                op::LITERAL | op::NOT_LITERAL | op::LITERAL_UNI_IGNORE | op::NOT_LITERAL_UNI_IGNORE => {
                    if f.ptr >= end {
                        return Step::Ret(false);
                    }
                    let c = self.st.ch(f.ptr);
                    let ok = match opcode {
                        op::LITERAL => c == code[f.pattern],
                        op::NOT_LITERAL => c != code[f.pattern],
                        op::LITERAL_UNI_IGNORE => lower(c) == code[f.pattern],
                        _ => lower(c) != code[f.pattern],
                    };
                    if !ok {
                        return Step::Ret(false);
                    }
                    f.pattern += 1;
                    f.ptr += 1;
                }
                op::SUCCESS => {
                    if f.toplevel
                        && ((self.st.match_all && f.ptr != end) || (self.st.must_advance && f.ptr == self.st.start))
                    {
                        return Step::Ret(false);
                    }
                    self.st.ptr = f.ptr;
                    return Step::Ret(true);
                }
                op::AT => {
                    if !self.at(f.ptr, code[f.pattern]) {
                        return Step::Ret(false);
                    }
                    f.pattern += 1;
                }
                op::ANY => {
                    if f.ptr >= end || self.st.s[f.ptr] == '\n' {
                        return Step::Ret(false);
                    }
                    f.ptr += 1;
                }
                op::ANY_ALL => {
                    if f.ptr >= end {
                        return Step::Ret(false);
                    }
                    f.ptr += 1;
                }
                op::IN | op::IN_UNI_IGNORE => {
                    if f.ptr >= end {
                        return Step::Ret(false);
                    }
                    let c = self.st.ch(f.ptr);
                    let c = if opcode == op::IN_UNI_IGNORE { lower(c) } else { c };
                    if !re.sets[code[f.pattern + 1] as usize].contains(c) {
                        return Step::Ret(false);
                    }
                    f.pattern += code[f.pattern] as usize;
                    f.ptr += 1;
                }
                op::JUMP => f.pattern += code[f.pattern] as usize,
                op::BRANCH => {
                    f.lastmark = self.st.lastmark;
                    f.lastindex = self.st.lastindex;
                    if self.st.repeat.is_some() {
                        self.st.mark_push(f.lastmark);
                    }
                    return self.branch_next(f);
                }
                op::REPEAT_ONE => {
                    let p = f.pattern;
                    let min = code[p + 1] as usize;
                    if min > end - f.ptr {
                        return Step::Ret(false);
                    }
                    self.st.ptr = f.ptr;
                    let n = self.count(p + 3, code[p + 2]);
                    f.base = f.ptr;
                    f.count = n as isize;
                    f.ptr += n;
                    if n < min {
                        return Step::Ret(false);
                    }
                    let tail = p + code[p] as usize;
                    if code[tail] == op::SUCCESS
                        && f.ptr == end
                        && !(f.toplevel && self.st.must_advance && f.ptr == self.st.start)
                    {
                        self.st.ptr = f.ptr;
                        return Step::Ret(true);
                    }
                    f.lastmark = self.st.lastmark;
                    f.lastindex = self.st.lastindex;
                    if self.st.repeat.is_some() {
                        self.st.mark_push(f.lastmark);
                    }
                    if code[tail] == op::LITERAL {
                        f.chr = code[tail + 1];
                        return self.repeat_one_literal(f);
                    }
                    return self.repeat_one_general(f);
                }
                op::MIN_REPEAT_ONE => {
                    let p = f.pattern;
                    let min = code[p + 1] as usize;
                    if min > end - f.ptr {
                        return Step::Ret(false);
                    }
                    self.st.ptr = f.ptr;
                    if min == 0 {
                        f.count = 0;
                    } else {
                        let n = self.count(p + 3, min as u32);
                        if n < min {
                            return Step::Ret(false);
                        }
                        f.count = n as isize;
                        f.ptr += n;
                    }
                    let tail = p + code[p] as usize;
                    if code[tail] == op::SUCCESS
                        && !(f.toplevel
                            && ((self.st.match_all && f.ptr != end)
                                || (self.st.must_advance && f.ptr == self.st.start)))
                    {
                        self.st.ptr = f.ptr;
                        return Step::Ret(true);
                    }
                    f.lastmark = self.st.lastmark;
                    f.lastindex = self.st.lastindex;
                    if self.st.repeat.is_some() {
                        self.st.mark_push(f.lastmark);
                    }
                    return self.min_repeat_one_next(f);
                }
                op::REPEAT => {
                    let p = f.pattern;
                    let rep = Repeat { count: -1, pattern: p, prev: self.st.repeat, last_ptr: None };
                    let idx = match self.st.free.pop() {
                        Some(i) => {
                            self.st.repeats[i] = rep;
                            i
                        }
                        None => {
                            self.st.repeats.push(rep);
                            self.st.repeats.len() - 1
                        }
                    };
                    f.rep = idx;
                    self.st.repeat = Some(idx);
                    self.st.ptr = f.ptr;
                    return Step::Call(Jump::Repeat, p + code[p] as usize, f.toplevel);
                }
                op::MAX_UNTIL => {
                    let Some(rep) = self.st.repeat else { return Step::Ret(false) };
                    f.rep = rep;
                    self.st.ptr = f.ptr;
                    f.count = self.st.repeats[rep].count + 1;
                    let rp = self.st.repeats[rep].pattern;
                    let (min, max) = (code[rp + 1], code[rp + 2]);
                    if f.count < min as isize {
                        self.st.repeats[rep].count = f.count;
                        return Step::Call(Jump::MaxUntil1, rp + 3, f.toplevel);
                    }
                    if (f.count < max as isize || max == MAXREPEAT)
                        && Some(self.st.ptr) != self.st.repeats[rep].last_ptr
                    {
                        self.st.repeats[rep].count = f.count;
                        f.lastmark = self.st.lastmark;
                        f.lastindex = self.st.lastindex;
                        self.st.mark_push(f.lastmark);
                        let last = self.st.repeats[rep].last_ptr;
                        self.st.data.push(Data::Ptr(last));
                        self.st.repeats[rep].last_ptr = Some(self.st.ptr);
                        return Step::Call(Jump::MaxUntil2, rp + 3, f.toplevel);
                    }
                    self.st.repeat = self.st.repeats[rep].prev;
                    return Step::Call(Jump::MaxUntil3, f.pattern, f.toplevel);
                }
                op::MIN_UNTIL => {
                    let Some(rep) = self.st.repeat else { return Step::Ret(false) };
                    f.rep = rep;
                    self.st.ptr = f.ptr;
                    f.count = self.st.repeats[rep].count + 1;
                    let rp = self.st.repeats[rep].pattern;
                    if f.count < code[rp + 1] as isize {
                        self.st.repeats[rep].count = f.count;
                        return Step::Call(Jump::MinUntil1, rp + 3, f.toplevel);
                    }
                    self.st.repeat = self.st.repeats[rep].prev;
                    f.lastmark = self.st.lastmark;
                    f.lastindex = self.st.lastindex;
                    if self.st.repeat.is_some() {
                        self.st.mark_push(f.lastmark);
                    }
                    return Step::Call(Jump::MinUntil2, f.pattern, f.toplevel);
                }
                op::GROUPREF | op::GROUPREF_UNI_IGNORE => {
                    let g = code[f.pattern] as usize * 2;
                    if g as isize >= self.st.lastmark {
                        return Step::Ret(false);
                    }
                    let (Some(a), Some(b)) = (self.st.marks[g], self.st.marks[g + 1]) else {
                        return Step::Ret(false);
                    };
                    if b < a {
                        return Step::Ret(false);
                    }
                    for k in a..b {
                        if f.ptr >= end {
                            return Step::Ret(false);
                        }
                        let (x, y) = (self.st.ch(f.ptr), self.st.ch(k));
                        let same = if opcode == op::GROUPREF { x == y } else { lower(x) == lower(y) };
                        if !same {
                            return Step::Ret(false);
                        }
                        f.ptr += 1;
                    }
                    f.pattern += 1;
                }
                op::ASSERT => {
                    let back = code[f.pattern + 1] as usize;
                    if f.ptr < back {
                        return Step::Ret(false);
                    }
                    self.st.ptr = f.ptr - back;
                    return Step::Call(Jump::Assert, f.pattern + 2, false);
                }
                op::ASSERT_NOT => {
                    let back = code[f.pattern + 1] as usize;
                    if f.ptr >= back {
                        self.st.ptr = f.ptr - back;
                        f.lastmark = self.st.lastmark;
                        f.lastindex = self.st.lastindex;
                        if self.st.repeat.is_some() {
                            self.st.mark_push(f.lastmark);
                        }
                        return Step::Call(Jump::AssertNot, f.pattern + 2, false);
                    }
                    f.pattern += code[f.pattern] as usize;
                }
                _ => return Step::Ret(false), // FAILURE
            }
        }
    }

    fn lastmark_restore(&mut self, f: &Frame) {
        self.st.lastmark = f.lastmark;
        self.st.lastindex = f.lastindex;
    }

    fn branch_next(&mut self, f: &mut Frame) -> Step {
        let re = self.re;
        let code = &re.code;
        let end = self.st.s.len();
        while code[f.pattern] != 0 {
            let alt = f.pattern;
            // `_sre` skips an alternative starting with LITERAL or IN that cannot match here; every one-character
            // opcode fails the same way with nothing to undo, so all of them are skipped alike.
            let first = code[alt + 1];
            let arg = match first {
                op::IN | op::IN_UNI_IGNORE => Some(code[alt + 3]),
                op::LITERAL | op::NOT_LITERAL | op::LITERAL_UNI_IGNORE | op::NOT_LITERAL_UNI_IGNORE => {
                    Some(code[alt + 2])
                }
                op::ANY | op::ANY_ALL => Some(0),
                _ => None,
            };
            if let Some(arg) = arg
                && (f.ptr >= end || !single(re, first, arg, self.st.ch(f.ptr)))
            {
                f.pattern += code[f.pattern] as usize;
                continue;
            }
            self.st.ptr = f.ptr;
            return Step::Call(Jump::Branch, alt + 1, f.toplevel);
        }
        if self.st.repeat.is_some() {
            self.st.mark_discard(f.lastmark);
        }
        Step::Ret(false)
    }

    fn repeat_one_literal(&mut self, f: &mut Frame) -> Step {
        let re = self.re;
        let code = &re.code;
        let end = self.st.s.len();
        let min = code[f.pattern + 1] as isize;
        while f.count >= min {
            let ptr = f.base + f.count as usize;
            if ptr < end && self.st.ch(ptr) == f.chr {
                break;
            }
            f.count -= 1;
        }
        if f.count >= min {
            f.ptr = f.base + f.count as usize;
            self.st.ptr = f.ptr;
            return Step::Call(Jump::RepeatOne1, f.pattern + code[f.pattern] as usize, f.toplevel);
        }
        if self.st.repeat.is_some() {
            self.st.mark_discard(f.lastmark);
        }
        Step::Ret(false)
    }

    fn repeat_one_general(&mut self, f: &mut Frame) -> Step {
        let re = self.re;
        let code = &re.code;
        let min = code[f.pattern + 1] as isize;
        let tail = re.tail_first[f.pattern].as_deref();
        while f.count >= min {
            let ptr = f.base + f.count as usize;
            if let Some(tests) = tail
                && !any_test(re, tests, self.st.s, ptr)
            {
                f.count -= 1;
                continue;
            }
            f.ptr = ptr;
            self.st.ptr = f.ptr;
            return Step::Call(Jump::RepeatOne2, f.pattern + code[f.pattern] as usize, f.toplevel);
        }
        if self.st.repeat.is_some() {
            self.st.mark_discard(f.lastmark);
        }
        Step::Ret(false)
    }

    fn min_repeat_one_next(&mut self, f: &mut Frame) -> Step {
        let re = self.re;
        let code = &re.code;
        let max = code[f.pattern + 2];
        let tail = re.tail_first[f.pattern].as_deref();
        while max == MAXREPEAT || f.count <= max as isize {
            if let Some(tests) = tail
                && !any_test(re, tests, self.st.s, f.ptr)
            {
                self.st.ptr = f.ptr;
                if self.count(f.pattern + 3, 1) == 0 {
                    break;
                }
                f.ptr += 1;
                f.count += 1;
                continue;
            }
            self.st.ptr = f.ptr;
            return Step::Call(Jump::MinRepeatOne, f.pattern + code[f.pattern] as usize, f.toplevel);
        }
        if self.st.repeat.is_some() {
            self.st.mark_discard(f.lastmark);
        }
        Step::Ret(false)
    }

    fn resume(&mut self, f: &mut Frame, jump: Jump, ret: bool) -> Step {
        let re = self.re;
        let code = &re.code;
        match jump {
            Jump::Branch => {
                if ret {
                    if self.st.repeat.is_some() {
                        self.st.mark_discard(f.lastmark);
                    }
                    return Step::Ret(true);
                }
                if self.st.repeat.is_some() {
                    self.st.mark_pop(f.lastmark, true);
                }
                self.lastmark_restore(f);
                f.pattern += code[f.pattern] as usize;
                self.branch_next(f)
            }
            Jump::RepeatOne1 | Jump::RepeatOne2 => {
                if ret {
                    if self.st.repeat.is_some() {
                        self.st.mark_discard(f.lastmark);
                    }
                    return Step::Ret(true);
                }
                if self.st.repeat.is_some() {
                    self.st.mark_pop(f.lastmark, true);
                }
                self.lastmark_restore(f);
                f.count -= 1;
                if jump == Jump::RepeatOne1 { self.repeat_one_literal(f) } else { self.repeat_one_general(f) }
            }
            Jump::MinRepeatOne => {
                if ret {
                    if self.st.repeat.is_some() {
                        self.st.mark_discard(f.lastmark);
                    }
                    return Step::Ret(true);
                }
                if self.st.repeat.is_some() {
                    self.st.mark_pop(f.lastmark, true);
                }
                self.lastmark_restore(f);
                self.st.ptr = f.ptr;
                if self.count(f.pattern + 3, 1) == 0 {
                    if self.st.repeat.is_some() {
                        self.st.mark_discard(f.lastmark);
                    }
                    return Step::Ret(false);
                }
                f.ptr += 1;
                f.count += 1;
                self.min_repeat_one_next(f)
            }
            Jump::Repeat => {
                self.st.repeat = self.st.repeats[f.rep].prev;
                self.st.free.push(f.rep);
                Step::Ret(ret)
            }
            Jump::MaxUntil1 | Jump::MinUntil1 => {
                if ret {
                    return Step::Ret(true);
                }
                self.st.repeats[f.rep].count = f.count - 1;
                self.st.ptr = f.ptr;
                Step::Ret(false)
            }
            Jump::MaxUntil2 => {
                if let Some(Data::Ptr(p)) = self.st.data.pop() {
                    self.st.repeats[f.rep].last_ptr = p;
                }
                if ret {
                    self.st.mark_discard(f.lastmark);
                    return Step::Ret(true);
                }
                self.st.mark_pop(f.lastmark, false);
                self.lastmark_restore(f);
                self.st.repeats[f.rep].count = f.count - 1;
                self.st.ptr = f.ptr;
                self.st.repeat = self.st.repeats[f.rep].prev;
                Step::Call(Jump::MaxUntil3, f.pattern, f.toplevel)
            }
            Jump::MaxUntil3 => {
                self.st.repeat = Some(f.rep);
                if ret {
                    return Step::Ret(true);
                }
                self.st.ptr = f.ptr;
                Step::Ret(false)
            }
            Jump::MinUntil2 => {
                let repeat_of_tail = self.st.repeat;
                self.st.repeat = Some(f.rep);
                if ret {
                    if repeat_of_tail.is_some() {
                        self.st.mark_discard(f.lastmark);
                    }
                    return Step::Ret(true);
                }
                if repeat_of_tail.is_some() {
                    self.st.mark_pop(f.lastmark, false);
                }
                self.lastmark_restore(f);
                self.st.ptr = f.ptr;
                let rp = self.st.repeats[f.rep].pattern;
                let max = code[rp + 2];
                if (f.count >= max as isize && max != MAXREPEAT) || Some(self.st.ptr) == self.st.repeats[f.rep].last_ptr
                {
                    return Step::Ret(false);
                }
                self.st.repeats[f.rep].count = f.count;
                let last = self.st.repeats[f.rep].last_ptr;
                self.st.data.push(Data::Ptr(last));
                self.st.repeats[f.rep].last_ptr = Some(self.st.ptr);
                Step::Call(Jump::MinUntil3, rp + 3, f.toplevel)
            }
            Jump::MinUntil3 => {
                if let Some(Data::Ptr(p)) = self.st.data.pop() {
                    self.st.repeats[f.rep].last_ptr = p;
                }
                if ret {
                    return Step::Ret(true);
                }
                self.st.repeats[f.rep].count = f.count - 1;
                self.st.ptr = f.ptr;
                Step::Ret(false)
            }
            Jump::Assert => {
                if !ret {
                    return Step::Ret(false);
                }
                f.pattern += code[f.pattern] as usize;
                Step::Dispatch
            }
            Jump::AssertNot => {
                if ret {
                    if self.st.repeat.is_some() {
                        self.st.mark_discard(f.lastmark);
                    }
                    return Step::Ret(false);
                }
                if self.st.repeat.is_some() {
                    self.st.mark_pop(f.lastmark, false);
                }
                self.lastmark_restore(f);
                f.pattern += code[f.pattern] as usize;
                Step::Dispatch
            }
            Jump::None => Step::Ret(ret),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn spans(p: &str, flags: u32, t: &str) -> Option<Vec<Option<(usize, usize)>>> {
        Regex::new(p, flags).unwrap().search(t).map(|m| m.spans)
    }

    #[test]
    fn basics_like_python() {
        assert_eq!(spans("a+b", 0, "xaaab"), Some(vec![Some((1, 5))]));
        assert_eq!(spans("(a)|b", 0, "b"), Some(vec![Some((0, 1)), None]));
        assert_eq!(spans("(?:(a)|b)*", 0, "ab"), Some(vec![Some((0, 2)), Some((0, 1))]));
        assert_eq!(spans("(?i)k", 0, "\u{212a}"), Some(vec![Some((0, 1))]));
        assert_eq!(spans(r"\bfoo\b", 0, "a foo."), Some(vec![Some((2, 5))]));
        assert_eq!(spans("(?<=a)b", 0, "ab"), Some(vec![Some((1, 2))]));
        assert_eq!(spans(r"(a)\1", 0, "xaa"), Some(vec![Some((1, 3)), Some((1, 2))]));
        let re = Regex::new("x*", 0).unwrap();
        assert_eq!(re.sub("-", "abxd", 0).unwrap(), "-a-b--d-");
        assert_eq!(Regex::new(r"(\w+)=(\d+)", 0).unwrap().sub(r"\2:\1", "a=1 b=2", 0).unwrap(), "1:a 2:b");
        assert_eq!(
            Regex::new(",", 0).unwrap().split("a,b,,c", 0),
            [Some("a".into()), Some("b".into()), Some("".into()), Some("c".into())]
        );
        assert!(Regex::new("a|ab", 0).unwrap().fullmatch_at(&['a', 'b'], 0).is_some());
        assert_eq!(Regex::new("(", 0).unwrap_err().msg, "missing ), unterminated subpattern");
    }

    #[test]
    fn long_inputs_do_not_overflow() {
        let text = "ab".repeat(200_000);
        let re = Regex::new("(?:ab)+$", 0).unwrap();
        assert_eq!(re.search(&text).map(|m| m.end()), Some(400_000));
    }
}
