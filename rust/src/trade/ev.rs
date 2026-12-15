//! Multi-output gradient-boosted regression trees on binned features: one structure, one value per plan in every leaf.
//!
//! The 24 plans of a bar (buy or sell, three stops, four targets) share their splits, so a split has to help the plans
//! together. That keeps the trees small, keeps the plans consistent with each other, and costs one pass over the rows
//! instead of 24. Every round fits a tree to the weighted residuals of a row sample (squared error), sets each leaf to
//! the regularised mean residual (`rate * G / (H + lambda)`), and stops when the held-out rows have not improved for
//! `patience` rounds; the trees after the best round are dropped.
//!
//! How it stays fast. A row's gradients travel with its weight and a 1 (its count) as one block of f32 lanes, so adding
//! a row to a histogram bin is a few vector adds (AVX2 where the processor has it, rust/src/simd.rs; the same sums in the
//! same order otherwise). Columns go four at a time, so their histograms stay in the first-level cache while the rows
//! stream past. Only the smaller child of a split has its histogram counted: the larger one is its parent's less that
//! one. The caller bins the columns once per fold and every setting shares the bins; a setting's own columns are a mask
//! (`Task::allowed`). The leaf values are still summed in f64 from the rows themselves.

use rayon::prelude::*;
use serde::{Deserialize, Serialize};

use crate::simd;

pub const MAX_BINS: usize = 64;
/// The most plans a fit takes: a row's lanes hold its gradients, its weight and its count, 64 at most.
pub const MAX_PLANS: usize = 62;

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct Params {
    pub rounds: usize,
    pub rate: f64,
    pub depth: usize,
    pub min_leaf: usize,
    pub subsample: f64,
    pub colsample: f64,
    pub patience: usize,
    pub lambda: f64,
}

impl Default for Params {
    fn default() -> Params {
        Params {
            rounds: 160,
            rate: 0.05,
            depth: 3,
            min_leaf: 250,
            subsample: 0.6,
            colsample: 0.6,
            patience: 14,
            lambda: 50.0,
        }
    }
}

/// splitmix64: a small seeded generator, so a run gives the same trees every time.
pub struct Rng(u64);

impl Rng {
    pub fn new(seed: u64) -> Rng {
        Rng(seed ^ 0x9E37_79B9_7F4A_7C15)
    }

    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    pub fn unit(&mut self) -> f64 {
        (self.next() >> 11) as f64 / (1u64 << 53) as f64
    }
}

/// Every row's features as bin numbers (feature-major) and the cut points that made them.
pub struct Binned {
    pub n: usize,
    pub f: usize,
    bins: Vec<u8>,
    pub cuts: Vec<Vec<f32>>,
}

impl Binned {
    /// `x` is `n` rows of `f` features. Cut points come from the quantiles of `rows` (the fitting rows only); a column
    /// that is not `allowed` gets none, so no tree can split on it.
    pub fn new(x: &[f32], n: usize, f: usize, rows: &[usize], allowed: &[bool]) -> Binned {
        assert!(n > 0 && x.len() >= n * f && allowed.len() == f, "binned: shape");
        let mut bins = vec![0u8; n * f];
        let cuts: Vec<Vec<f32>> = bins
            .par_chunks_mut(n)
            .enumerate()
            .map(|(j, column)| {
                if !allowed[j] {
                    return Vec::new();
                }
                let mut values: Vec<f32> = rows.iter().map(|&r| x[r * f + j]).collect();
                values.sort_by(f32::total_cmp);
                let mut found: Vec<f32> = Vec::with_capacity(MAX_BINS);
                if !values.is_empty() {
                    for k in 1..MAX_BINS {
                        let cut = values[(values.len() - 1) * k / MAX_BINS];
                        if found.last().is_none_or(|&last| cut > last) {
                            found.push(cut);
                        }
                    }
                }
                for (r, slot) in column.iter_mut().enumerate() {
                    *slot = found.partition_point(|&cut| cut < x[r * f + j]) as u8;
                }
                found
            })
            .collect();
        Binned { n, f, bins, cuts }
    }

    fn column(&self, feature: usize) -> &[u8] {
        &self.bins[feature * self.n..(feature + 1) * self.n]
    }

    fn bin(&self, feature: usize, row: usize) -> u8 {
        self.bins[feature * self.n + row]
    }
}

/// One node: `[feature, threshold, left, right, leaf]`; a leaf has feature -1. `x[feature] <= threshold` goes left.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct Node(pub i32, pub f32, pub u32, pub u32, pub u32);

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Tree {
    pub nodes: Vec<Node>,
    pub leaves: Vec<Vec<f32>>,
}

impl Tree {
    pub fn leaf(&self, x: &[f32]) -> &[f32] {
        let mut at = 0usize;
        loop {
            let Node(feature, threshold, left, right, leaf) = self.nodes[at];
            if feature < 0 {
                return &self.leaves[leaf as usize];
            }
            at = if x[feature as usize] <= threshold { left as usize } else { right as usize };
        }
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Booster {
    pub init: Vec<f32>,
    pub trees: Vec<Tree>,
}

impl Booster {
    /// The value of every plan for one row of features.
    pub fn predict(&self, x: &[f32], out: &mut [f32]) {
        out.copy_from_slice(&self.init);
        for tree in &self.trees {
            for (o, v) in out.iter_mut().zip(tree.leaf(x)) {
                *o += *v;
            }
        }
    }
}

/// What a fit reads: the binned rows, the targets (`n` rows of `p` values), a weight for every row, and the columns it
/// may split on (`allowed`, one per feature; the bins may hold more columns than one setting reads).
pub struct Task<'a> {
    pub binned: &'a Binned,
    pub y: &'a [f32],
    pub p: usize,
    pub weight: &'a [f32],
    pub allowed: &'a [bool],
}

pub struct Grown {
    pub booster: Booster,
    pub rounds: usize,
    pub held_mse: f64,
    /// The total split gain of every feature (what the trees leaned on).
    pub gain: Vec<f64>,
}

// ── the hot loops ────────────────────────────────────────────────────────────
/// One column's histogram: per bin, the summed lanes of the rows that fell in it. A row's lanes are its `p` gradients,
/// zeros, then its weight (lane `L - 2`) and a 1 (lane `L - 1`).
type Hist<const L: usize> = [[f32; L]; MAX_BINS];

#[inline(always)]
fn add_into<const L: usize>(bin: &mut [f32; L], lanes: &[f32; L]) {
    for (a, b) in bin.iter_mut().zip(lanes) {
        *a += *b;
    }
}

/// Adds every row (`rows[i]`, whose lanes are `lanes[i]`) to the histograms of `columns`, four columns at a time.
#[inline(always)]
fn count<const L: usize>(columns: &[&[u8]], rows: &[u32], lanes: &[[f32; L]], out: &mut [Hist<L>]) {
    let mut cols = columns.chunks_exact(4);
    let mut hists = out.chunks_exact_mut(4);
    for (c, h) in (&mut cols).zip(&mut hists) {
        let ([c0, c1, c2, c3], [h0, h1, h2, h3]) = (c, h) else { continue };
        for (&r, v) in rows.iter().zip(lanes) {
            let r = r as usize;
            add_into(&mut h0[usize::from(c0[r]) & (MAX_BINS - 1)], v);
            add_into(&mut h1[usize::from(c1[r]) & (MAX_BINS - 1)], v);
            add_into(&mut h2[usize::from(c2[r]) & (MAX_BINS - 1)], v);
            add_into(&mut h3[usize::from(c3[r]) & (MAX_BINS - 1)], v);
        }
    }
    for (c, h) in cols.remainder().iter().zip(hists.into_remainder()) {
        for (&r, v) in rows.iter().zip(lanes) {
            add_into(&mut h[usize::from(c[r as usize]) & (MAX_BINS - 1)], v);
        }
    }
}

/// `from` less `part`, bin by bin: a parent's histograms become its larger child's.
#[inline(always)]
fn take_away<const L: usize>(from: &mut [Hist<L>], part: &[Hist<L>]) {
    for (a, b) in from.iter_mut().zip(part) {
        for (x, y) in a.iter_mut().zip(b) {
            for (u, v) in x.iter_mut().zip(y) {
                *u -= *v;
            }
        }
    }
}

/// What every cut of a node is measured against: the node's summed lanes and its own score.
struct Parent<const L: usize> {
    total: [f64; L],
    score: f64,
    lambda: f64,
    min_leaf: f64,
}

/// The sum of squares of the gradient lanes (not the weight and the count), in four running sums so both copies of
/// the loop add in the same order.
#[inline(always)]
fn squares<const L: usize>(g: &[f64; L], minus: Option<&[f64; L]>) -> f64 {
    let mut acc = [0f64; 4];
    for (k, &v) in g.iter().enumerate().take(L - 2) {
        let d = minus.map_or(v, |m| m[k] - v);
        acc[k % 4] += d * d;
    }
    (acc[0] + acc[1]) + (acc[2] + acc[3])
}

/// The best cut of every column, as (position in `hists`, bin, gain); None when no cut leaves `min_leaf` rows on both
/// sides and gains. Ties go to the earlier column, then the lower bin.
#[inline(always)]
fn scan<const L: usize>(hists: &[Hist<L>], cuts: &[usize], parent: &Parent<L>) -> Option<(usize, u8, f64)> {
    let (w_lane, n_lane) = (L - 2, L - 1);
    let mut best: Option<(usize, u8, f64)> = None;
    for (at, (hist, &cut_count)) in hists.iter().zip(cuts).enumerate() {
        let mut left = [0f64; L];
        for (b, bin) in hist.iter().enumerate().take(cut_count) {
            if bin[n_lane] == 0.0 {
                continue; // an empty bin moves no row: the same cut as the one before it (counts are exact in f32)
            }
            for (l, v) in left.iter_mut().zip(bin) {
                *l += f64::from(*v);
            }
            let (nl, nr) = (left[n_lane], parent.total[n_lane] - left[n_lane]);
            if nl < parent.min_leaf || nr < parent.min_leaf {
                continue;
            }
            let (wl, wr) = (left[w_lane], parent.total[w_lane] - left[w_lane]);
            let gain = squares(&left, None) / (wl + parent.lambda)
                + squares(&left, Some(&parent.total)) / (wr + parent.lambda)
                - parent.score;
            if gain > 1e-9 && best.is_none_or(|(_, _, g)| gain > g) {
                best = Some((at, b as u8, gain));
            }
        }
    }
    best
}

// Each hot loop twice: the AVX2 copy when the processor has it (simd::avx2), the plain copy otherwise.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
fn count_avx2<const L: usize>(columns: &[&[u8]], rows: &[u32], lanes: &[[f32; L]], out: &mut [Hist<L>]) {
    count(columns, rows, lanes, out);
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
fn take_away_avx2<const L: usize>(from: &mut [Hist<L>], part: &[Hist<L>]) {
    take_away(from, part);
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
fn scan_avx2<const L: usize>(hists: &[Hist<L>], cuts: &[usize], parent: &Parent<L>) -> Option<(usize, u8, f64)> {
    scan(hists, cuts, parent)
}

fn count_fast<const L: usize>(columns: &[&[u8]], rows: &[u32], lanes: &[[f32; L]], out: &mut [Hist<L>]) {
    #[cfg(target_arch = "x86_64")]
    if simd::avx2() {
        // SAFETY: simd::avx2 checked that this processor runs AVX2, the only thing count_avx2 needs.
        unsafe { count_avx2(columns, rows, lanes, out) };
        return;
    }
    count(columns, rows, lanes, out);
}

fn take_away_fast<const L: usize>(from: &mut [Hist<L>], part: &[Hist<L>]) {
    #[cfg(target_arch = "x86_64")]
    if simd::avx2() {
        // SAFETY: as in count_fast.
        unsafe { take_away_avx2(from, part) };
        return;
    }
    take_away(from, part);
}

fn scan_fast<const L: usize>(hists: &[Hist<L>], cuts: &[usize], parent: &Parent<L>) -> Option<(usize, u8, f64)> {
    #[cfg(target_arch = "x86_64")]
    if simd::avx2() {
        // SAFETY: as in count_fast.
        return unsafe { scan_avx2(hists, cuts, parent) };
    }
    scan(hists, cuts, parent)
}

/// The lanes of `lanes` summed in f64, row after row.
fn sums<const L: usize>(lanes: &[[f32; L]]) -> [f64; L] {
    let mut total = [0f64; L];
    for v in lanes {
        for (t, x) in total.iter_mut().zip(v) {
            *t += f64::from(*x);
        }
    }
    total
}

// ── one tree ─────────────────────────────────────────────────────────────────
struct Builder<'a, const L: usize> {
    task: &'a Task<'a>,
    params: &'a Params,
    /// The columns this tree may split on, with their bins and how many cuts each has.
    features: Vec<usize>,
    columns: Vec<&'a [u8]>,
    cuts: Vec<usize>,
    nodes: Vec<(i32, u8, u32, u32)>,
    leaves: Vec<(usize, Vec<f32>)>,
    gain: Vec<f64>,
    /// Histogram buffers kept between nodes and trees, so they are allocated once per fit.
    pool: &'a mut Vec<Vec<Hist<L>>>,
}

impl<'a, const L: usize> Builder<'a, L> {
    fn new(task: &'a Task<'a>, params: &'a Params, features: Vec<usize>, pool: &'a mut Vec<Vec<Hist<L>>>) -> Self {
        let columns = features.iter().map(|&j| task.binned.column(j)).collect();
        let cuts = features.iter().map(|&j| task.binned.cuts[j].len()).collect();
        Builder {
            task,
            params,
            features,
            columns,
            cuts,
            nodes: Vec::new(),
            leaves: Vec::new(),
            gain: vec![0f64; task.binned.f],
            pool,
        }
    }

    fn may_split(&self, rows: usize, depth: usize) -> bool {
        depth < self.params.depth && rows >= 2 * self.params.min_leaf
    }

    fn histogram(&mut self, rows: &[u32], lanes: &[[f32; L]]) -> Vec<Hist<L>> {
        let mut out = self.pool.pop().unwrap_or_default();
        out.clear();
        out.resize(self.columns.len(), [[0f32; L]; MAX_BINS]);
        count_fast(&self.columns, rows, lanes, &mut out);
        out
    }

    fn give_back(&mut self, hist: Vec<Hist<L>>) {
        self.pool.push(hist);
    }

    fn build(&mut self, rows: Vec<u32>, lanes: Vec<[f32; L]>, hist: Option<Vec<Hist<L>>>, depth: usize) -> u32 {
        let id = self.nodes.len();
        self.nodes.push((-1, 0, 0, 0));
        let split = match &hist {
            Some(h) if self.may_split(rows.len(), depth) => self.best_split(h, &lanes),
            _ => None,
        };
        let Some((feature, bin, gain)) = split else {
            if let Some(h) = hist {
                self.give_back(h);
            }
            let values = self.leaf_values(&lanes);
            self.leaves.push((id, values));
            return id as u32;
        };
        self.gain[feature] += gain;
        let column = self.task.binned.column(feature);
        let (mut left_rows, mut left_lanes) = (Vec::with_capacity(rows.len()), Vec::with_capacity(rows.len()));
        let (mut right_rows, mut right_lanes) = (Vec::with_capacity(rows.len()), Vec::with_capacity(rows.len()));
        for (&r, v) in rows.iter().zip(&lanes) {
            if column[r as usize] <= bin {
                left_rows.push(r);
                left_lanes.push(*v);
            } else {
                right_rows.push(r);
                right_lanes.push(*v);
            }
        }
        drop((rows, lanes));
        let need = (self.may_split(left_rows.len(), depth + 1), self.may_split(right_rows.len(), depth + 1));
        let (hist_left, hist_right) = match hist {
            Some(mut parent) if need.0 || need.1 => {
                // count the smaller child; the larger is the parent less it
                let left_small = left_rows.len() <= right_rows.len();
                let small = if left_small {
                    self.histogram(&left_rows, &left_lanes)
                } else {
                    self.histogram(&right_rows, &right_lanes)
                };
                let (small_needed, large_needed) = if left_small { need } else { (need.1, need.0) };
                let large = if large_needed {
                    take_away_fast(&mut parent, &small);
                    Some(parent)
                } else {
                    self.give_back(parent);
                    None
                };
                let small = if small_needed {
                    Some(small)
                } else {
                    self.give_back(small);
                    None
                };
                if left_small { (small, large) } else { (large, small) }
            }
            Some(parent) => {
                self.give_back(parent);
                (None, None)
            }
            None => (None, None),
        };
        let l = self.build(left_rows, left_lanes, hist_left, depth + 1);
        let r = self.build(right_rows, right_lanes, hist_right, depth + 1);
        self.nodes[id] = (feature as i32, bin, l, r);
        id as u32
    }

    fn leaf_values(&self, lanes: &[[f32; L]]) -> Vec<f32> {
        let total = sums(lanes);
        let weight = total[L - 2];
        total[..self.task.p].iter().map(|g| (self.params.rate * g / (weight + self.params.lambda)) as f32).collect()
    }

    /// The (feature, bin, gain) that helps the plans together the most, or None when no split pays.
    fn best_split(&self, hists: &[Hist<L>], lanes: &[[f32; L]]) -> Option<(usize, u8, f64)> {
        let total = sums(lanes);
        let lambda = self.params.lambda;
        let parent = Parent {
            total,
            score: squares(&total, None) / (total[L - 2] + lambda),
            lambda,
            min_leaf: self.params.min_leaf as f64,
        };
        scan_fast(hists, &self.cuts, &parent).map(|(at, bin, gain)| (self.features[at], bin, gain))
    }
}

/// The leaf a row falls in, routed by its bins (the path its raw values take).
fn walk(nodes: &[(i32, u8, u32, u32)], binned: &Binned, row: usize) -> usize {
    let mut at = 0usize;
    loop {
        let (feature, bin, l, r) = nodes[at];
        if feature < 0 {
            return at;
        }
        at = if binned.bin(feature as usize, row) <= bin { l as usize } else { r as usize };
    }
}

fn held_mse(task: &Task, pred: &[f32], held: &[usize]) -> f64 {
    let p = task.p;
    let mut sum = 0f64;
    for &r in held {
        for (y, q) in task.y[r * p..(r + 1) * p].iter().zip(&pred[r * p..(r + 1) * p]) {
            sum += ((y - q) as f64).powi(2);
        }
    }
    sum / (held.len().max(1) * p) as f64
}

/// Fits on `fit_rows`; with `held` rows it stops early and keeps the best round, else runs `params.rounds`.
pub fn fit(task: &Task, fit_rows: &[usize], held: &[usize], params: &Params, seed: u64) -> Grown {
    assert!(
        task.p <= MAX_PLANS && task.allowed.len() == task.binned.f,
        "fit: {} plans, {} columns",
        task.p,
        task.allowed.len()
    );
    match task.p + 2 {
        0..=8 => fit_with::<8>(task, fit_rows, held, params, seed),
        9..=16 => fit_with::<16>(task, fit_rows, held, params, seed),
        17..=32 => fit_with::<32>(task, fit_rows, held, params, seed),
        _ => fit_with::<64>(task, fit_rows, held, params, seed),
    }
}

fn fit_with<const L: usize>(task: &Task, fit_rows: &[usize], held: &[usize], params: &Params, seed: u64) -> Grown {
    let (n, p, f) = (task.binned.n, task.p, task.binned.f);
    let mut init = vec![0f64; p];
    let mut weight_sum = 0f64;
    for &r in fit_rows {
        let w = task.weight[r] as f64;
        weight_sum += w;
        for (i, y) in init.iter_mut().zip(&task.y[r * p..(r + 1) * p]) {
            *i += w * *y as f64;
        }
    }
    let init: Vec<f32> = init.iter().map(|v| (v / weight_sum.max(1e-12)) as f32).collect();
    let mut pred = vec![0f32; n * p];
    for &r in fit_rows.iter().chain(held) {
        pred[r * p..(r + 1) * p].copy_from_slice(&init);
    }
    let (mut best_loss, mut best_rounds) = (held_mse(task, &pred, held), 0usize);
    let mut rng = Rng::new(seed);
    let mut trees: Vec<Tree> = Vec::new();
    let mut gain = vec![0f64; f];
    let mut pool: Vec<Vec<Hist<L>>> = Vec::new();
    for round in 0..params.rounds {
        let sample: Vec<u32> = fit_rows.iter().filter(|_| rng.unit() < params.subsample).map(|&r| r as u32).collect();
        if sample.len() < 2 * params.min_leaf {
            break;
        }
        let lanes: Vec<[f32; L]> = sample
            .iter()
            .map(|&r| {
                let r = r as usize;
                let w = task.weight[r];
                let mut v = [0f32; L];
                for (slot, (y, q)) in v.iter_mut().zip(task.y[r * p..(r + 1) * p].iter().zip(&pred[r * p..(r + 1) * p]))
                {
                    *slot = w * (y - q);
                }
                v[L - 2] = w;
                v[L - 1] = 1.0;
                v
            })
            .collect();
        let features: Vec<usize> = (0..f)
            .filter(|&j| task.allowed[j] && !task.binned.cuts[j].is_empty() && rng.unit() < params.colsample)
            .collect();
        let mut builder = Builder::new(task, params, features, &mut pool);
        let root = builder.may_split(sample.len(), 0).then(|| builder.histogram(&sample, &lanes));
        builder.build(sample, lanes, root, 0);
        if builder.nodes.len() == 1 {
            break; // no split helps any more
        }
        let mut leaf_of = vec![0u32; builder.nodes.len()];
        for (i, (id, _)) in builder.leaves.iter().enumerate() {
            leaf_of[*id] = i as u32;
        }
        let nodes: Vec<Node> = builder
            .nodes
            .iter()
            .enumerate()
            .map(|(id, &(feature, bin, l, r))| {
                if feature < 0 {
                    Node(-1, 0.0, 0, 0, leaf_of[id])
                } else {
                    Node(feature, task.binned.cuts[feature as usize][bin as usize], l, r, 0)
                }
            })
            .collect();
        let tree = Tree { nodes, leaves: builder.leaves.iter().map(|(_, values)| values.clone()).collect() };
        for &r in fit_rows.iter().chain(held) {
            let leaf = &tree.leaves[leaf_of[walk(&builder.nodes, task.binned, r)] as usize];
            for (q, v) in pred[r * p..(r + 1) * p].iter_mut().zip(leaf) {
                *q += *v;
            }
        }
        for (g, add) in gain.iter_mut().zip(&builder.gain) {
            *g += *add;
        }
        trees.push(tree);
        if held.is_empty() {
            best_rounds = trees.len();
            continue;
        }
        let loss = held_mse(task, &pred, held);
        if loss < best_loss - 1e-9 {
            (best_loss, best_rounds) = (loss, round + 1);
        } else if round + 1 - best_rounds >= params.patience {
            break;
        }
    }
    trees.truncate(best_rounds);
    Grown { booster: Booster { init, trees }, rounds: best_rounds, held_mse: best_loss, gain }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Two plans: the first pays when feature 0 is above 0, the second when it is below; noise on top.
    fn planted(n: usize, f: usize, seed: u64) -> (Vec<f32>, Vec<f32>) {
        let mut rng = Rng::new(seed);
        let mut x = vec![0f32; n * f];
        let mut y = vec![0f32; n * 2];
        for r in 0..n {
            for j in 0..f {
                x[r * f + j] = (rng.unit() * 2.0 - 1.0) as f32;
            }
            let side = if x[r * f] > 0.0 { 1.0 } else { -1.0 };
            let noise = |rng: &mut Rng| ((rng.unit() * 2.0 - 1.0) * 1.5) as f32;
            y[r * 2] = 0.4 * side + noise(&mut rng);
            y[r * 2 + 1] = -0.4 * side + noise(&mut rng);
        }
        (x, y)
    }

    #[test]
    fn a_planted_plan_value_is_learnt_by_the_plans_together() {
        let (n, f) = (6000, 8);
        let (x, y) = planted(n, f, 5);
        let rows: Vec<usize> = (0..4500).collect();
        let held: Vec<usize> = (4500..5200).collect();
        let binned = Binned::new(&x, n, f, &rows, &[true; 8]);
        let weight = vec![1f32; n];
        let task = Task { binned: &binned, y: &y, p: 2, weight: &weight, allowed: &[true; 8] };
        let grown = fit(&task, &rows, &held, &Params { min_leaf: 100, ..Params::default() }, 3);
        assert!(grown.rounds > 5, "rounds {}", grown.rounds);
        let mut out = [0f32; 2];
        let mut above = [0f32; 8];
        above[0] = 0.6;
        grown.booster.predict(&above, &mut out);
        assert!(out[0] > 0.2 && out[1] < -0.2, "feature above 0: {out:?}");
        let mut below = [0f32; 8];
        below[0] = -0.6;
        grown.booster.predict(&below, &mut out);
        assert!(out[0] < -0.2 && out[1] > 0.2, "feature below 0: {out:?}");
        assert!(
            grown.gain[0] > 10.0 * grown.gain[1..].iter().cloned().fold(0.0, f64::max),
            "the trees lean on feature 0"
        );
        // a row routed by its bins and a raw row take the same path
        let tree = &grown.booster.trees[0];
        for r in (0..n).step_by(37) {
            let raw = tree.leaf(&x[r * f..(r + 1) * f]).to_vec();
            let mut at = 0usize;
            let routed = loop {
                let Node(feature, _, l, rt, leaf) = tree.nodes[at];
                if feature < 0 {
                    break tree.leaves[leaf as usize].clone();
                }
                let cut = tree.nodes[at].1;
                let left = binned.bin(feature as usize, r) as usize
                    <= binned.cuts[feature as usize].partition_point(|&c| c < cut);
                at = if left { l as usize } else { rt as usize };
            };
            assert_eq!(raw, routed);
        }
    }

    #[test]
    fn pure_noise_keeps_the_constant() {
        let (n, f) = (5000, 6);
        let mut rng = Rng::new(9);
        let x: Vec<f32> = (0..n * f).map(|_| (rng.unit() * 2.0 - 1.0) as f32).collect();
        let y: Vec<f32> = (0..n * 3).map(|_| (rng.unit() - 0.5) as f32).collect();
        let rows: Vec<usize> = (0..3500).collect();
        let held: Vec<usize> = (3500..n).collect();
        let binned = Binned::new(&x, n, f, &rows, &[true; 6]);
        let weight = vec![1f32; n];
        let task = Task { binned: &binned, y: &y, p: 3, weight: &weight, allowed: &[true; 6] };
        let grown = fit(&task, &rows, &held, &Params::default(), 4);
        assert!(grown.rounds <= 3, "noise must not look learnable: {} rounds", grown.rounds);
    }

    #[test]
    fn a_masked_column_is_never_split_on() {
        let (n, f) = (4000, 4);
        let (x, y) = planted(n, f, 11);
        let rows: Vec<usize> = (0..3000).collect();
        let held: Vec<usize> = (3000..3600).collect();
        let weight = vec![1f32; n];
        let params = Params { min_leaf: 100, ..Params::default() };
        // masked when binned, and masked by the setting while the bins hold the column (a fold's shared bins)
        let unbinned = Binned::new(&x, n, f, &rows, &[false, true, true, true]);
        let shared = Binned::new(&x, n, f, &rows, &[true; 4]);
        for binned in [&unbinned, &shared] {
            let task = Task { binned, y: &y, p: 2, weight: &weight, allowed: &[false, true, true, true] };
            let grown = fit(&task, &rows, &held, &params, 2);
            assert_eq!(grown.gain[0], 0.0);
            assert!(grown.booster.trees.iter().all(|t| t.nodes.iter().all(|node| node.0 != 0)));
        }
    }

    #[test]
    fn the_same_seed_gives_the_same_trees() {
        let (n, f) = (3000, 5);
        let (x, y) = planted(n, f, 21);
        let rows: Vec<usize> = (0..2200).collect();
        let held: Vec<usize> = (2200..2700).collect();
        let binned = Binned::new(&x, n, f, &rows, &[true; 5]);
        let weight = vec![1f32; n];
        let task = Task { binned: &binned, y: &y, p: 2, weight: &weight, allowed: &[true; 5] };
        let params = Params { min_leaf: 80, ..Params::default() };
        let a = fit(&task, &rows, &held, &params, 8);
        let b = fit(&task, &rows, &held, &params, 8);
        assert_eq!(serde_json::to_string(&a.booster).ok(), serde_json::to_string(&b.booster).ok());
    }

    /// Random bins and lanes for the kernels: `rows` rows of 7 columns (one block of four and three left over).
    fn random_input(rows: usize, seed: u64) -> (Vec<Vec<u8>>, Vec<u32>, Vec<[f32; 32]>) {
        let mut rng = Rng::new(seed);
        let columns: Vec<Vec<u8>> =
            (0..7).map(|_| (0..rows).map(|_| (rng.unit() * MAX_BINS as f64) as u8).collect()).collect();
        let order: Vec<u32> = (0..rows as u32).filter(|_| rng.unit() < 0.7).collect();
        let lanes: Vec<[f32; 32]> = order
            .iter()
            .map(|_| {
                let mut v = [0f32; 32];
                for slot in v.iter_mut().take(24) {
                    *slot = (rng.unit() * 4.0 - 2.0) as f32;
                }
                v[30] = (0.5 + rng.unit()) as f32;
                v[31] = 1.0;
                v
            })
            .collect();
        (columns, order, lanes)
    }

    #[test]
    fn a_larger_child_is_its_parent_less_the_smaller_one() {
        let (columns, rows, lanes) = random_input(3000, 3);
        let refs: Vec<&[u8]> = columns.iter().map(Vec::as_slice).collect();
        let histogram = |rows: &[u32], lanes: &[[f32; 32]]| {
            let mut out = vec![[[0f32; 32]; MAX_BINS]; refs.len()];
            count(&refs, rows, lanes, &mut out);
            out
        };
        let mut parent = histogram(&rows, &lanes);
        let split = |r: &u32| columns[2][*r as usize] < 20;
        let (small_rows, small_lanes): (Vec<u32>, Vec<[f32; 32]>) =
            rows.iter().zip(&lanes).filter(|(r, _)| split(r)).map(|(r, v)| (*r, *v)).unzip();
        let (large_rows, large_lanes): (Vec<u32>, Vec<[f32; 32]>) =
            rows.iter().zip(&lanes).filter(|(r, _)| !split(r)).map(|(r, v)| (*r, *v)).unzip();
        take_away(&mut parent, &histogram(&small_rows, &small_lanes));
        let direct = histogram(&large_rows, &large_lanes);
        for (a, b) in parent.iter().zip(&direct) {
            for (x, y) in a.iter().zip(b) {
                assert_eq!(x[31], y[31], "row counts are exact");
                for (u, v) in x.iter().zip(y) {
                    assert!((u - v).abs() < 1e-3, "{u} against {v}");
                }
            }
        }
    }

    #[cfg(target_arch = "x86_64")]
    #[test]
    fn the_avx2_loops_give_the_plain_loops_numbers_to_the_bit() {
        if !std::arch::is_x86_feature_detected!("avx2") {
            return;
        }
        let (columns, rows, lanes) = random_input(5000, 7);
        let refs: Vec<&[u8]> = columns.iter().map(Vec::as_slice).collect();
        let mut plain = vec![[[0f32; 32]; MAX_BINS]; refs.len()];
        let mut fast = plain.clone();
        count(&refs, &rows, &lanes, &mut plain);
        // SAFETY: AVX2 was detected above.
        unsafe { count_avx2(&refs, &rows, &lanes, &mut fast) };
        assert!(
            plain
                .iter()
                .flatten()
                .flatten()
                .zip(fast.iter().flatten().flatten())
                .all(|(a, b)| a.to_bits() == b.to_bits())
        );
        let part = {
            let mut out = vec![[[0f32; 32]; MAX_BINS]; refs.len()];
            count(&refs, &rows[..1000], &lanes[..1000], &mut out);
            out
        };
        take_away(&mut plain, &part);
        // SAFETY: AVX2 was detected above.
        unsafe { take_away_avx2(&mut fast, &part) };
        assert!(
            plain
                .iter()
                .flatten()
                .flatten()
                .zip(fast.iter().flatten().flatten())
                .all(|(a, b)| a.to_bits() == b.to_bits())
        );
        let total = sums(&lanes[1000..]);
        let parent = Parent { score: squares(&total, None) / (total[30] + 50.0), total, lambda: 50.0, min_leaf: 100.0 };
        let cuts = vec![MAX_BINS - 1; refs.len()];
        // SAFETY: AVX2 was detected above.
        let fast_cut = unsafe { scan_avx2(&fast, &cuts, &parent) };
        let plain_cut = scan(&plain, &cuts, &parent);
        assert!(plain_cut.is_some());
        assert_eq!(plain_cut.map(|(a, b, g)| (a, b, g.to_bits())), fast_cut.map(|(a, b, g)| (a, b, g.to_bits())));
    }
}
