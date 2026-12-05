//! Gradient-boosted regression trees for one quantile (pinball loss), on binned features.
//!
//! Each round fits a small tree to the sign of the residual (tau above the guess, tau - 1 below), then sets
//! every leaf to the tau-quantile of the residuals that landed in it, shrunk by the learning rate (the
//! LightGBM recipe for quantile loss). Rows and features are subsampled per tree. Rounds stop when the
//! held-out rows have not improved for `patience` rounds, and the trees after the best round are dropped.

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

struct Builder<'a> {
    binned: &'a Binned,
    grad: &'a [f64],
    params: &'a Params,
    features: Vec<usize>,
    nodes: Vec<(i32, u8, u32, u32)>,
    leaves: Vec<(usize, Vec<u32>)>,
}

impl Builder<'_> {
    fn build(&mut self, rows: Vec<u32>, depth: usize) -> u32 {
        let id = self.nodes.len();
        self.nodes.push((-1, 0, 0, 0));
        let split = if depth < self.params.depth && rows.len() >= 2 * self.params.min_leaf {
            self.best_split(&rows)
        } else {
            None
        };
        match split {
            Some((feature, bin)) => {
                let (left, right): (Vec<u32>, Vec<u32>) =
                    rows.iter().partition(|&&row| self.binned.bin(feature, row) <= bin);
                let l = self.build(left, depth + 1);
                let r = self.build(right, depth + 1);
                self.nodes[id] = (feature as i32, bin, l, r);
            }
            None => self.leaves.push((id, rows)),
        }
        id as u32
    }

    fn best_split(&self, rows: &[u32]) -> Option<(usize, u8)> {
        let (min_leaf, lambda) = (self.params.min_leaf as f64, self.params.lambda);
        let total_g: f64 = rows.iter().map(|&r| self.grad[r as usize]).sum();
        let total_n = rows.len() as f64;
        let parent = total_g * total_g / (total_n + lambda);
        let mut best: Option<(f64, usize, u8)> = None;
        let mut hist_g = [0f64; MAX_BINS];
        let mut hist_n = [0f64; MAX_BINS];
        for &f in &self.features {
            hist_g.fill(0.0);
            hist_n.fill(0.0);
            let column = &self.binned.bins[f * self.binned.n..(f + 1) * self.binned.n];
            for &r in rows {
                let b = column[r as usize] as usize;
                hist_g[b] += self.grad[r as usize];
                hist_n[b] += 1.0;
            }
            let (mut gl, mut nl) = (0.0, 0.0);
            for b in 0..self.binned.cuts[f].len() {
                gl += hist_g[b];
                nl += hist_n[b];
                let nr = total_n - nl;
                if nl < min_leaf || nr < min_leaf {
                    continue;
                }
                let gr = total_g - gl;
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
    let mut grad = vec![0f64; binned.n];
    let mut trees: Vec<Vec<Node>> = Vec::new();
    for round in 0..params.rounds {
        let mut sample: Vec<u32> = Vec::with_capacity(fit.len());
        for &r in fit {
            if rng.unit() < params.subsample {
                grad[r] = if y[r] - guess[r] > 0.0 { tau } else { tau - 1.0 };
                sample.push(r as u32);
            }
        }
        let features: Vec<usize> =
            (0..params.features.min(N_FEATURES)).filter(|_| rng.unit() < params.colsample).collect();
        let mut builder = Builder { binned, grad: &grad, params, features, nodes: Vec::new(), leaves: Vec::new() };
        builder.build(sample, 0);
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

    #[test]
    fn quantile_and_pinball() {
        let mut v = vec![5.0, 1.0, 3.0, 2.0, 4.0];
        assert_eq!(quantile(&mut v, 0.5), 3.0);
        assert_eq!(quantile(&mut v, 0.0), 1.0);
        assert_eq!(pinball(2.0, 0.9), 1.8);
        assert!((pinball(-2.0, 0.9) - 0.2).abs() < 1e-12);
    }
}
