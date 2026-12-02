//! The parts of stb_truetype v1.28 the Studio engine used (addons/studio/engine/vendor/stb_truetype.h),
//! ported step for step so glyph outlines, advances and kerning are the same numbers: font offset,
//! table lookup, the cmap formats 0/4/6/12/13, horizontal metrics, kerning from GPOS pair adjustment
//! then the `kern` table, and TrueType (`glyf`) outlines including composites.
//!
//! Unlike stb, every read is bounds checked (a broken font gives no outline, never a crash), and
//! composite glyphs nest at most eight deep. Fonts with CFF outlines (`OTTO` without `glyf`) are not
//! read; the Studio ships and downloads TrueType files.

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum VType {
    Move,
    Line,
    Curve,
}

/// stbtt_vertex: coordinates in font units, as 16-bit integers.
#[derive(Clone, Copy, Debug)]
pub struct Vertex {
    pub kind: VType,
    pub x: i16,
    pub y: i16,
    pub cx: i16,
    pub cy: i16,
}

pub struct Font {
    data: Vec<u8>,
    loca: usize,
    head: usize,
    glyf: usize,
    hhea: usize,
    hmtx: usize,
    kern: usize,
    gpos: usize,
    index_map: usize,
    num_glyphs: i32,
    index_to_loc: u16,
}

const MAX_COMPOSITE_DEPTH: u32 = 8;

fn byte(d: &[u8], at: usize) -> u8 {
    d.get(at).copied().unwrap_or(0)
}
fn ushort(d: &[u8], at: usize) -> u16 {
    u16::from(byte(d, at)) << 8 | u16::from(byte(d, at.wrapping_add(1)))
}
fn short(d: &[u8], at: usize) -> i16 {
    ushort(d, at) as i16
}
fn ulong(d: &[u8], at: usize) -> u32 {
    u32::from(ushort(d, at)) << 16 | u32::from(ushort(d, at.wrapping_add(2)))
}

fn tag(d: &[u8], at: usize, t: &[u8; 4]) -> bool {
    d.get(at..at + 4) == Some(&t[..])
}

fn is_font(d: &[u8]) -> bool {
    tag(d, 0, b"1\0\0\0") || tag(d, 0, b"typ1") || tag(d, 0, b"OTTO") || tag(d, 0, &[0, 1, 0, 0]) || tag(d, 0, b"true")
}

/// stbtt_GetFontOffsetForIndex(data, 0).
fn font_offset(d: &[u8]) -> Option<usize> {
    if is_font(d) {
        return Some(0);
    }
    if tag(d, 0, b"ttcf") && (ulong(d, 4) == 0x0001_0000 || ulong(d, 4) == 0x0002_0000) {
        if (ulong(d, 8) as i32) < 1 {
            return None;
        }
        return Some(ulong(d, 12) as usize);
    }
    None
}

fn find_table(d: &[u8], start: usize, name: &[u8; 4]) -> usize {
    let count = ushort(d, start + 4) as usize;
    (0..count).map(|i| start + 12 + 16 * i).find(|&loc| tag(d, loc, name)).map_or(0, |loc| ulong(d, loc + 8) as usize)
}

impl Font {
    /// stbtt_InitFont at the first font of the file. None when stb would refuse it (or it is CFF).
    pub fn new(data: Vec<u8>) -> Option<Font> {
        let start = font_offset(&data)?;
        let d = &data;
        let cmap = find_table(d, start, b"cmap");
        let mut font = Font {
            loca: find_table(d, start, b"loca"),
            head: find_table(d, start, b"head"),
            glyf: find_table(d, start, b"glyf"),
            hhea: find_table(d, start, b"hhea"),
            hmtx: find_table(d, start, b"hmtx"),
            kern: find_table(d, start, b"kern"),
            gpos: find_table(d, start, b"GPOS"),
            index_map: 0,
            num_glyphs: 0xffff,
            index_to_loc: 0,
            data: Vec::new(),
        };
        if cmap == 0 || font.head == 0 || font.hhea == 0 || font.hmtx == 0 || font.glyf == 0 || font.loca == 0 {
            return None;
        }
        let maxp = find_table(d, start, b"maxp");
        if maxp != 0 {
            font.num_glyphs = i32::from(ushort(d, maxp + 4));
        }
        let mut symbol_map = 0;
        for i in 0..ushort(d, cmap + 2) as usize {
            let record = cmap + 4 + 8 * i;
            match ushort(d, record) {
                3 => match ushort(d, record + 2) {
                    1 | 10 => font.index_map = cmap + ulong(d, record + 4) as usize,
                    0 => symbol_map = cmap + ulong(d, record + 4) as usize,
                    _ => {}
                },
                0 => font.index_map = cmap + ulong(d, record + 4) as usize,
                _ => {}
            }
        }
        if font.index_map == 0 {
            font.index_map = symbol_map;
        }
        if font.index_map == 0 {
            return None;
        }
        font.index_to_loc = ushort(d, font.head + 50);
        font.data = data;
        Some(font)
    }

    /// stbtt_FindGlyphIndex.
    pub fn glyph(&self, codepoint: i32) -> i32 {
        let d = &self.data;
        let map = self.index_map;
        match ushort(d, map) {
            0 => {
                let bytes = i32::from(ushort(d, map + 2));
                if codepoint < bytes - 6 && codepoint >= 0 {
                    i32::from(byte(d, map + 6 + codepoint as usize))
                } else {
                    0
                }
            }
            6 => {
                let first = u32::from(ushort(d, map + 6));
                let count = u32::from(ushort(d, map + 8));
                let c = codepoint as u32;
                if c >= first && c < first + count {
                    i32::from(ushort(d, map + 10 + (c - first) as usize * 2))
                } else {
                    0
                }
            }
            4 => self.glyph_format4(codepoint),
            f @ (12 | 13) => {
                let groups = ulong(d, map + 12) as i32;
                let (mut low, mut high) = (0i32, groups);
                let c = codepoint as u32;
                while low < high {
                    let mid = low + ((high - low) >> 1);
                    let at = map + 16 + mid as usize * 12;
                    let (start_char, end_char) = (ulong(d, at), ulong(d, at + 4));
                    if c < start_char {
                        high = mid;
                    } else if c > end_char {
                        low = mid + 1;
                    } else {
                        let start_glyph = ulong(d, at + 8);
                        return if f == 12 {
                            start_glyph.wrapping_add(c).wrapping_sub(start_char) as i32
                        } else {
                            start_glyph as i32
                        };
                    }
                }
                0
            }
            _ => 0,
        }
    }

    fn glyph_format4(&self, codepoint: i32) -> i32 {
        let d = &self.data;
        let map = self.index_map;
        let segcount = (ushort(d, map + 6) >> 1) as usize;
        let mut search_range = (ushort(d, map + 8) >> 1) as usize;
        let mut entry_selector = ushort(d, map + 10);
        let range_shift = (ushort(d, map + 12) >> 1) as usize;
        let end_count = map + 14;
        let mut search = end_count;
        if !(0..=0xffff).contains(&codepoint) {
            return 0;
        }
        if codepoint >= i32::from(ushort(d, search + range_shift * 2)) {
            search += range_shift * 2;
        }
        search = search.wrapping_sub(2);
        while entry_selector != 0 {
            search_range >>= 1;
            let end = ushort(d, search.wrapping_add(search_range * 2));
            if codepoint > i32::from(end) {
                search = search.wrapping_add(search_range * 2);
            }
            entry_selector -= 1;
        }
        search = search.wrapping_add(2);
        let item = (search.wrapping_sub(end_count) >> 1) as u16 as usize;
        let start = ushort(d, map + 14 + segcount * 2 + 2 + 2 * item);
        let last = ushort(d, end_count + 2 * item);
        if codepoint < i32::from(start) || codepoint > i32::from(last) {
            return 0;
        }
        let offset = ushort(d, map + 14 + segcount * 6 + 2 + 2 * item) as usize;
        let delta = short(d, map + 14 + segcount * 4 + 2 + 2 * item);
        if offset == 0 {
            return i32::from((codepoint as u16).wrapping_add(delta as u16));
        }
        let at = offset + (codepoint - i32::from(start)) as usize * 2 + map + 14 + segcount * 6 + 2 + 2 * item;
        let index = ushort(d, at);
        i32::from(if index != 0 { index.wrapping_add(delta as u16) } else { index })
    }

    pub fn scale_for_em(&self, pixels: f32) -> f32 {
        pixels / f32::from(ushort(&self.data, self.head + 18))
    }

    /// (ascent, descent, line gap) from hhea.
    pub fn v_metrics(&self) -> (i32, i32, i32) {
        let d = &self.data;
        (i32::from(short(d, self.hhea + 4)), i32::from(short(d, self.hhea + 6)), i32::from(short(d, self.hhea + 8)))
    }

    /// stbtt_GetGlyphHMetrics: the advance width.
    pub fn advance(&self, glyph: i32) -> i32 {
        let d = &self.data;
        let long = i32::from(ushort(d, self.hhea + 34));
        let at = if glyph < long { 4 * glyph } else { 4 * (long - 1) };
        if at < 0 {
            return 0;
        }
        i32::from(short(d, self.hmtx + at as usize))
    }

    /// stbtt_GetGlyphKernAdvance.
    pub fn kern(&self, g1: i32, g2: i32) -> i32 {
        let mut advance = 0;
        if self.gpos != 0 {
            advance = self.gpos_advance(g1, g2);
        }
        if self.kern != 0 && advance == 0 {
            advance = self.kern_advance(g1, g2);
        }
        advance
    }

    /// stbtt_GetCodepointKernAdvance.
    pub fn has_kerning(&self) -> bool {
        self.kern != 0 || self.gpos != 0
    }

    fn kern_advance(&self, g1: i32, g2: i32) -> i32 {
        let d = &self.data;
        let k = self.kern;
        if ushort(d, k + 2) < 1 || ushort(d, k + 8) != 1 {
            return 0;
        }
        let (mut l, mut r) = (0i32, i32::from(ushort(d, k + 10)) - 1);
        let needle = (g1 as u32) << 16 | g2 as u32;
        while l <= r {
            let m = (l + r) >> 1;
            let straw = ulong(d, k + 18 + m as usize * 6);
            if needle < straw {
                r = m - 1;
            } else if needle > straw {
                l = m + 1;
            } else {
                return i32::from(short(d, k + 22 + m as usize * 6));
            }
        }
        0
    }

    fn gpos_advance(&self, g1: i32, g2: i32) -> i32 {
        let d = &self.data;
        let base = self.gpos;
        if ushort(d, base) != 1 || ushort(d, base + 2) > 1 {
            return 0;
        }
        let list = base + ushort(d, base + 8) as usize;
        for i in 0..ushort(d, list) as usize {
            let lookup = list + ushort(d, list + 2 + 2 * i) as usize;
            let kind = ushort(d, lookup);
            let subtables = ushort(d, lookup + 4) as usize;
            if kind != 2 && kind != 9 {
                continue;
            }
            for sti in 0..subtables {
                let mut table = lookup + ushort(d, lookup + 6 + 2 * sti) as usize;
                if kind == 9 {
                    if ushort(d, table) != 1 || ushort(d, table + 2) != 2 {
                        continue;
                    }
                    table = table.wrapping_add(ulong(d, table + 4) as usize);
                }
                let format = ushort(d, table);
                let coverage = coverage_index(d, table + ushort(d, table + 2) as usize, g1);
                if coverage == -1 {
                    continue;
                }
                let (vf1, vf2) = (ushort(d, table + 4), ushort(d, table + 6));
                let supported = (vf1 == 4 || vf1 == 68) && vf2 == 0;
                let pair_size = if vf1 == 68 { 4 } else { 2 };
                match format {
                    1 => {
                        if !supported {
                            return 0;
                        }
                        let set_count = i32::from(ushort(d, table + 8));
                        let pair_table = table + ushort(d, table + 10 + 2 * coverage as usize) as usize;
                        let count = i32::from(ushort(d, pair_table));
                        if coverage >= set_count {
                            return 0;
                        }
                        let (mut l, mut r) = (0i32, count - 1);
                        while l <= r {
                            let m = (l + r) >> 1;
                            let pair = pair_table + 2 + (2 + pair_size) * m as usize;
                            let straw = i32::from(ushort(d, pair));
                            if g2 < straw {
                                r = m - 1;
                            } else if g2 > straw {
                                l = m + 1;
                            } else {
                                return i32::from(short(d, pair + 2));
                            }
                        }
                    }
                    2 => {
                        if !supported {
                            return 0;
                        }
                        let c1 = glyph_class(d, table + ushort(d, table + 8) as usize, g1);
                        let c2 = glyph_class(d, table + ushort(d, table + 10) as usize, g2);
                        let (n1, n2) = (i32::from(ushort(d, table + 12)), i32::from(ushort(d, table + 14)));
                        if c1 < 0 || c1 >= n1 || c2 < 0 || c2 >= n2 {
                            return 0;
                        }
                        let records = table + 16 + pair_size * (c1 * n2) as usize;
                        return i32::from(short(d, records + pair_size * c2 as usize));
                    }
                    _ => return 0,
                }
            }
        }
        0
    }

    fn glyf_offset(&self, glyph: i32) -> Option<usize> {
        if glyph < 0 || glyph >= self.num_glyphs || self.index_to_loc >= 2 {
            return None;
        }
        let d = &self.data;
        let g = glyph as usize;
        let (g1, g2) = if self.index_to_loc == 0 {
            (
                self.glyf + ushort(d, self.loca + g * 2) as usize * 2,
                self.glyf + ushort(d, self.loca + g * 2 + 2) as usize * 2,
            )
        } else {
            (self.glyf + ulong(d, self.loca + g * 4) as usize, self.glyf + ulong(d, self.loca + g * 4 + 4) as usize)
        };
        if g1 == g2 { None } else { Some(g1) }
    }

    /// stbtt_GetGlyphShape for a TrueType glyph.
    pub fn shape(&self, glyph: i32) -> Vec<Vertex> {
        self.shape_at(glyph, 0)
    }

    fn shape_at(&self, glyph: i32, depth: u32) -> Vec<Vertex> {
        let Some(g) = self.glyf_offset(glyph) else { return Vec::new() };
        let d = &self.data;
        let contours = short(d, g);
        if contours > 0 {
            simple_shape(d, g, contours as usize)
        } else if contours < 0 && depth < MAX_COMPOSITE_DEPTH {
            self.composite_shape(g, depth)
        } else {
            Vec::new()
        }
    }

    fn composite_shape(&self, g: usize, depth: u32) -> Vec<Vertex> {
        let d = &self.data;
        let mut out: Vec<Vertex> = Vec::new();
        let mut comp = g + 10;
        loop {
            let flags = ushort(d, comp);
            let index = ushort(d, comp + 2);
            comp += 4;
            let mut mtx = [1.0f32, 0.0, 0.0, 1.0, 0.0, 0.0];
            if flags & 2 != 0 {
                if flags & 1 != 0 {
                    mtx[4] = f32::from(short(d, comp));
                    mtx[5] = f32::from(short(d, comp + 2));
                    comp += 4;
                } else {
                    mtx[4] = f32::from(byte(d, comp) as i8);
                    mtx[5] = f32::from(byte(d, comp + 1) as i8);
                    comp += 2;
                }
            }
            if flags & (1 << 3) != 0 {
                let s = f32::from(short(d, comp)) / 16384.0;
                mtx[0] = s;
                mtx[3] = s;
                mtx[1] = 0.0;
                mtx[2] = 0.0;
                comp += 2;
            } else if flags & (1 << 6) != 0 {
                mtx[0] = f32::from(short(d, comp)) / 16384.0;
                mtx[1] = 0.0;
                mtx[2] = 0.0;
                mtx[3] = f32::from(short(d, comp + 2)) / 16384.0;
                comp += 4;
            } else if flags & (1 << 7) != 0 {
                for (k, slot) in mtx.iter_mut().take(4).enumerate() {
                    *slot = f32::from(short(d, comp + 2 * k)) / 16384.0;
                }
                comp += 8;
            }
            let m = (mtx[0] * mtx[0] + mtx[1] * mtx[1]).sqrt();
            let n = (mtx[2] * mtx[2] + mtx[3] * mtx[3]).sqrt();
            if flags & (1 << 11) != 0 && flags & (1 << 12) == 0 {
                mtx[4] *= m;
                mtx[5] *= n;
            }
            let mut part = self.shape_at(i32::from(index), depth + 1);
            for v in &mut part {
                let (x, y) = (f32::from(v.x), f32::from(v.y));
                v.x = (mtx[0] * x + mtx[2] * y + mtx[4]) as i16;
                v.y = (mtx[1] * x + mtx[3] * y + mtx[5]) as i16;
                let (x, y) = (f32::from(v.cx), f32::from(v.cy));
                v.cx = (mtx[0] * x + mtx[2] * y + mtx[4]) as i16;
                v.cy = (mtx[1] * x + mtx[3] * y + mtx[5]) as i16;
            }
            out.extend(part);
            if flags & (1 << 5) == 0 {
                break;
            }
        }
        out
    }
}

fn vertex(kind: VType, x: i32, y: i32, cx: i32, cy: i32) -> Vertex {
    Vertex { kind, x: x as i16, y: y as i16, cx: cx as i16, cy: cy as i16 }
}

/// stbtt__GetGlyphShapeTT for a glyph with contours.
fn simple_shape(d: &[u8], g: usize, contours: usize) -> Vec<Vertex> {
    let end_pts = g + 10;
    let ins = ushort(d, g + 10 + contours * 2) as usize;
    let mut p = g + 10 + contours * 2 + 2 + ins;
    let n = 1 + ushort(d, end_pts + contours * 2 - 2) as usize;
    // The points as stb reads them: flags, then x, then y.
    let mut flags_of = vec![0u8; n];
    let (mut flags, mut repeat) = (0u8, 0u8);
    for slot in flags_of.iter_mut() {
        if repeat == 0 {
            flags = byte(d, p);
            p += 1;
            if flags & 8 != 0 {
                repeat = byte(d, p);
                p += 1;
            }
        } else {
            repeat -= 1;
        }
        *slot = flags;
    }
    let mut xs = vec![0i16; n];
    let mut x: i32 = 0;
    for i in 0..n {
        let f = flags_of[i];
        if f & 2 != 0 {
            let dx = i32::from(byte(d, p));
            p += 1;
            x += if f & 16 != 0 { dx } else { -dx };
        } else if f & 16 == 0 {
            x += i32::from((u16::from(byte(d, p)) * 256 + u16::from(byte(d, p + 1))) as i16);
            p += 2;
        }
        xs[i] = x as i16;
    }
    let mut ys = vec![0i16; n];
    let mut y: i32 = 0;
    for i in 0..n {
        let f = flags_of[i];
        if f & 4 != 0 {
            let dy = i32::from(byte(d, p));
            p += 1;
            y += if f & 32 != 0 { dy } else { -dy };
        } else if f & 32 == 0 {
            y += i32::from((u16::from(byte(d, p)) * 256 + u16::from(byte(d, p + 1))) as i16);
            p += 2;
        }
        ys[i] = y as i16;
    }
    let mut out = Vec::with_capacity(n + 2 * contours);
    let (mut sx, mut sy, mut cx, mut cy, mut scx, mut scy) = (0i32, 0i32, 0i32, 0i32, 0i32, 0i32);
    let (mut was_off, mut start_off) = (false, false);
    let (mut next_move, mut j) = (0usize, 0usize);
    let mut i = 0;
    while i < n {
        let f = flags_of[i];
        let (x, y) = (i32::from(xs[i]), i32::from(ys[i]));
        if next_move == i {
            if i != 0 {
                close_shape(&mut out, was_off, start_off, (sx, sy, scx, scy, cx, cy));
            }
            start_off = f & 1 == 0 && i < ushort(d, end_pts + j * 2) as usize;
            if start_off && i + 1 < n {
                scx = x;
                scy = y;
                if flags_of[i + 1] & 1 == 0 {
                    sx = (x + i32::from(xs[i + 1])) >> 1;
                    sy = (y + i32::from(ys[i + 1])) >> 1;
                } else {
                    sx = i32::from(xs[i + 1]);
                    sy = i32::from(ys[i + 1]);
                    i += 1;
                }
            } else {
                start_off = false;
                sx = x;
                sy = y;
            }
            out.push(vertex(VType::Move, sx, sy, 0, 0));
            was_off = false;
            next_move = 1 + ushort(d, end_pts + j * 2) as usize;
            j += 1;
        } else if f & 1 == 0 {
            if was_off {
                out.push(vertex(VType::Curve, (cx + x) >> 1, (cy + y) >> 1, cx, cy));
            }
            cx = x;
            cy = y;
            was_off = true;
        } else {
            if was_off {
                out.push(vertex(VType::Curve, x, y, cx, cy));
            } else {
                out.push(vertex(VType::Line, x, y, 0, 0));
            }
            was_off = false;
        }
        i += 1;
    }
    close_shape(&mut out, was_off, start_off, (sx, sy, scx, scy, cx, cy));
    out
}

fn close_shape(
    out: &mut Vec<Vertex>,
    was_off: bool,
    start_off: bool,
    (sx, sy, scx, scy, cx, cy): (i32, i32, i32, i32, i32, i32),
) {
    if start_off {
        if was_off {
            out.push(vertex(VType::Curve, (cx + scx) >> 1, (cy + scy) >> 1, cx, cy));
        }
        out.push(vertex(VType::Curve, sx, sy, scx, scy));
    } else if was_off {
        out.push(vertex(VType::Curve, sx, sy, cx, cy));
    } else {
        out.push(vertex(VType::Line, sx, sy, 0, 0));
    }
}

fn coverage_index(d: &[u8], table: usize, glyph: i32) -> i32 {
    match ushort(d, table) {
        1 => {
            let count = i32::from(ushort(d, table + 2));
            let (mut l, mut r) = (0i32, count - 1);
            while l <= r {
                let m = (l + r) >> 1;
                let straw = i32::from(ushort(d, table + 4 + 2 * m as usize));
                if glyph < straw {
                    r = m - 1;
                } else if glyph > straw {
                    l = m + 1;
                } else {
                    return m;
                }
            }
            -1
        }
        2 => {
            let count = i32::from(ushort(d, table + 2));
            let (mut l, mut r) = (0i32, count - 1);
            while l <= r {
                let m = (l + r) >> 1;
                let rec = table + 4 + 6 * m as usize;
                let (start, end) = (i32::from(ushort(d, rec)), i32::from(ushort(d, rec + 2)));
                if glyph < start {
                    r = m - 1;
                } else if glyph > end {
                    l = m + 1;
                } else {
                    return i32::from(ushort(d, rec + 4)) + glyph - start;
                }
            }
            -1
        }
        _ => -1,
    }
}

fn glyph_class(d: &[u8], table: usize, glyph: i32) -> i32 {
    match ushort(d, table) {
        1 => {
            let start = i32::from(ushort(d, table + 2));
            let count = i32::from(ushort(d, table + 4));
            if glyph >= start && glyph < start + count {
                return i32::from(ushort(d, table + 6 + 2 * (glyph - start) as usize));
            }
            0
        }
        2 => {
            let count = i32::from(ushort(d, table + 2));
            let (mut l, mut r) = (0i32, count - 1);
            while l <= r {
                let m = (l + r) >> 1;
                let rec = table + 4 + 6 * m as usize;
                let (start, end) = (i32::from(ushort(d, rec)), i32::from(ushort(d, rec + 2)));
                if glyph < start {
                    r = m - 1;
                } else if glyph > end {
                    l = m + 1;
                } else {
                    return i32::from(ushort(d, rec + 4));
                }
            }
            0
        }
        _ => -1,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn junk_is_not_a_font() {
        assert!(Font::new(b"not a font at all".to_vec()).is_none());
        assert!(Font::new(Vec::new()).is_none());
    }

    #[test]
    fn a_system_font_gives_outlines_when_there_is_one() {
        let Some(path) = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans.ttf"]
            .into_iter()
            .find(|p| std::path::Path::new(p).is_file())
        else {
            return;
        };
        let font = Font::new(std::fs::read(path).unwrap()).unwrap();
        let a = font.glyph('A' as i32);
        assert!(a > 0);
        assert!(font.advance(a) > 0);
        let shape = font.shape(a);
        assert_eq!(shape[0].kind, VType::Move);
        assert!(shape.len() > 4);
    }
}
