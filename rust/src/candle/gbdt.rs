//! Gradient-boosted regression trees for one quantile (pinball loss), on binned features.
//!
//! Each round fits a small tree to the sign of the residual (tau above the guess, tau - 1 below), then sets
//! every leaf to the tau-quantile of the residuals that landed in it, shrunk by the learning rate (the
//! LightGBM recipe for quantile loss). Rows and features are subsampled per tree. Rounds stop when the
//! held-out rows have not improved for `patience` rounds, and the trees after the best round are dropped.
//!
//! The gradient is only ever tau or tau - 1, so a histogram bin needs two counts: its rows, and how many of them lie
//! above the guess. Both travel packed in one u64 (rows in the low half, rows above in the high half), so counting a
//! row is one integer add, four columns at a time, and the sums are exact. Only the smaller child of a split is
//! counted: the larger is its parent less that one, which integers give exactly.

use serde::{Deserialize, Serialize};

use super::features::{N_BASE, N_FEATURES};

pub const MAX_BINS: usize = 64;

#[derive(Clone, Copy, Debug)]
pub struct Params {
    pub rounds: usize,
    pub rate: f64,
    pub depth: usize,
    pub min_leaf: usize,
    pub subsample: f64,
    pub colsample: f64,
    pub patience: usize,
    pub lambda: f64,
    /// The trees may use the first `features` columns (the fast model: `N_BASE`).
    pub features: usize,
}

impl Default for Params {
    fn default() -> Params {
        Params {
            rounds: 400,
            rate: 0.08,
            depth: 3,
            min_leaf: 400,
            subsample: 0.7,
            colsample: 0.8,
            patience: 30,
            lambda: 50.0,
            features: N_BASE,
        }
    }
}

/// Every row's features as bin numbers, feature-major, and the cut points that made them.
pub struct Binned {
    n: usize,
    bins: Vec<u8>,
    cuts: Vec<Vec<f32>>,
}

impl Binned {
    /// Cut points from the quantiles of `rows` (the training rows only), then every row binned.
    pub fn new(x: &[[f32; N_FEATURES]], rows: &[usize]) -> Binned {
        let n = x.len();
        let mut cuts = Vec::with_capacity(N_FEATURES);
        let mut bins = vec![0u8; N_FEATURES * n];
        for f in 0..N_FEATURES {
            let mut values: Vec<f32> = rows.iter().map(|&r| x[r][f]).collect();
            values.sort_by(f32::total_cmp);
            let mut found: Vec<f32> = Vec::with_capacity(MAX_BINS);
            if !values.is_empty() {
                for j in 1..MAX_BINS {
                    let cut = values[(values.len() - 1) * j / MAX_BINS];
                    if found.last().is_none_or(|&last| cut > last) {
                        found.push(cut);
                    }
                }
            }
            for (i, row) in x.iter().enumerate() {
                bins[f * n + i] = found.partition_point(|&cut| cut < row[f]) as u8;
            }
            cuts.push(found);
        }
        Binned { n, bins, cuts }
    }

    fn bin(&self, feature: usize, row: u32) -> u8 {
        self.bins[feature * self.n + row as usize]
    }

    fn column(&self, feature: usize) -> &[u8] {
        &self.bins[feature * self.n..(feature + 1) * self.n]
    }
}

/// One node: `[feature, threshold, left, right, value]`; a leaf has feature -1. `x[feature] <= threshold` goes left.
#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq)]
pub struct Node(pub i32, pub f32, pub u32, pub u32, pub f64);

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
pub struct Booster {
    pub init: f64,
    pub trees: Vec<Vec<Node>>,
}

impl Booster {
    pub fn constant(value: f64) -> Booster {
        Booster { init: value, trees: Vec::new() }
    }

    pub fn predict(&self, x: &[f32]) -> f64 {
        self.init + self.trees.iter().map(|tree| leaf(tree, |f, thr| x[f] <= thr)).sum::<f64>()
    }
}

fn leaf(tree: &[Node], left: impl Fn(usize, f32) -> bool) -> f64 {
    let mut at = 0usize;
    loop {
        let Node(feature, threshold, l, r, value) = tree[at];
        if feature < 0 {
            return value;
        }
        at = if left(feature as usize, threshold) { l as usize } else { r as usize };
    }
}

pub fn pinball(r: f64, tau: f64) -> f64 {
    if r >= 0.0 { tau * r } else { (tau - 1.0) * r }
}

/// The tau-quantile of `values` (reordered in place), by nearest rank.
pub fn quantile(values: &mut [f64], tau: f64) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    let k = (((values.len() - 1) as f64) * tau).round() as usize;
    *values.select_nth_unstable_by(k, f64::total_cmp).1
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

    fn unit(&mut self) -> f64 {
        (self.next() >> 11) as f64 / (1u64 << 53) as f64
    }

    #[cfg(test)]
    pub fn unit_pub(&mut self) -> f64 {
        self.unit()
    }
}

/// One column's histogram: per bin, the rows in it (low 32 bits) and the rows above the guess (high 32 bits).
type Hist = [u64; MAX_BINS];
const ROW: u64 = 1;
const ROW_ABOVE: u64 = 1 | (1 << 32);

/// Adds every row (`rows[i]`, tagged `tags[i]`) to the histograms of `columns`, four columns at a time.
fn count(columns: &[&[u8]], rows: &[u32], tags: &[u64], out: &mut [Hist]) {
    let mut cols = columns.chunks_exact(4);
    let mut hists = out.chunks_exact_mut(4);
    for (c, h) in (&mut cols).zip(&mut hists) {
        let ([c0, c1, c2, c3], [h0, h1, h2, h3]) = (c, h) else { continue };
        for (&r, &t) in rows.iter().zip(tags) {
            let r = r as usize;
            h0[usize::from(c0[r]) & (MAX_BINS - 1)] += t;
            h1[usize::from(c1[r]) & (MAX_BINS - 1)] += t;
            h2[usize::from(c2[r]) & (MAX_BINS - 1)] += t;
            h3[usize::from(c3[r]) & (MAX_BINS - 1)] += t;
        }
    }
    for (c, h) in cols.remainder().iter().zip(hists.into_remainder()) {
        for (&r, &t) in rows.iter().zip(tags) {
            h[usize::from(c[r as usize]) & (MAX_BINS - 1)] += t;
        }
    }
}

struct Builder<'a> {
    binned: &'a Binned,
    params: &'a Params,
    tau: f64,
    /// The columns this tree may split on (those with cut points), and their bins.
    features: Vec<usize>,
    columns: Vec<&'a [u8]>,
    nodes: Vec<(i32, u8, u32, u32)>,
    leaves: Vec<(usize, Vec<u32>)>,
    /// Histogram buffers kept between nodes and trees, so they are allocated once per fit.
    pool: &'a mut Vec<Vec<Hist>>,
}

impl<'a> Builder<'a> {
    fn new(
        binned: &'a Binned,
        params: &'a Params,
        tau: f64,
        features: Vec<usize>,
        pool: &'a mut Vec<Vec<Hist>>,
    ) -> Self {
        let columns = features.iter().map(|&f| binned.column(f)).collect();
        Builder { binned, params, tau, features, columns, nodes: Vec::new(), leaves: Vec::new(), pool }
    }

    fn may_split(&self, rows: usize, depth: usize) -> bool {
        depth < self.params.depth && rows >= 2 * self.params.min_leaf
    }

    fn histogram(&mut self, rows: &[u32], tags: &[u64]) -> Vec<Hist> {
        let mut out = self.pool.pop().unwrap_or_default();
        out.clear();
        out.resize(self.columns.len(), [0u64; MAX_BINS]);
        count(&self.columns, rows, tags, &mut out);
        out
    }

    fn build(&mut self, rows: Vec<u32>, tags: Vec<u64>, hist: Option<Vec<Hist>>, depth: usize) -> u32 {
        let id = self.nodes.len();
        self.nodes.push((-1, 0, 0, 0));
        let split = match &hist {
            Some(h) if self.may_split(rows.len(), depth) => self.best_split(h, tags.iter().sum()),
            _ => None,
        };
        let Some((feature, bin)) = split else {
            if let Some(h) = hist {
                self.pool.push(h);
            }
            self.leaves.push((id, rows));
            return id as u32;
        };
        let column = self.binned.column(feature);
        let (mut left_rows, mut left_tags) = (Vec::with_capacity(rows.len()), Vec::with_capacity(rows.len()));
        let (mut right_rows, mut right_tags) = (Vec::with_capacity(rows.len()), Vec::with_capacity(rows.len()));
        for (&r, &t) in rows.iter().zip(&tags) {
            if column[r as usize] <= bin {
                left_rows.push(r);
                left_tags.push(t);
            } else {
                right_rows.push(r);
                right_tags.push(t);
            }
        }
        drop((rows, tags));
        let need = (self.may_split(left_rows.len(), depth + 1), self.may_split(right_rows.len(), depth + 1));
        let (hist_left, hist_right) = match hist {
            Some(mut parent) if need.0 || need.1 => {
                // count the smaller child; the larger is the parent less it (exact: the counts are integers)
                let left_small = left_rows.len() <= right_rows.len();
                let small = if left_small {
                    self.histogram(&left_rows, &left_tags)
                } else {
                    self.histogram(&right_rows, &right_tags)
                };
                let (small_needed, large_needed) = if left_small { need } else { (need.1, need.0) };
                let large = if large_needed {
                    for (a, b) in parent.iter_mut().zip(&small) {
                        for (x, y) in a.iter_mut().zip(b) {
                            *x -= *y;
                        }
                    }
                    Some(parent)
                } else {
                    self.pool.push(parent);
                    None
                };
                let small = if small_needed {
                    Some(small)
                } else {
                    self.pool.push(small);
                    None
                };
                if left_small { (small, large) } else { (large, small) }
            }
            Some(parent) => {
                self.pool.push(parent);
                (None, None)
            }
            None => (None, None),
        };
        let l = self.build(left_rows, left_tags, hist_left, depth + 1);
        let r = self.build(right_rows, right_tags, hist_right, depth + 1);
        self.nodes[id] = (feature as i32, bin, l, r);
        id as u32
    }

    /// The gradient sum and the row count of packed counts.
    fn sums(&self, packed: u64) -> (f64, f64) {
        let rows = (packed & 0xFFFF_FFFF) as f64;
        let above = (packed >> 32) as f64;
        (self.tau * above + (self.tau - 1.0) * (rows - above), rows)
    }

    /// The (feature, bin) that best separates the rows above the guess from those below, or None when no split pays.
    /// Ties go to the earlier column, then the lower bin.
    fn best_split(&self, hists: &[Hist], total: u64) -> Option<(usize, u8)> {
        let (min_leaf, lambda) = (self.params.min_leaf as f64, self.params.lambda);
        let (total_g, total_n) = self.sums(total);
        let parent = total_g * total_g / (total_n + lambda);
        let mut best: Option<(f64, usize, u8)> = None;
        for (&f, hist) in self.features.iter().zip(hists) {
            let mut left = 0u64;
            for (b, &bin) in hist.iter().enumerate().take(self.binned.cuts[f].len()) {
                if bin == 0 {
                    continue; // an empty bin moves nothing: the same cut as the one before it
                }
                left += bin;
                let ((gl, nl), (gr, nr)) = (self.sums(left), self.sums(total - left));
                if nl < min_leaf || nr < min_leaf {
                    continue;
                }
                let gain = gl * gl / (nl + lambda) + gr * gr / (nr + lambda) - parent;
                if gain > 1e-9 && best.is_none_or(|(g, _, _)| gain > g) {
                    best = Some((gain, f, b as u8));
                }
            }
        }
        best.map(|(_, f, b)| (f, b))
    }
}

/// What one fit gives: the trees and how many rounds were kept.
pub struct Fitted {
    pub booster: Booster,
    pub rounds: usize,
}

/// Fits on `fit` rows; with `held_out` rows, stops early and keeps the best round, else runs `params.rounds`.
pub fn fit(
    binned: &Binned,
    y: &[f64],
    fit: &[usize],
    held_out: &[usize],
    tau: f64,
    params: &Params,
    seed: u64,
) -> Fitted {
    let mut values: Vec<f64> = fit.iter().map(|&r| y[r]).collect();
    let init = quantile(&mut values, tau);
    let mut guess = vec![init; binned.n]; // indexed by row; only fit and held-out rows are read
    let loss_held = |guess: &[f64]| -> f64 {
        held_out.iter().map(|&r| pinball(y[r] - guess[r], tau)).sum::<f64>() / held_out.len().max(1) as f64
    };
    let (mut best_loss, mut best_rounds) = (loss_held(&guess), 0usize);
    let mut rng = Rng::new(seed);
    let mut trees: Vec<Vec<Node>> = Vec::new();
    let mut pool: Vec<Vec<Hist>> = Vec::new();
    for round in 0..params.rounds {
        let mut sample: Vec<u32> = Vec::with_capacity(fit.len());
        let mut tags: Vec<u64> = Vec::with_capacity(fit.len());
        for &r in fit {
            if rng.unit() < params.subsample {
                tags.push(if y[r] - guess[r] > 0.0 { ROW_ABOVE } else { ROW });
                sample.push(r as u32);
            }
        }
        let mut features: Vec<usize> =
            (0..params.features.min(N_FEATURES)).filter(|_| rng.unit() < params.colsample).collect();
        features.retain(|&f| !binned.cuts[f].is_empty()); // a column without cut points has nothing to offer
        let mut builder = Builder::new(binned, params, tau, features, &mut pool);
        let root = builder.may_split(sample.len(), 0).then(|| builder.histogram(&sample, &tags));
        builder.build(sample, tags, root, 0);
        if builder.nodes.len() == 1 {
            break; // no split helps any more
        }
        let mut tree: Vec<Node> = builder
            .nodes
            .iter()
            .map(|&(f, bin, l, r)| Node(f, if f >= 0 { binned.cuts[f as usize][bin as usize] } else { 0.0 }, l, r, 0.0))
            .collect();
        for (id, rows) in &builder.leaves {
            let mut residuals: Vec<f64> = rows.iter().map(|&r| y[r as usize] - guess[r as usize]).collect();
            tree[*id].4 = params.rate * quantile(&mut residuals, tau);
        }
        for &r in fit.iter().chain(held_out) {
            guess[r] += walk(&builder.nodes, &tree, binned, r as u32);
        }
        trees.push(tree);
        if held_out.is_empty() {
            best_rounds = trees.len();
            continue;
        }
        let loss = loss_held(&guess);
        if loss < best_loss - 1e-12 {
            (best_loss, best_rounds) = (loss, round + 1);
        } else if round + 1 - best_rounds >= params.patience {
            break;
        }
    }
    trees.truncate(best_rounds);
    Fitted { booster: Booster { init, trees }, rounds: best_rounds }
}

/// The leaf value of a training row, routed by its bins (the same path its raw values take).
fn walk(nodes: &[(i32, u8, u32, u32)], tree: &[Node], binned: &Binned, row: u32) -> f64 {
    let mut at = 0usize;
    loop {
        let (feature, bin, l, r) = nodes[at];
        if feature < 0 {
            return tree[at].4;
        }
        at = if binned.bin(feature as usize, row) <= bin { l as usize } else { r as usize };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// y depends on feature 0 (its spread doubles above 0), nothing else: the 90% guess must learn that.
    #[test]
    fn a_quantile_that_depends_on_a_feature_is_learnt_and_beats_a_constant() {
        let mut rng = Rng::new(7);
        let n = 6000;
        let mut x = vec![[0f32; N_FEATURES]; n];
        let mut y = vec![0f64; n];
        for (row, target) in x.iter_mut().zip(y.iter_mut()) {
            for value in row.iter_mut() {
                *value = (rng.unit() * 2.0 - 1.0) as f32;
            }
            let noise = rng.unit() * 2.0 - 1.0;
            *target = noise * if row[0] > 0.0 { 2.0 } else { 1.0 };
        }
        let fit_rows: Vec<usize> = (0..4000).collect();
        let held: Vec<usize> = (4000..5000).collect();
        let binned = Binned::new(&x, &fit_rows);
        let params = Params { min_leaf: 100, ..Params::default() };
        let fitted = fit(&binned, &y, &fit_rows, &held, 0.9, &params, 1);
        let ratio = held_ratio(&fitted.booster, &x, &y, &held, 0.9);
        assert!(fitted.rounds > 0 && ratio < 0.95, "ratio {ratio}");
        let wide = fitted.booster.predict(&{
            let mut r = [0f32; N_FEATURES];
            r[0] = 0.5;
            r
        });
        let narrow = fitted.booster.predict(&{
            let mut r = [0f32; N_FEATURES];
            r[0] = -0.5;
            r
        });
        assert!(wide > 1.4 && narrow < 1.0, "90% guess: {wide} where wide, {narrow} where narrow");
        // a training row routed by its bin and a new row routed by its raw value take the same path
        for (i, row) in x.iter().enumerate() {
            for (f, &value) in row.iter().enumerate().take(3) {
                for (b, &cut) in binned.cuts[f].iter().enumerate() {
                    assert_eq!(binned.bin(f, i as u32) as usize <= b, value <= cut);
                }
            }
        }
    }

    #[test]
    fn pure_noise_keeps_the_constant() {
        let mut rng = Rng::new(3);
        let n = 5000;
        let x: Vec<[f32; N_FEATURES]> =
            (0..n).map(|_| std::array::from_fn(|_| (rng.unit() * 2.0 - 1.0) as f32)).collect();
        let y: Vec<f64> = (0..n).map(|_| rng.unit()).collect();
        let fit_rows: Vec<usize> = (0..3500).collect();
        let held: Vec<usize> = (3500..n).collect();
        let fitted = fit(&Binned::new(&x, &fit_rows), &y, &fit_rows, &held, 0.5, &Params::default(), 2);
        let ratio = held_ratio(&fitted.booster, &x, &y, &held, 0.5);
        assert!(ratio > 0.99, "noise must not look learnable: {ratio}");
    }

    /// The held-out pinball loss of a booster over that of its constant start.
    fn held_ratio(b: &Booster, x: &[[f32; N_FEATURES]], y: &[f64], held: &[usize], tau: f64) -> f64 {
        let loss = |g: &dyn Fn(usize) -> f64| held.iter().map(|&r| pinball(y[r] - g(r), tau)).sum::<f64>();
        loss(&|r| b.predict(&x[r])) / loss(&|_| b.init)
    }

    /// The builder as it was before the packed counts: f64 gradients per row, every node counted from its rows.
    /// With `exact`, the gradient sums come from counts of rows above and below (as the packed builder makes them);
    /// without, from f64 gradients added row by row (as before, which rounds when tau is not 0.5).
    #[allow(clippy::too_many_arguments)]
    fn reference_fit(
        binned: &Binned,
        y: &[f64],
        fit: &[usize],
        held: &[usize],
        tau: f64,
        params: &Params,
        seed: u64,
        exact: bool,
    ) -> Booster {
        #[allow(clippy::too_many_arguments)]
        fn grow(
            b: &Binned,
            grad: &[f64],
            tau: f64,
            exact: bool,
            p: &Params,
            features: &[usize],
            rows: Vec<u32>,
            depth: usize,
            nodes: &mut Vec<(i32, u8, u32, u32)>,
            leaves: &mut Vec<(usize, Vec<u32>)>,
        ) -> u32 {
            let id = nodes.len();
            nodes.push((-1, 0, 0, 0));
            let mut best: Option<(f64, usize, u8)> = None;
            let of = |n: f64, a: f64| tau * a + (tau - 1.0) * (n - a);
            if depth < p.depth && rows.len() >= 2 * p.min_leaf {
                let total_n = rows.len() as f64;
                let total_a = rows.iter().filter(|&&r| grad[r as usize] > 0.0).count() as f64;
                let total_g: f64 =
                    if exact { of(total_n, total_a) } else { rows.iter().map(|&r| grad[r as usize]).sum() };
                let parent = total_g * total_g / (total_n + p.lambda);
                for &f in features {
                    let (mut hist_g, mut hist_n, mut hist_a) = ([0f64; MAX_BINS], [0f64; MAX_BINS], [0f64; MAX_BINS]);
                    for &r in &rows {
                        let bin = b.bin(f, r) as usize;
                        hist_g[bin] += grad[r as usize];
                        hist_n[bin] += 1.0;
                        hist_a[bin] += if grad[r as usize] > 0.0 { 1.0 } else { 0.0 };
                    }
                    let (mut gl, mut nl, mut al) = (0.0, 0.0, 0.0);
                    for bin in 0..b.cuts[f].len() {
                        gl += hist_g[bin];
                        nl += hist_n[bin];
                        al += hist_a[bin];
                        let nr = total_n - nl;
                        if nl < p.min_leaf as f64 || nr < p.min_leaf as f64 {
                            continue;
                        }
                        let (gl, gr) = if exact { (of(nl, al), of(nr, total_a - al)) } else { (gl, total_g - gl) };
                        let gain = gl * gl / (nl + p.lambda) + gr * gr / (nr + p.lambda) - parent;
                        if gain > 1e-9 && best.is_none_or(|(g, _, _)| gain > g) {
                            best = Some((gain, f, bin as u8));
                        }
                    }
                }
            }
            match best {
                Some((_, f, bin)) => {
                    let (left, right): (Vec<u32>, Vec<u32>) = rows.iter().partition(|&&r| b.bin(f, r) <= bin);
                    let l = grow(b, grad, tau, exact, p, features, left, depth + 1, nodes, leaves);
                    let r = grow(b, grad, tau, exact, p, features, right, depth + 1, nodes, leaves);
                    nodes[id] = (f as i32, bin, l, r);
                }
                None => leaves.push((id, rows)),
            }
            id as u32
        }
        let mut values: Vec<f64> = fit.iter().map(|&r| y[r]).collect();
        let init = quantile(&mut values, tau);
        let mut guess = vec![init; binned.n];
        let loss = |g: &[f64]| held.iter().map(|&r| pinball(y[r] - g[r], tau)).sum::<f64>() / held.len().max(1) as f64;
        let (mut best_loss, mut best_rounds) = (loss(&guess), 0usize);
        let mut rng = Rng::new(seed);
        let mut grad = vec![0f64; binned.n];
        let mut trees: Vec<Vec<Node>> = Vec::new();
        for round in 0..params.rounds {
            let mut sample = Vec::new();
            for &r in fit {
                if rng.unit() < params.subsample {
                    grad[r] = if y[r] - guess[r] > 0.0 { tau } else { tau - 1.0 };
                    sample.push(r as u32);
                }
            }
            let features: Vec<usize> =
                (0..params.features.min(N_FEATURES)).filter(|_| rng.unit() < params.colsample).collect();
            let (mut nodes, mut leaves) = (Vec::new(), Vec::new());
            grow(binned, &grad, tau, exact, params, &features, sample, 0, &mut nodes, &mut leaves);
            if nodes.len() == 1 {
                break;
            }
            let mut tree: Vec<Node> = nodes
                .iter()
                .map(|&(f, bin, l, r)| {
                    Node(f, if f >= 0 { binned.cuts[f as usize][bin as usize] } else { 0.0 }, l, r, 0.0)
                })
                .collect();
            for (id, rows) in &leaves {
                let mut residuals: Vec<f64> = rows.iter().map(|&r| y[r as usize] - guess[r as usize]).collect();
                tree[*id].4 = params.rate * quantile(&mut residuals, tau);
            }
            for &r in fit.iter().chain(held) {
                guess[r] += walk(&nodes, &tree, binned, r as u32);
            }
            trees.push(tree);
            let l = loss(&guess);
            if l < best_loss - 1e-12 {
                (best_loss, best_rounds) = (l, round + 1);
            } else if round + 1 - best_rounds >= params.patience {
                break;
            }
        }
        trees.truncate(best_rounds);
        Booster { init, trees }
    }

    #[test]
    fn the_packed_counts_grow_the_trees_the_plain_counts_grew() {
        let mut rng = Rng::new(17);
        let n = 7000;
        let mut x = vec![[0f32; N_FEATURES]; n];
        let mut y = vec![0f64; n];
        for (i, (row, target)) in x.iter_mut().zip(y.iter_mut()).enumerate() {
            for (f, value) in row.iter_mut().enumerate() {
                // some coarse columns (few distinct values, so many empty bins and equal cuts) and a constant one
                *value = match f % 5 {
                    0 => (rng.unit() * 6.0).floor() as f32,
                    1 => 1.0,
                    _ => (rng.unit() * 2.0 - 1.0) as f32,
                };
            }
            let trend = (i as f64 / n as f64) - 0.5;
            *target = (rng.unit() * 2.0 - 1.0) * (1.0 + f64::from(row[0])) + trend + f64::from(row[2]);
        }
        let fit_rows: Vec<usize> = (0..5000).collect();
        let held: Vec<usize> = (5000..6200).collect();
        let binned = Binned::new(&x, &fit_rows);
        for (tau, depth) in [(0.1, 3), (0.5, 5), (0.9, 4)] {
            let params = Params { min_leaf: 120, depth, features: N_FEATURES, ..Params::default() };
            let fast = fit(&binned, &y, &fit_rows, &held, tau, &params, 5).booster;
            // the same splits, leaves and stopping as the plain builder doing the same sums
            let exact = reference_fit(&binned, &y, &fit_rows, &held, tau, &params, 5, true);
            assert!(exact.trees.len() > 5, "tau {tau}: the reference learnt nothing");
            assert_eq!(fast.init, exact.init);
            assert_eq!(fast.trees, exact.trees, "tau {tau} depth {depth}");
            if tau == 0.5 {
                // gradients of plus and minus a half add up exactly in f64 too: here the old code itself must agree
                let old = reference_fit(&binned, &y, &fit_rows, &held, tau, &params, 5, false);
                assert_eq!(fast.trees, old.trees, "the old builder at tau 0.5");
            }
        }
    }

    #[test]
    #[ignore = "diagnostic: cargo test -- --ignored --nocapture"]
    fn where_the_old_rounding_first_changes_a_tree() {
        let mut rng = Rng::new(17);
        let n = 7000;
        let mut x = vec![[0f32; N_FEATURES]; n];
        let mut y = vec![0f64; n];
        for (i, (row, target)) in x.iter_mut().zip(y.iter_mut()).enumerate() {
            for (f, value) in row.iter_mut().enumerate() {
                *value = match f % 5 {
                    0 => (rng.unit() * 6.0).floor() as f32,
                    1 => 1.0,
                    _ => (rng.unit() * 2.0 - 1.0) as f32,
                };
            }
            let trend = (i as f64 / n as f64) - 0.5;
            *target = (rng.unit() * 2.0 - 1.0) * (1.0 + f64::from(row[0])) + trend + f64::from(row[2]);
        }
        let fit_rows: Vec<usize> = (0..5000).collect();
        let held: Vec<usize> = (5000..6200).collect();
        let binned = Binned::new(&x, &fit_rows);
        for (tau, depth) in [(0.1, 3), (0.9, 4)] {
            let params = Params { min_leaf: 120, depth, features: N_FEATURES, ..Params::default() };
            let exact = reference_fit(&binned, &y, &fit_rows, &held, tau, &params, 5, true);
            let old = reference_fit(&binned, &y, &fit_rows, &held, tau, &params, 5, false);
            let first = exact.trees.iter().zip(&old.trees).position(|(a, b)| a != b);
            eprintln!(
                "tau {tau}: trees exact {} old {}, first different tree {first:?}",
                exact.trees.len(),
                old.trees.len()
            );
            if let Some(i) = first {
                eprintln!("  exact {:?}\n  old   {:?}", exact.trees[i], old.trees[i]);
            }
            let loss = |b: &Booster| {
                held.iter().map(|&r| pinball(y[r] - b.predict(&x[r]), tau)).sum::<f64>() / held.len() as f64
            };
            eprintln!("  held-out pinball: exact {:.6} old {:.6}", loss(&exact), loss(&old));
        }
    }

    #[test]
    fn a_larger_child_is_its_parent_less_the_smaller_one_exactly() {
        let mut rng = Rng::new(4);
        let n = 3000;
        let x: Vec<[f32; N_FEATURES]> = (0..n).map(|_| std::array::from_fn(|_| rng.unit() as f32)).collect();
        let rows: Vec<u32> = (0..n as u32).filter(|_| rng.unit() < 0.8).collect();
        let tags: Vec<u64> = rows.iter().map(|_| if rng.unit() < 0.3 { ROW_ABOVE } else { ROW }).collect();
        let all: Vec<usize> = (0..n).collect();
        let binned = Binned::new(&x, &all);
        let columns: Vec<&[u8]> = (0..7).map(|f| binned.column(f)).collect();
        let histogram = |rows: &[u32], tags: &[u64]| {
            let mut out = vec![[0u64; MAX_BINS]; columns.len()];
            count(&columns, rows, tags, &mut out);
            out
        };
        let mut parent = histogram(&rows, &tags);
        let small = |r: &u32| binned.bin(3, *r) < 20;
        let pick = |keep: bool| -> (Vec<u32>, Vec<u64>) {
            rows.iter().zip(&tags).filter(|(r, _)| small(r) == keep).map(|(r, t)| (*r, *t)).unzip()
        };
        let ((sr, st), (lr, lt)) = (pick(true), pick(false));
        for (a, b) in parent.iter_mut().zip(&histogram(&sr, &st)) {
            for (u, v) in a.iter_mut().zip(b) {
                *u -= *v;
            }
        }
        assert_eq!(parent, histogram(&lr, &lt));
    }

    #[test]
    fn quantile_and_pinball() {
        let mut v = vec![5.0, 1.0, 3.0, 2.0, 4.0];
        assert_eq!(quantile(&mut v, 0.5), 3.0);
        assert_eq!(quantile(&mut v, 0.0), 1.0);
        assert_eq!(pinball(2.0, 0.9), 1.8);
        assert!((pinball(-2.0, 0.9) - 0.2).abs() < 1e-12);
    }
}
