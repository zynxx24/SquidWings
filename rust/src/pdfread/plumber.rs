//! pdfplumber on one page: characters and edges in its coordinates (y grows downwards), words,
//! lines of text, tables and crops (pdfplumber/page.py, table.py, utils/text.py, geometry.py,
//! clustering.py, with their default settings). The float operations are done in Python's order,
//! because cells and words are found by comparing positions exactly.

use std::collections::{HashMap, HashSet};

use super::interp::{Layout, Shape};
use crate::pytext;

const TOLERANCE: f64 = 3.0; // x and y tolerance for words, snap, join and intersections
const EDGE_PREFILTER: f64 = 1.0;
const EDGE_MIN_LENGTH: f64 = 3.0;

#[derive(Clone, Debug)]
pub struct PChar {
    pub text: String,
    pub x0: f64,
    pub x1: f64,
    pub top: f64,
    pub bottom: f64,
    pub size: f64,
    pub upright: bool,
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Orientation {
    H,
    V,
}

#[derive(Clone, Copy, Debug)]
struct Edge {
    x0: f64,
    x1: f64,
    top: f64,
    bottom: f64,
    width: f64,
    height: f64,
    orientation: Option<Orientation>,
}

impl Edge {
    fn bbox(&self) -> [f64; 4] {
        [self.x0, self.top, self.x1, self.bottom]
    }

    fn length(&self) -> f64 {
        if self.orientation == Some(Orientation::V) { self.height } else { self.width }
    }
}

pub struct Word {
    pub text: String,
    pub x0: f64,
    pub x1: f64,
    pub top: f64,
    pub bottom: f64,
}

/// A page, or a crop of one.
pub struct Page {
    pub bbox: [f64; 4],
    pub chars: Vec<PChar>,
    edges: Vec<Edge>,
}

pub type Refused = String;

/// pdfplumber's page geometry from the raw MediaBox: (x0, top, x1, bottom) and the height.
pub struct Geometry {
    pub bbox: [f64; 4],
    height: f64,
}

impl Geometry {
    /// `_normalize_box` then `_invert_box`.
    pub fn new(mediabox: [f64; 4]) -> Geometry {
        let (x0, x1) = if mediabox[2] < mediabox[0] { (mediabox[2], mediabox[0]) } else { (mediabox[0], mediabox[2]) };
        let (y0, y1) = if mediabox[3] < mediabox[1] { (mediabox[3], mediabox[1]) } else { (mediabox[1], mediabox[3]) };
        let mb_height = y1 - y0;
        let bbox = [x0, mb_height - y1, x1, mb_height - y0];
        Geometry { bbox, height: bbox[3] - bbox[1] }
    }

    fn top_bottom(&self, y0: f64, y1: f64) -> (f64, f64) {
        let mb_top = self.bbox[1];
        ((self.height - y1) + mb_top, (self.height - y0) + mb_top)
    }

    fn x(&self, x: f64) -> f64 {
        if self.bbox[0] != 0.0 { x + self.bbox[0] } else { x }
    }

    fn point(&self, (x, y): (f64, f64)) -> (f64, f64) {
        (self.bbox[0] + x, self.bbox[1] + self.height - y)
    }

    fn boxed(&self, shape: &Shape, orientation: Option<Orientation>) -> Edge {
        let (top, bottom) = self.top_bottom(shape.y0, shape.y1);
        Edge {
            x0: self.x(shape.x0),
            x1: self.x(shape.x1),
            top,
            bottom,
            width: shape.width,
            height: shape.height,
            orientation,
        }
    }
}

fn finite(values: &[f64]) -> bool {
    values.iter().all(|v| v.is_finite())
}

impl Page {
    /// `Page.objects` (chars, lines, rects, curves in the order pdfminer gave them) and `Page.edges`.
    pub fn new(layout: &Layout, geometry: &Geometry) -> Result<Page, Refused> {
        let mut chars = Vec::with_capacity(layout.chars.len());
        for c in &layout.chars {
            let (top, bottom) = geometry.top_bottom(c.y0, c.y1);
            let char = PChar {
                text: c.text.clone(),
                x0: geometry.x(c.x0),
                x1: geometry.x(c.x1),
                top,
                bottom,
                size: c.size,
                upright: c.upright,
            };
            if !finite(&[char.x0, char.x1, char.top, char.bottom, char.size]) {
                return Err("posisi huruf tidak terhingga".into());
            }
            chars.push(char);
        }
        let mut edges = Vec::new();
        for line in &layout.lines {
            let edge = geometry.boxed(line, None);
            let orientation = if edge.top == edge.bottom { Orientation::H } else { Orientation::V };
            edges.push(Edge { orientation: Some(orientation), ..edge });
        }
        for rect in &layout.rects {
            let r = geometry.boxed(rect, None);
            edges.push(Edge { height: 0.0, bottom: r.top, orientation: Some(Orientation::H), ..r });
            edges.push(Edge { height: 0.0, top: r.top + r.height, orientation: Some(Orientation::H), ..r });
            edges.push(Edge { width: 0.0, x1: r.x0, orientation: Some(Orientation::V), ..r });
            edges.push(Edge { width: 0.0, x0: r.x1, orientation: Some(Orientation::V), ..r });
        }
        for curve in &layout.curves {
            let pts: Vec<(f64, f64)> = curve.pts.iter().map(|&p| geometry.point(p)).collect();
            for pair in pts.windows(2) {
                let ((ax, ay), (bx, by)) = (pair[0], pair[1]);
                let orientation = if ax == bx {
                    Some(Orientation::V)
                } else if ay == by {
                    Some(Orientation::H)
                } else {
                    None
                };
                edges.push(Edge {
                    x0: ax.min(bx),
                    x1: ax.max(bx),
                    top: ay.min(by),
                    bottom: ay.max(by),
                    width: (ax - bx).abs(),
                    height: (ay - by).abs(),
                    orientation,
                });
            }
        }
        if edges.iter().any(|e| !finite(&[e.x0, e.x1, e.top, e.bottom, e.width, e.height])) {
            return Err("posisi garis tidak terhingga".into());
        }
        Ok(Page { bbox: geometry.bbox, chars, edges })
    }

    /// `_steady_sizes` in extract.py: sizes rounded to 0.001 pt.
    pub fn round_sizes(&mut self, digits: usize) {
        for c in &mut self.chars {
            c.size = pytext::round(c.size, digits);
        }
    }

    /// `page.crop(bbox)`: strict, so a box not inside the page is an error (ValueError in Python).
    pub fn crop(&self, bbox: [f64; 4]) -> Result<Page, Refused> {
        let area = |b: [f64; 4]| -> Result<f64, Refused> {
            if b[0] > b[2] || b[1] > b[3] {
                return Err("kotak potong terbalik".into());
            }
            Ok((b[2] - b[0]) * (b[3] - b[1]))
        };
        let wanted = area(bbox)?;
        if wanted == 0.0 {
            return Err("kotak potong tanpa luas".into());
        }
        let inside = overlap(bbox, self.bbox).ok_or("kotak potong di luar halaman")?;
        if area(inside)? < wanted {
            return Err("kotak potong keluar halaman".into());
        }
        let chars = self
            .chars
            .iter()
            .filter_map(|c| {
                let o = overlap([c.x0, c.top, c.x1, c.bottom], bbox)?;
                Some(PChar { x0: o[0], top: o[1], x1: o[2], bottom: o[3], ..c.clone() })
            })
            .collect();
        // Edges of a crop are not used: tables are found on the whole page only.
        Ok(Page { bbox, chars, edges: Vec::new() })
    }

    /// `page.extract_text()`: words in pdfminer order, a line break where the word's line changes.
    pub fn extract_text(&self) -> String {
        let words = words(&self.chars, false);
        let tops: Vec<f64> = words.iter().map(|(w, _)| w.top).collect();
        let clusters = cluster_ids(&tops, TOLERANCE);
        let mut out = String::new();
        let mut previous: Option<usize> = None;
        let mut line_len = 0usize;
        for ((_, chars), cluster) in words.iter().zip(clusters) {
            if previous.is_some_and(|p| p != cluster) {
                out.push('\n');
                line_len = 0;
            }
            previous = Some(cluster);
            if line_len > 0 {
                out.push(' ');
                line_len += 1;
            }
            for &i in chars {
                let text = ligature(&self.chars[i].text);
                out.push_str(text);
                line_len += text.chars().count();
            }
        }
        out
    }

    /// `page.extract_words(extra_attrs=["size"])`.
    pub fn extract_words(&self) -> Vec<Word> {
        words(&self.chars, true).into_iter().map(|(w, _)| w).collect()
    }

    /// `page.find_tables()` with the default settings: the cells of each table.
    pub fn find_tables(&self) -> Vec<Table> {
        let v =
            self.edges.iter().filter(|e| e.orientation == Some(Orientation::V) && e.height >= EDGE_PREFILTER).copied();
        let h =
            self.edges.iter().filter(|e| e.orientation == Some(Orientation::H) && e.width >= EDGE_PREFILTER).copied();
        let mut snapped = snap(v.collect(), Orientation::V);
        snapped.extend(snap(h.collect(), Orientation::H));
        let edges: Vec<Edge> = join_edges(snapped).into_iter().filter(|e| e.length() >= EDGE_MIN_LENGTH).collect();
        let intersections = intersections(&edges);
        let cells = cells(&intersections);
        cells_to_tables(cells).into_iter().map(|cells| Table { cells }).collect()
    }
}

fn overlap(a: [f64; 4], b: [f64; 4]) -> Option<[f64; 4]> {
    let left = py_max(a[0], b[0]);
    let right = py_min(a[2], b[2]);
    let bottom = py_min(a[3], b[3]);
    let top = py_max(a[1], b[1]);
    let (width, height) = (right - left, bottom - top);
    (height >= 0.0 && width >= 0.0 && height + width > 0.0).then_some([left, top, right, bottom])
}

/// Python's `max(a, b)`: the first when they are equal.
fn py_max(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

fn py_min(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

fn ligature(text: &str) -> &str {
    match text {
        "ﬀ" => "ff",
        "ﬃ" => "ffi",
        "ﬄ" => "ffl",
        "ﬁ" => "fi",
        "ﬂ" => "fl",
        "ﬆ" | "ﬅ" => "st",
        other => other,
    }
}

/// `make_cluster_dict` + lookup: each value's cluster number (clusters in sorted order, a new one
/// when a value is more than `tolerance` past the previous).
fn cluster_ids(values: &[f64], tolerance: f64) -> Vec<usize> {
    let mut sorted: Vec<f64> = values.to_vec();
    sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    sorted.dedup();
    let mut ids = Vec::with_capacity(sorted.len());
    let mut current = 0usize;
    for (i, &x) in sorted.iter().enumerate() {
        if i > 0 && x > sorted[i - 1] + tolerance {
            current += 1;
        }
        ids.push(current);
    }
    values
        .iter()
        .map(|v| {
            let at = sorted.partition_point(|s| s < v);
            ids[at.min(ids.len().saturating_sub(1))]
        })
        .collect()
}

/// `cluster_objects(xs, key, tolerance)` without preserve_order: indexes grouped by cluster, the
/// clusters in order and each keeping the objects' order (Python's sort is stable).
fn cluster_objects(values: &[f64], tolerance: f64) -> Vec<Vec<usize>> {
    let ids = cluster_ids(values, tolerance);
    let mut order: Vec<usize> = (0..values.len()).collect();
    order.sort_by_key(|&i| ids[i]);
    let mut groups: Vec<Vec<usize>> = Vec::new();
    let mut last = None;
    for i in order {
        if last != Some(ids[i]) {
            groups.push(Vec::new());
            last = Some(ids[i]);
        }
        if let Some(group) = groups.last_mut() {
            group.push(i);
        }
    }
    groups
}

fn cmp(a: f64, b: f64) -> std::cmp::Ordering {
    a.partial_cmp(&b).unwrap_or(std::cmp::Ordering::Equal)
}

/// `WordExtractor.iter_extract_tuples` with the default settings: each word with the indexes of
/// its characters. `by_size` adds `size` to the grouping key (`extra_attrs=["size"]`).
fn words(chars: &[PChar], by_size: bool) -> Vec<(Word, Vec<usize>)> {
    let mut out = Vec::new();
    let mut start = 0;
    while start < chars.len() {
        let first = &chars[start];
        let mut end = start + 1;
        while end < chars.len() && chars[end].upright == first.upright && (!by_size || chars[end].size == first.size) {
            end += 1;
        }
        let group: Vec<usize> = (start..end).collect();
        let upright = first.upright;
        // Upright text: lines by top, letters left to right. Turned text: lines by x0, top to bottom.
        let keys: Vec<f64> = group.iter().map(|&i| if upright { chars[i].top } else { chars[i].x0 }).collect();
        for cluster in cluster_objects(&keys, TOLERANCE) {
            let mut line: Vec<usize> = cluster.iter().map(|&k| group[k]).collect();
            if upright {
                line.sort_by(|&a, &b| cmp(chars[a].x0, chars[b].x0));
            } else {
                line.sort_by(|&a, &b| cmp(chars[a].top, chars[b].top).then(cmp(chars[a].bottom, chars[b].bottom)));
            }
            for word in split_words(chars, &line, upright) {
                out.push((merge(chars, &word), word));
            }
        }
        start = end;
    }
    out
}

/// `iter_chars_to_words`.
fn split_words(chars: &[PChar], line: &[usize], upright: bool) -> Vec<Vec<usize>> {
    let mut words = Vec::new();
    let mut current: Vec<usize> = Vec::new();
    for &i in line {
        let c = &chars[i];
        if pytext::all_space(&c.text) {
            if !current.is_empty() {
                words.push(std::mem::take(&mut current));
            }
        } else if c.text.is_empty() {
            // `text in ""` is true for the empty text: it is a word of its own
            if !current.is_empty() {
                words.push(std::mem::take(&mut current));
            }
            words.push(vec![i]);
        } else if let Some(&prev) = current.last()
            && begins_new_word(&chars[prev], c, upright)
        {
            words.push(std::mem::take(&mut current));
            current.push(i);
        } else {
            current.push(i);
        }
    }
    if !current.is_empty() {
        words.push(current);
    }
    words
}

fn begins_new_word(prev: &PChar, curr: &PChar, upright: bool) -> bool {
    let (ax, bx, cx, ay, cy) = if upright {
        (prev.x0, prev.x1, curr.x0, prev.top, curr.top)
    } else {
        (prev.top, prev.bottom, curr.top, prev.x0, curr.x0)
    };
    cx < ax || cx > bx + TOLERANCE || (cy - ay).abs() > TOLERANCE
}

fn merge(chars: &[PChar], word: &[usize]) -> Word {
    let mut w = Word {
        text: String::new(),
        x0: f64::INFINITY,
        x1: f64::NEG_INFINITY,
        top: f64::INFINITY,
        bottom: f64::NEG_INFINITY,
    };
    for &i in word {
        let c = &chars[i];
        w.x0 = py_min(w.x0, c.x0);
        w.top = py_min(w.top, c.top);
        w.x1 = py_max(w.x1, c.x1);
        w.bottom = py_max(w.bottom, c.bottom);
        w.text.push_str(ligature(&c.text));
    }
    w
}

/// `utils.extract_text(chars)` (a table cell): words, then lines by top, joined.
fn extract_text(chars: &[PChar]) -> String {
    let found = words(chars, false);
    let tops: Vec<f64> = found.iter().map(|(w, _)| w.top).collect();
    cluster_objects(&tops, TOLERANCE)
        .iter()
        .map(|line| line.iter().map(|&i| found[i].0.text.as_str()).collect::<Vec<_>>().join(" "))
        .collect::<Vec<_>>()
        .join("\n")
}

/// `snap_objects`: edges within the tolerance moved to their average, cluster by cluster.
fn snap(edges: Vec<Edge>, orientation: Orientation) -> Vec<Edge> {
    let key = |e: &Edge| if orientation == Orientation::V { e.x0 } else { e.top };
    let values: Vec<f64> = edges.iter().map(key).collect();
    let mut out = Vec::with_capacity(edges.len());
    for cluster in cluster_objects(&values, TOLERANCE) {
        let avg = pytext::fsum_like_python(cluster.iter().map(|&i| values[i])) / cluster.len() as f64;
        for &i in &cluster {
            let mut e = edges[i];
            let shift = avg - values[i];
            if orientation == Orientation::V {
                e.x0 += shift;
                e.x1 += shift;
            } else {
                e.top += shift;
                e.bottom += shift;
            }
            out.push(e);
        }
    }
    out
}

/// `merge_edges` after snapping: edges on one line joined where they meet or nearly meet.
fn join_edges(edges: Vec<Edge>) -> Vec<Edge> {
    let group = |e: &Edge| -> (u8, f64) {
        match e.orientation {
            Some(Orientation::H) => (0, e.top),
            _ => (1, e.x0),
        }
    };
    let mut sorted = edges;
    sorted.sort_by(|a, b| {
        let (ga, gb) = (group(a), group(b));
        ga.0.cmp(&gb.0).then(cmp(ga.1, gb.1))
    });
    let mut out = Vec::new();
    let mut start = 0;
    while start < sorted.len() {
        let key = group(&sorted[start]);
        let mut end = start + 1;
        while end < sorted.len() && group(&sorted[end]) == key {
            end += 1;
        }
        let mut items: Vec<Edge> = sorted[start..end].to_vec();
        let horizontal = key.0 == 0;
        if horizontal {
            items.sort_by(|a, b| cmp(a.x0, b.x0));
        } else {
            items.sort_by(|a, b| cmp(a.top, b.top));
        }
        let mut joined = vec![items[0]];
        for e in &items[1..] {
            let last = joined.last_mut().expect("joined starts with one edge");
            if horizontal {
                if e.x0 <= last.x1 + TOLERANCE {
                    if e.x1 > last.x1 {
                        last.x1 = e.x1;
                        last.width = e.x1 - last.x0;
                    }
                } else {
                    joined.push(*e);
                }
            } else if e.top <= last.bottom + TOLERANCE {
                if e.bottom > last.bottom {
                    let diff = e.bottom - last.bottom;
                    last.bottom = e.bottom;
                    last.height += diff;
                }
            } else {
                joined.push(*e);
            }
        }
        out.extend(joined);
        start = end;
    }
    out
}

type Point = (f64, f64);

fn point_key((x, y): Point) -> (u64, u64) {
    // 0.0 and -0.0 are one key in a Python dict
    ((x + 0.0).to_bits(), (y + 0.0).to_bits())
}

struct Vertex {
    point: Point,
    v: Vec<[f64; 4]>,
    h: Vec<[f64; 4]>,
}

/// `edges_to_intersections`.
fn intersections(edges: &[Edge]) -> Vec<Vertex> {
    let mut v: Vec<&Edge> = edges.iter().filter(|e| e.orientation == Some(Orientation::V)).collect();
    let mut h: Vec<&Edge> = edges.iter().filter(|e| e.orientation == Some(Orientation::H)).collect();
    v.sort_by(|a, b| cmp(a.x0, b.x0).then(cmp(a.top, b.top)));
    h.sort_by(|a, b| cmp(a.top, b.top).then(cmp(a.x0, b.x0)));
    let mut index: HashMap<(u64, u64), usize> = HashMap::new();
    let mut out: Vec<Vertex> = Vec::new();
    for ve in &v {
        for he in &h {
            if ve.top <= he.top + TOLERANCE
                && ve.bottom >= he.top - TOLERANCE
                && ve.x0 >= he.x0 - TOLERANCE
                && ve.x0 <= he.x1 + TOLERANCE
            {
                let point = (ve.x0, he.top);
                let at = *index.entry(point_key(point)).or_insert_with(|| {
                    out.push(Vertex { point, v: Vec::new(), h: Vec::new() });
                    out.len() - 1
                });
                out[at].v.push(ve.bbox());
                out[at].h.push(he.bbox());
            }
        }
    }
    out
}

fn shares(a: &[[f64; 4]], b: &[[f64; 4]]) -> bool {
    a.iter().any(|x| b.iter().any(|y| x == y))
}

/// `intersections_to_cells`: for each corner, the smallest box whose four sides are drawn.
fn cells(vertices: &[Vertex]) -> Vec<[f64; 4]> {
    let mut order: Vec<usize> = (0..vertices.len()).collect();
    order.sort_by(|&a, &b| {
        let (pa, pb) = (vertices[a].point, vertices[b].point);
        cmp(pa.0, pb.0).then(cmp(pa.1, pb.1))
    });
    let index: HashMap<(u64, u64), usize> = vertices.iter().enumerate().map(|(i, v)| (point_key(v.point), i)).collect();
    let connects = |a: usize, b: usize| -> bool {
        let (p1, p2) = (vertices[a].point, vertices[b].point);
        (p1.0 == p2.0 && shares(&vertices[a].v, &vertices[b].v))
            || (p1.1 == p2.1 && shares(&vertices[a].h, &vertices[b].h))
    };
    let mut out = Vec::new();
    for (n, &i) in order.iter().enumerate() {
        if n + 1 == order.len() {
            break;
        }
        let pt = vertices[i].point;
        let rest = &order[n + 1..];
        let below: Vec<usize> = rest.iter().copied().filter(|&j| vertices[j].point.0 == pt.0).collect();
        let right: Vec<usize> = rest.iter().copied().filter(|&j| vertices[j].point.1 == pt.1).collect();
        'search: for &b in &below {
            if !connects(i, b) {
                continue;
            }
            for &r in &right {
                if !connects(i, r) {
                    continue;
                }
                let corner = (vertices[r].point.0, vertices[b].point.1);
                if let Some(&c) = index.get(&point_key(corner))
                    && connects(c, r)
                    && connects(c, b)
                {
                    out.push([pt.0, pt.1, corner.0, corner.1]);
                    break 'search;
                }
            }
        }
    }
    out
}

/// `cells_to_tables`: cells that share a corner make one table; tables of one cell are dropped.
fn cells_to_tables(cells: Vec<[f64; 4]>) -> Vec<Vec<[f64; 4]>> {
    let corners = |c: &[f64; 4]| [(c[0], c[1]), (c[0], c[3]), (c[2], c[1]), (c[2], c[3])];
    let mut remaining = cells;
    let mut current_corners: HashSet<(u64, u64)> = HashSet::new();
    let mut current: Vec<[f64; 4]> = Vec::new();
    let mut tables = Vec::new();
    while !remaining.is_empty() {
        let initial = current.len();
        let snapshot = remaining.clone();
        for cell in snapshot {
            let cell_corners = corners(&cell);
            let take = current.is_empty() || cell_corners.iter().any(|&p| current_corners.contains(&point_key(p)));
            if take {
                current_corners.extend(cell_corners.iter().map(|&p| point_key(p)));
                current.push(cell);
                if let Some(at) = remaining.iter().position(|c| *c == cell) {
                    remaining.remove(at);
                }
            }
        }
        if current.len() == initial {
            tables.push(std::mem::take(&mut current));
            current_corners.clear();
        }
    }
    if !current.is_empty() {
        tables.push(current);
    }
    let first = |t: &Vec<[f64; 4]>| {
        t.iter()
            .map(|c| (c[1], c[0]))
            .fold((f64::INFINITY, f64::INFINITY), |m, p| if cmp(p.0, m.0).then(cmp(p.1, m.1)).is_lt() { p } else { m })
    };
    tables.sort_by(|a, b| {
        let (fa, fb) = (first(a), first(b));
        cmp(fa.0, fb.0).then(cmp(fa.1, fb.1))
    });
    tables.into_iter().filter(|t| t.len() > 1).collect()
}

pub struct Table {
    cells: Vec<[f64; 4]>,
}

impl Table {
    pub fn bbox(&self) -> [f64; 4] {
        let mut b = self.cells[0];
        for c in &self.cells[1..] {
            b = [py_min(b[0], c[0]), py_min(b[1], c[1]), py_max(b[2], c[2]), py_max(b[3], c[3])];
        }
        b
    }

    /// `Table.rows`: cells by top, each row with a slot for every column start.
    fn rows(&self) -> Vec<Vec<Option<[f64; 4]>>> {
        let mut sorted = self.cells.clone();
        sorted.sort_by(|a, b| cmp(a[1], b[1]).then(cmp(a[0], b[0])));
        let mut xs: Vec<f64> = self.cells.iter().map(|c| c[0]).collect();
        xs.sort_by(|a, b| cmp(*a, *b));
        xs.dedup();
        let mut rows = Vec::new();
        let mut start = 0;
        while start < sorted.len() {
            let mut end = start + 1;
            while end < sorted.len() && sorted[end][1] == sorted[start][1] {
                end += 1;
            }
            let row = &sorted[start..end];
            rows.push(xs.iter().map(|&x| row.iter().rev().find(|c| c[0] == x).copied()).collect());
            start = end;
        }
        rows
    }

    /// `Table.extract()`: each cell's text, None where a row has no cell in a column.
    pub fn extract(&self, chars: &[PChar]) -> Vec<Vec<Option<String>>> {
        let inside = |c: &PChar, b: &[f64; 4]| {
            let v_mid = (c.top + c.bottom) / 2.0;
            let h_mid = (c.x0 + c.x1) / 2.0;
            h_mid >= b[0] && h_mid < b[2] && v_mid >= b[1] && v_mid < b[3]
        };
        self.rows()
            .iter()
            .map(|row| {
                let present: Vec<&[f64; 4]> = row.iter().flatten().collect();
                let bbox = [
                    present.iter().map(|c| c[0]).fold(f64::INFINITY, py_min),
                    present.iter().map(|c| c[1]).fold(f64::INFINITY, py_min),
                    present.iter().map(|c| c[2]).fold(f64::NEG_INFINITY, py_max),
                    present.iter().map(|c| c[3]).fold(f64::NEG_INFINITY, py_max),
                ];
                let row_chars: Vec<&PChar> = chars.iter().filter(|c| inside(c, &bbox)).collect();
                row.iter()
                    .map(|cell| {
                        cell.map(|cell| {
                            let cell_chars: Vec<PChar> =
                                row_chars.iter().filter(|c| inside(c, &cell)).map(|c| (*c).clone()).collect();
                            if cell_chars.is_empty() { String::new() } else { extract_text(&cell_chars) }
                        })
                    })
                    .collect()
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ch(text: &str, x0: f64, top: f64) -> PChar {
        PChar { text: text.into(), x0, x1: x0 + 5.0, top, bottom: top + 10.0, size: 10.0, upright: true }
    }

    fn page(chars: Vec<PChar>) -> Page {
        Page { bbox: [0.0, 0.0, 600.0, 800.0], chars, edges: Vec::new() }
    }

    #[test]
    fn clusters_follow_sorted_gaps() {
        assert_eq!(cluster_ids(&[10.0, 1.0, 3.5, 20.0], 3.0), vec![1, 0, 0, 2]);
        assert_eq!(cluster_objects(&[10.0, 1.0, 3.5, 20.0], 3.0), vec![vec![1, 2], vec![0], vec![3]]);
    }

    #[test]
    fn words_and_lines_like_pdfplumber() {
        let p = page(vec![
            ch("H", 10.0, 10.0),
            ch("i", 15.0, 10.0),
            ch(" ", 20.0, 10.0),
            ch("y", 25.0, 10.0),
            ch("o", 10.0, 30.0),
            ch("ﬁ", 30.0, 10.0),
        ]);
        // "ﬁ" follows "y" on the first line in the content order; the line break comes where the
        // word's line changes, not by position (presorted)
        assert_eq!(p.extract_text(), "Hi yfi\no");
        assert_eq!(extract_text(&p.chars), "Hi yfi\no");
        let words = p.extract_words();
        assert_eq!(words.iter().map(|w| w.text.as_str()).collect::<Vec<_>>(), ["Hi", "yfi", "o"]);
    }

    #[test]
    fn grid_of_rects_is_a_table() {
        let geometry = Geometry::new([0.0, 0.0, 200.0, 200.0]);
        let mut layout = Layout::default();
        for (x, y) in [(10.0, 10.0), (60.0, 10.0), (10.0, 60.0), (60.0, 60.0)] {
            layout.rects.push(Shape {
                x0: x,
                y0: y,
                x1: x + 50.0,
                y1: y + 50.0,
                width: 50.0,
                height: 50.0,
                pts: Vec::new(),
            });
        }
        let page = Page::new(&layout, &geometry).unwrap();
        let tables = page.find_tables();
        assert_eq!(tables.len(), 1);
        assert_eq!(tables[0].bbox(), [10.0, 90.0, 110.0, 190.0]);
        let chars =
            vec![PChar { text: "a".into(), x0: 20.0, x1: 25.0, top: 100.0, bottom: 110.0, size: 10.0, upright: true }];
        let rows = tables[0].extract(&chars);
        assert_eq!(
            rows,
            vec![vec![Some("a".to_string()), Some(String::new())], vec![Some(String::new()), Some(String::new())]]
        );
    }

    #[test]
    fn crop_clips_and_checks_the_box() {
        let p = page(vec![ch("a", 10.0, 10.0), ch("b", 10.0, 100.0)]);
        let cropped = p.crop([0.0, 0.0, 600.0, 15.0]).unwrap();
        assert_eq!(cropped.chars.len(), 1);
        assert_eq!(cropped.chars[0].bottom, 15.0);
        assert!(p.crop([0.0, 0.0, 700.0, 15.0]).is_err());
        assert!(p.crop([0.0, 10.0, 600.0, 10.0]).is_err());
    }
}
