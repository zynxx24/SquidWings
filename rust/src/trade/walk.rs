//! The walk-forward: train only on what was known before a date, trade the weeks after it, and judge a setting by the money
//! it made on dates it never trained on.
//!
//! A fold is a rehearsal of what a retraining would have done (addons/trading/quant/rollback.py, ported): the trees fit the
//! rows whose outcomes were finished before the date, stop early on the stretch just before it, pick the entry bar on that
//! same stretch, and then trade the window after the date one position at a time with the real result of every plan after
//! the spread. Several dates tell whether a setting pays in general or only on the stretch it was graded on. The exam rows
//! (the newest share) never reach a fold, so the exam stays an honest last look at everything chosen here.
//!
//! Two heads read the same rows. The value head says what each plan earns; the win head says how likely it is to pay at all,
//! and its chances are calibrated on the stretch it did not train on (calib.rs), so "0.7" means about 7 in 10. A setting is a
//! shape of trees plus `pmin`, the chance a call must have before it may be taken: the ratio the owner asked for (10 trades,
//! at most 3 lost) is asked of the calls, and measured on the dates, not assumed.

use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use super::calib::{self, Calibrator};
use super::ev::{self, Binned, Booster, Params, Task};
use super::stats::{self, Stats, Threshold, Trade};
use crate::candle::when;

pub const MIN_TRAIN_ROWS: usize = 600;
pub const FIRST_SHARE: f64 = 0.4;
pub const WINDOW_SHARE: f64 = 0.06;
pub const EXAM_SHARE: f64 = 0.15;
pub const VAL_SHARE: f64 = 0.15;
pub const MIN_VAL_ROWS: usize = 150;
pub const DEFAULT_FOLDS: usize = 6;
/// A setting needs this many trades over all its folds before it may be chosen: fewer prove nothing.
pub const MIN_POOLED_TRADES: usize = 30;
pub const MIN_ROUNDS: usize = 5;
/// The share of trades that should pay (10 trades, at most 3 lost). 0 switches the ratio off.
pub const DEFAULT_RATIO: f64 = 0.70;
/// The most settings a run may add to the grid at random (`--explore`).
pub const MAX_EXPLORE: usize = 64;
/// How far ahead of the setting that is trading a new champion must be, as a share of that setting's score, to take its place.
pub const KEEP_MARGIN: f64 = 0.15;
/// The settings the report lists: the chosen one, the one that was trading, and the best of the rest.
pub const BOARD_KEEP: usize = 40;

/// The memory as the trainer reads it: one row per closed bar, in time order, every one with its outcomes complete.
pub struct Data {
    pub n: usize,
    pub f: usize,
    pub p: usize,
    pub hold: usize,
    pub x: Vec<f32>,
    pub res: Vec<f32>,
    /// 1 where the plan paid (its result is above zero), else 0: what the win head learns.
    pub win: Vec<f32>,
    pub times: Vec<f64>,
    pub atr: Vec<f32>,
    /// The sets of columns a setting may read: (label, allowed), the first being the one a plain run uses.
    pub variants: Vec<(String, Vec<bool>)>,
    pub names: Vec<String>,
    pub plan_names: Vec<String>,
    pub ref_buy: usize,
    pub ref_sell: usize,
    /// Dollars one unit of price is worth at the lot size the panel shows.
    pub usd_per_unit: f64,
}

impl Data {
    pub fn allowed(&self, variant: usize) -> &[bool] {
        &self.variants[variant.min(self.variants.len() - 1)].1
    }

    pub fn plan(&self, p: usize) -> &str {
        self.plan_names.get(p).map_or("?", String::as_str)
    }
}

/// 1 for every plan result above zero (the plan paid), else 0.
pub fn wins_of(res: &[f32]) -> Vec<f32> {
    res.iter().map(|&r| f32::from(r > 0.0)).collect()
}

/// One setting: the trees' shape, the sample weights, the columns, how many fits are averaged, and the chance a call needs.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Config {
    pub label: String,
    pub depth: usize,
    pub rate: f64,
    pub min_leaf: usize,
    pub lambda: f64,
    pub rounds: usize,
    pub recency: bool,
    pub variant: usize,
    pub bags: usize,
    /// A call's edge is its value less this many times the fits' disagreement.
    pub caution: f64,
    /// The calibrated chance (lower side) a call must have to be taken; 0 takes any call that clears the edge.
    #[serde(default)]
    pub pmin: f64,
}

impl Config {
    pub fn params(&self) -> Params {
        Params {
            rounds: self.rounds,
            rate: self.rate,
            depth: self.depth,
            min_leaf: self.min_leaf,
            lambda: self.lambda,
            ..Params::default()
        }
    }
}

/// The settings a search tries: a few depths and weights, and the sets of columns the data offers.
pub fn grid(variants: usize, bags: usize) -> Vec<Config> {
    let make = |label: &str, depth: usize, min_leaf: usize, recency: bool, variant: usize| Config {
        label: format!("{label} v{variant}"),
        depth,
        rate: 0.05,
        min_leaf,
        lambda: 50.0,
        rounds: 160,
        recency,
        variant,
        bags,
        caution: 0.5,
        pmin: 0.0,
    };
    let mut out = vec![
        make("d2", 2, 300, false, 0),
        make("d3", 3, 250, false, 0),
        make("d3 baru", 3, 250, true, 0),
        make("d4", 4, 200, false, 0),
        make("d3 rapat baru", 3, 400, true, 0),
    ];
    for variant in 1..variants.min(4) {
        out.push(make("d3", 3, 250, false, variant));
        out.push(make("d3 baru", 3, 250, true, variant));
    }
    out
}

/// The chances a call may be asked for: none (the plain money rule), then the ratio and the steps around it.
pub fn pmin_grid(ratio: f64) -> Vec<f64> {
    let mut out = vec![0.0];
    if ratio > 0.0 {
        for step in [-0.05, 0.0, 0.05, 0.10] {
            let v = ((ratio + step) * 100.0).round() / 100.0;
            if (0.5..=0.95).contains(&v) {
                out.push(v);
            }
        }
    }
    out.dedup();
    out
}

/// Whether two settings are the same trees on the same columns asking the same chance (the label and the bags do not count).
pub fn same_setting(a: &Config, b: &Config) -> bool {
    a.depth == b.depth
        && a.min_leaf == b.min_leaf
        && a.rounds == b.rounds
        && a.recency == b.recency
        && a.variant == b.variant
        && (a.rate - b.rate).abs() < 1e-9
        && (a.lambda - b.lambda).abs() < 1e-9
        && (a.caution - b.caution).abs() < 1e-9
        && (a.pmin - b.pmin).abs() < 1e-9
}

/// `count` more settings than the grid, drawn from a wider space (depth, rate, leaf size, weight decay, rounds, recency, caution,
/// columns). One seed draws the same settings every time, another seed draws others, so a search that keeps running looks at new
/// places on every round. None repeats the grid (`known`) or another drawn one.
pub fn explore(variants: usize, bags: usize, count: usize, seed: u64, known: &[Config]) -> Vec<Config> {
    const DEPTH: [usize; 4] = [2, 3, 4, 5];
    const RATE: [f64; 3] = [0.03, 0.05, 0.08];
    const LEAF: [usize; 4] = [150, 250, 400, 600];
    const LAMBDA: [f64; 4] = [20.0, 50.0, 100.0, 200.0];
    const ROUNDS: [usize; 3] = [120, 160, 240];
    const CAUTION: [f64; 3] = [0.25, 0.5, 1.0];
    let want = count.min(MAX_EXPLORE);
    let mut rng = ev::Rng::new(seed ^ 0x00E8_104E);
    let mut pick = |len: usize| ((rng.unit() * len as f64) as usize).min(len - 1);
    let mut out: Vec<Config> = Vec::new();
    for _ in 0..want * 20 {
        if out.len() >= want {
            break;
        }
        let (depth, rate, min_leaf) = (DEPTH[pick(DEPTH.len())], RATE[pick(RATE.len())], LEAF[pick(LEAF.len())]);
        let (lambda, rounds, caution) =
            (LAMBDA[pick(LAMBDA.len())], ROUNDS[pick(ROUNDS.len())], CAUTION[pick(CAUTION.len())]);
        let recency = pick(2) == 1;
        let variant = pick(variants.clamp(1, 4));
        let new = if recency { " baru" } else { "" };
        let label = format!(
            "x d{depth} e{} h{min_leaf} l{lambda:.0} n{rounds}{new} c{caution} v{variant}",
            (rate * 100.0).round()
        );
        let cfg = Config { label, depth, rate, min_leaf, lambda, rounds, recency, variant, bags, caution, pmin: 0.0 };
        if !known.iter().chain(out.iter()).any(|k| same_setting(k, &cfg)) {
            out.push(cfg);
        }
    }
    out
}

fn weights(recency: bool, fit_rows: usize, len: usize) -> Vec<f32> {
    let mut w = vec![1f32; len];
    if recency {
        for (slot, v) in w.iter_mut().zip(stats::recency_weights(fit_rows)) {
            *slot = v;
        }
    }
    w
}

pub struct Trained {
    pub bags: Vec<Booster>,
    pub rounds: Vec<usize>,
    pub held_mse: f64,
    pub gain: Vec<f64>,
    /// The win head: the same shape of fits on 0 and 1 (did the plan pay).
    pub win_bags: Vec<Booster>,
    pub win_rounds: Vec<usize>,
    /// The chances' calibration (empty until a fold fits it on its validation rows).
    pub cal: Calibrator,
}

/// The columns any setting may read. A fold bins them once and every setting shares the bins; a setting's own columns
/// are a mask on them (`Task::allowed`), so its trees are the ones it would grow on bins of its own columns.
pub fn any_allowed(data: &Data) -> Vec<bool> {
    (0..data.f).map(|j| data.variants.iter().any(|(_, allowed)| allowed.get(j).copied().unwrap_or(false))).collect()
}

/// Where a fold's rows go: the trees fit rows `0..train_hi` and stop early on `val_lo..val_hi`, and the trading starts at
/// the fold's date. A gap of one hold separates each, because a row's outcome reaches `hold` rows ahead.
struct Layout {
    train_hi: usize,
    val_lo: usize,
    val_hi: usize,
    n_val: usize,
}

fn layout(start: usize, end: usize, hold: usize, n: usize) -> Result<Layout, String> {
    let n_val = MIN_VAL_ROWS.max((VAL_SHARE * start as f64) as usize);
    if start < 2 * hold + n_val + MIN_TRAIN_ROWS || end < start || end > n {
        return Err(format!(
            "terlalu sedikit baris sebelum baris {start} untuk dilatih (butuh {})",
            2 * hold + n_val + MIN_TRAIN_ROWS
        ));
    }
    let val_hi = start - hold;
    let val_lo = val_hi - n_val;
    Ok(Layout { train_hi: val_lo - hold, val_lo, val_hi, n_val })
}

/// A fold's bins: rows `0..end` (the window's rows only take the cut points), the cut points from the rows the trees fit.
pub fn fold_bins(data: &Data, start: usize, end: usize) -> Result<Binned, String> {
    let at = layout(start, end, data.hold, data.n)?;
    let fit_rows: Vec<usize> = (0..at.train_hi).collect();
    Ok(Binned::new(&data.x, end.max(at.val_hi), data.f, &fit_rows, &any_allowed(data)))
}

/// Fits `cfg.bags` boosters of each head on `fit_rows`, with the rows binned by `binned` (nothing after its rows is
/// read). With `win_rounds` the win head runs that many rounds (no rows left to stop on), else it stops early like the
/// value head.
#[allow(clippy::too_many_arguments)]
fn train(
    data: &Data,
    cfg: &Config,
    binned: &Binned,
    fit_rows: &[usize],
    held: &[usize],
    weight: &[f32],
    seed: u64,
    win_rounds: Option<usize>,
) -> Trained {
    let allowed = data.allowed(cfg.variant);
    let value = Task { binned, y: &data.res, p: data.p, weight, allowed };
    let paid = Task { binned, y: &data.win, p: data.p, weight, allowed };
    let params = cfg.params();
    let win_params = Params { rounds: win_rounds.unwrap_or(params.rounds), ..params };
    let bags = cfg.bags.max(1);
    let grown: Vec<ev::Grown> = (0..2 * bags)
        .into_par_iter()
        .map(|j| {
            let salt = 97 * (j % bags) as u64;
            if j < bags {
                ev::fit(&value, fit_rows, held, &params, seed.wrapping_add(salt))
            } else {
                ev::fit(&paid, fit_rows, held, &win_params, seed.wrapping_add(salt + 13))
            }
        })
        .collect();
    let mut gain = vec![0f64; data.f];
    for g in &grown[..bags] {
        for (total, add) in gain.iter_mut().zip(&g.gain) {
            *total += add;
        }
    }
    let rounds = grown[..bags].iter().map(|g| g.rounds).collect();
    let held_mse = grown[..bags].iter().map(|g| g.held_mse).sum::<f64>() / bags as f64;
    let win_rounds = grown[bags..].iter().map(|g| g.rounds).collect();
    let mut boosters = grown.into_iter().map(|g| g.booster);
    let value_bags: Vec<Booster> = boosters.by_ref().take(bags).collect();
    Trained {
        bags: value_bags,
        rounds,
        held_mse,
        gain,
        win_bags: boosters.collect(),
        win_rounds,
        cal: Calibrator::default(),
    }
}

// ── what the models say about rows ───────────────────────────────────────────
/// The two heads and how to read them.
pub struct Heads<'a> {
    pub ev: &'a [Booster],
    pub win: &'a [Booster],
    pub cal: &'a Calibrator,
    pub caution: f64,
}

/// What the models say about one row, plan by plan.
pub struct RowView {
    /// The value, the fits' disagreement about it, and the value less `caution` disagreements.
    pub ev: Vec<f64>,
    pub spread: Vec<f64>,
    pub edge: Vec<f64>,
    /// The win head's raw number and its disagreement, before calibration.
    pub win: Vec<f64>,
    pub win_spread: Vec<f64>,
    /// The calibrated chance of paying, and the same for the number less `caution` disagreements (the side a call is held to).
    pub typical: Vec<f64>,
    pub chance: Vec<f64>,
}

/// One call: the plan, its edge, and the chance it was given (`typical` is what the model expects it to win).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Call {
    pub plan: usize,
    pub edge: f64,
    pub chance: f64,
    pub typical: f64,
}

fn mean_spread(bags: &[Booster], x: &[f32], p: usize) -> (Vec<f64>, Vec<f64>) {
    let mut out = vec![0f32; bags.len() * p];
    for (b, bag) in bags.iter().enumerate() {
        bag.predict(x, &mut out[b * p..(b + 1) * p]);
    }
    let k = bags.len().max(1) as f64;
    let mean: Vec<f64> =
        (0..p).map(|plan| (0..bags.len()).map(|b| f64::from(out[b * p + plan])).sum::<f64>() / k).collect();
    let spread: Vec<f64> = (0..p)
        .map(|plan| {
            ((0..bags.len()).map(|b| (f64::from(out[b * p + plan]) - mean[plan]).powi(2)).sum::<f64>() / k).sqrt()
        })
        .collect();
    (mean, spread)
}

impl Heads<'_> {
    pub fn row(&self, x: &[f32], p: usize) -> RowView {
        let (ev, spread) = mean_spread(self.ev, x, p);
        let edge = ev.iter().zip(&spread).map(|(m, s)| m - self.caution * s).collect();
        let (win, win_spread) =
            if self.win.is_empty() { (vec![1.0; p], vec![0.0; p]) } else { mean_spread(self.win, x, p) };
        let mut view = RowView { ev, spread, edge, win, win_spread, typical: Vec::new(), chance: Vec::new() };
        view.calibrate(self.cal, self.caution);
        view
    }

    /// Every row of `from..to`.
    pub fn rows(&self, x: &[f32], f: usize, p: usize, from: usize, to: usize) -> Vec<RowView> {
        (from..to).into_par_iter().map(|r| self.row(&x[r * f..(r + 1) * f], p)).collect()
    }
}

impl RowView {
    /// Reads the win head's numbers through a calibrator (an empty one leaves them as they are, between 0 and 1).
    pub fn calibrate(&mut self, cal: &Calibrator, caution: f64) {
        self.typical = self.win.iter().map(|&w| cal.apply(w)).collect();
        self.chance = self.win.iter().zip(&self.win_spread).map(|(&w, &s)| cal.apply(w - caution * s)).collect();
    }

    /// The plan with the best edge among those whose chance is at least `pmin` (0: all of them); None when none is.
    pub fn pick(&self, pmin: f64) -> Option<Call> {
        let mut best: Option<Call> = None;
        for plan in 0..self.edge.len() {
            if pmin > 0.0 && self.chance[plan] < pmin {
                continue;
            }
            if best.is_none_or(|b| self.edge[plan] > b.edge) {
                best =
                    Some(Call { plan, edge: self.edge[plan], chance: self.chance[plan], typical: self.typical[plan] });
            }
        }
        best
    }

    /// The plan with the best edge, whatever its chance (what the panel shows when no call is sure enough).
    pub fn best(&self) -> usize {
        (0..self.edge.len()).max_by(|&a, &b| self.edge[a].total_cmp(&self.edge[b])).unwrap_or(0)
    }
}

pub struct Fold {
    pub start: usize,
    pub end: usize,
    pub train_rows: usize,
    pub val_rows: usize,
    pub trades: Vec<Trade>,
    pub stats: Stats,
    pub static_plan: usize,
    pub static_sum_r: f64,
    pub buy_sum_r: f64,
    pub sell_sum_r: f64,
    pub threshold: Threshold,
    pub rounds: Vec<usize>,
    pub win_rounds: Vec<usize>,
    pub val_mse: f64,
    /// The chance this fold's calls were held to.
    pub pmin: f64,
    /// What the calibrated chances said against what happened on the window's rows, plan by plan (null without a window).
    pub reliability: Value,
}

fn sum_r(trades: &[Trade]) -> f64 {
    trades.iter().map(|t| t.r).sum()
}

/// Train before `start`, trade rows `start..end` once for every `pmins` entry (the trees and the calibration are shared).
/// `start` must leave room for the validation stretch and two gaps of one hold (a row's outcome reaches `hold` rows ahead).
/// `ratio` is the share of picks that must have paid on the validation rows for a bar to be chosen when `pmin` asks for a chance.
pub fn run_fold(
    data: &Data,
    cfg: &Config,
    start: usize,
    end: usize,
    seed: u64,
    pmins: &[f64],
    ratio: f64,
) -> Result<(Vec<Fold>, Trained), String> {
    run_fold_with(data, cfg, start, end, seed, pmins, ratio, None)
}

/// `run_fold` on bins made for this fold already (`fold_bins`), which the settings of a search share.
#[allow(clippy::too_many_arguments)]
pub fn run_fold_with(
    data: &Data,
    cfg: &Config,
    start: usize,
    end: usize,
    seed: u64,
    pmins: &[f64],
    ratio: f64,
    bins: Option<&Binned>,
) -> Result<(Vec<Fold>, Trained), String> {
    let (hold, p) = (data.hold, data.p);
    let Layout { train_hi, val_lo, val_hi, n_val } = layout(start, end, hold, data.n)?;
    let own;
    let binned = match bins {
        Some(binned) => binned,
        None => {
            own = fold_bins(data, start, end)?;
            &own
        }
    };
    let fit_rows: Vec<usize> = (0..train_hi).collect();
    let held: Vec<usize> = (val_lo..val_hi).collect();
    let rows = binned.n;
    let mut trained = train(data, cfg, binned, &fit_rows, &held, &weights(cfg.recency, train_hi, rows), seed, None);
    let plain = Calibrator::default();
    let heads = Heads { ev: &trained.bags, win: &trained.win_bags, cal: &plain, caution: cfg.caution };
    let mut val = heads.rows(&data.x, data.f, p, val_lo, val_hi);
    if !trained.win_bags.is_empty() {
        let raw: Vec<f32> = val.iter().flat_map(|v| v.win.iter().map(|&w| w as f32)).collect();
        trained.cal = Calibrator::fit(&raw, &data.win[val_lo * p..val_hi * p]);
    }
    for view in &mut val {
        view.calibrate(&trained.cal, cfg.caution);
    }
    let heads = Heads { ev: &trained.bags, win: &trained.win_bags, cal: &trained.cal, caution: cfg.caution };
    let window = heads.rows(&data.x, data.f, p, start, end);
    let reliability = if trained.win_bags.is_empty() || window.is_empty() {
        Value::Null
    } else {
        let said: Vec<f64> = window.iter().flat_map(|v| v.typical.iter().copied()).collect();
        let paid = &data.win[start * p..end * p];
        let (ece, bins) = calib::reliability(&said, paid);
        json!({"rows": end - start, "ece": stats::round(ece, 4), "brier": stats::round(calib::brier(&said, paid), 4), "bins": bins})
    };
    let static_plan = (0..p)
        .max_by(|&a, &b| {
            let mean = |k: usize| (0..train_hi).map(|r| data.res[r * p + k] as f64).sum::<f64>();
            mean(a).total_cmp(&mean(b))
        })
        .unwrap_or(0);
    let always = |plan: usize| sum_r(&stats::always(plan, start, end, hold, &data.res, p));
    let (static_sum_r, buy_sum_r, sell_sum_r) = (always(static_plan), always(data.ref_buy), always(data.ref_sell));
    let folds = pmins
        .iter()
        .map(|&pmin| {
            let target = if pmin > 0.0 { ratio } else { 0.0 };
            let (mut edges, mut realised) = (Vec::new(), Vec::new());
            for (i, view) in val.iter().enumerate() {
                if let Some(call) = view.pick(pmin) {
                    edges.push(call.edge);
                    realised.push(data.res[(val_lo + i) * p + call.plan] as f64);
                }
            }
            let threshold = stats::choose_threshold_with(&edges, &realised, target);
            let calls: Vec<Option<Call>> = window.iter().map(|view| view.pick(pmin)).collect();
            let mut trades = if threshold.trade {
                stats::replay(
                    start,
                    end,
                    hold,
                    |i| calls[i - start].filter(|c| c.edge > threshold.value).map(|c| c.plan),
                    &data.res,
                    p,
                )
            } else {
                Vec::new()
            };
            for t in &mut trades {
                t.p = calls[t.row - start].map_or(0.0, |c| c.typical);
            }
            Fold {
                start,
                end,
                train_rows: train_hi,
                val_rows: n_val,
                stats: stats::summarise(&trades, &data.atr, data.usd_per_unit),
                trades,
                static_plan,
                static_sum_r,
                buy_sum_r,
                sell_sum_r,
                threshold,
                rounds: trained.rounds.clone(),
                win_rounds: trained.win_rounds.clone(),
                val_mse: trained.held_mse,
                pmin,
                reliability: reliability.clone(),
            }
        })
        .collect();
    Ok((folds, trained))
}

// ── the dates ────────────────────────────────────────────────────────────────
/// A date works when enough rows are left to train on and its window, with the look-ahead of its results, ends before `until`.
pub fn feasible(start: usize, hold: usize, window: usize, until: usize) -> bool {
    start >= 2 * hold + MIN_VAL_ROWS.max((VAL_SHARE * start as f64) as usize) + MIN_TRAIN_ROWS
        && start + window + hold <= until
}

/// Row numbers where the trading of each fold starts: `k` windows spread over the rows, none touching the rows after `until`.
pub fn fold_starts(rows: usize, hold: usize, until: usize, k: usize, window: usize) -> Vec<usize> {
    let Some(last) = until.checked_sub(hold + window) else { return Vec::new() };
    let first = ((rows as f64 * FIRST_SHARE) as usize).max(MIN_TRAIN_ROWS);
    if last < first || k < 1 {
        return Vec::new();
    }
    let mut spread: Vec<usize> = if k == 1 {
        vec![last]
    } else {
        (0..k).map(|i| (first as f64 + (last - first) as f64 * i as f64 / (k - 1) as f64).round() as usize).collect()
    };
    spread.sort_unstable();
    spread.dedup();
    spread.into_iter().filter(|&s| feasible(s, hold, window, until)).collect()
}

pub fn window_for(rows: usize) -> usize {
    40.max((rows as f64 * WINDOW_SHARE) as usize)
}

// ── the search ───────────────────────────────────────────────────────────────
pub struct Candidate {
    pub cfg: Config,
    pub folds: Vec<Fold>,
    pub errors: Vec<String>,
    pub pooled: Stats,
    /// Trades times the lower bound of their average: what the pooled trading is worth at least.
    pub score: f64,
    pub eligible: bool,
    pub profitable_folds: usize,
}

/// Every setting, at every chance asked of its calls, on the same folds. A fold that cannot be run is reported on its setting,
/// not hidden.
pub fn search(
    data: &Data,
    configs: &[Config],
    starts: &[usize],
    window: usize,
    seed: u64,
    pmins: &[f64],
    ratio: f64,
) -> Vec<Candidate> {
    // every setting of a fold reads the same bins: they are made once per fold, not once per setting
    let bins: Vec<Result<Binned, String>> = starts.par_iter().map(|&s| fold_bins(data, s, s + window)).collect();
    let jobs: Vec<(usize, usize)> = (0..configs.len()).flat_map(|c| (0..starts.len()).map(move |s| (c, s))).collect();
    let mut outs: Vec<Option<Result<Vec<Fold>, String>>> = jobs
        .par_iter()
        .map(|&(c, s)| {
            let folds = bins[s].as_ref().map_err(Clone::clone).and_then(|binned| {
                run_fold_with(
                    data,
                    &configs[c],
                    starts[s],
                    starts[s] + window,
                    seed.wrapping_add(31 * s as u64),
                    pmins,
                    ratio,
                    Some(binned),
                )
            });
            Some(folds.map(|(folds, _)| folds))
        })
        .collect();
    let mut found = Vec::new();
    for (c, cfg) in configs.iter().enumerate() {
        let mut by_pmin: Vec<(Vec<Fold>, Vec<String>)> = pmins.iter().map(|_| (Vec::new(), Vec::new())).collect();
        for s in 0..starts.len() {
            match outs[c * starts.len() + s].take() {
                Some(Ok(folds)) => {
                    for (slot, fold) in by_pmin.iter_mut().zip(folds) {
                        slot.0.push(fold);
                    }
                }
                Some(Err(e)) => by_pmin.iter_mut().for_each(|slot| slot.1.push(e.clone())),
                None => {}
            }
        }
        for (&pmin, (folds, errors)) in pmins.iter().zip(by_pmin) {
            let all: Vec<Trade> = folds.iter().flat_map(|f| f.trades.iter().copied()).collect();
            let r: Vec<f64> = all.iter().map(|t| t.r).collect();
            let score = if r.is_empty() { f64::NEG_INFINITY } else { r.len() as f64 * stats::lower_bound(&r) };
            let label = if pmin > 0.0 { format!("{} p{:.0}", cfg.label, pmin * 100.0) } else { cfg.label.clone() };
            found.push(Candidate {
                cfg: Config { label, pmin, ..cfg.clone() },
                pooled: stats::summarise(&all, &data.atr, data.usd_per_unit),
                profitable_folds: folds.iter().filter(|f| f.stats.sum_r > 0.0).count(),
                eligible: all.len() >= MIN_POOLED_TRADES,
                folds,
                errors,
                score,
            });
        }
    }
    found
}

/// The setting to trade, in this order of preference: one that made money AND kept the ratio on the dates, one that made money,
/// any with enough trades; each by the lower bound of its pooled trading. With none eligible, the one that earned most.
pub fn champion(candidates: &[Candidate], ratio: f64) -> usize {
    let best = |keep: &dyn Fn(&Candidate) -> bool, key: &dyn Fn(&Candidate) -> f64| {
        candidates
            .iter()
            .enumerate()
            .filter(|(_, c)| keep(c))
            .max_by(|a, b| key(a.1).total_cmp(&key(b.1)).then(b.0.cmp(&a.0)))
            .map(|(i, _)| i)
    };
    let score = |c: &Candidate| c.score;
    let kept = |c: &Candidate| ratio > 0.0 && c.pooled.win_rate.is_some_and(|w| w >= ratio) && c.pooled.sum_r > 0.0;
    best(&|c| c.eligible && kept(c), &score)
        .or_else(|| best(&|c| c.eligible && c.pooled.sum_r > 0.0, &score))
        .or_else(|| best(&|c| c.eligible, &score))
        .or_else(|| best(&|_| true, &|c| c.pooled.sum_r))
        .unwrap_or(0)
}

/// Where a candidate stands in `champion`'s order of preference: 4 pays and keeps the ratio, 3 pays, 2 has enough trades, 1 has neither.
fn tier(c: &Candidate, ratio: f64) -> u8 {
    if !c.eligible {
        1
    } else if ratio > 0.0 && c.pooled.win_rate.is_some_and(|w| w >= ratio) && c.pooled.sum_r > 0.0 {
        4
    } else if c.pooled.sum_r > 0.0 {
        3
    } else {
        2
    }
}

/// The setting to trade when one is trading already: the champion, unless the trading setting stands in the same tier and the
/// champion is no more than `margin` of its score ahead of it. A setting that took the lead by a hair on one round is not a
/// reason to change the model; one that clearly wins is.
pub fn settle(candidates: &[Candidate], ratio: f64, champ: usize, incumbent: Option<usize>, margin: f64) -> usize {
    let Some(held) = incumbent.filter(|&i| i != champ && i < candidates.len() && champ < candidates.len()) else {
        return champ;
    };
    let (new, old) = (&candidates[champ], &candidates[held]);
    let level = tier(new, ratio);
    if level != tier(old, ratio) {
        return champ;
    }
    let (ahead, behind) = if level == 1 { (new.pooled.sum_r, old.pooled.sum_r) } else { (new.score, old.score) };
    if ahead - behind <= margin * behind.abs().max(1.0) { held } else { champ }
}

/// The settings trained on every row for `rounds` rounds each (`win_rounds` for the win head; no rows left to stop on): what
/// trades live. The calibration is the one a fold fitted (`Trained::cal` of the fold that chose the bar).
pub fn final_fit(data: &Data, cfg: &Config, rounds: usize, win_rounds: usize, seed: u64) -> Trained {
    let fit_rows: Vec<usize> = (0..data.n).collect();
    let cfg = Config { rounds: rounds.max(MIN_ROUNDS), ..cfg.clone() };
    let binned = Binned::new(&data.x, data.n, data.f, &fit_rows, &any_allowed(data));
    train(
        data,
        &cfg,
        &binned,
        &fit_rows,
        &[],
        &weights(cfg.recency, data.n, data.n),
        seed,
        Some(win_rounds.max(MIN_ROUNDS)),
    )
}

pub fn median(values: &[usize]) -> usize {
    let mut v = values.to_vec();
    v.sort_unstable();
    v.get(v.len() / 2).copied().unwrap_or(0)
}

// ── what the report says about a fold ───────────────────────────────────────
pub fn threshold_json(t: &Threshold) -> Value {
    json!({"value": t.value, "trade": t.trade, "confirmed": t.confirmed, "picks": t.picks, "mean": (t.mean * 1e4).round() / 1e4,
           "win_rate": stats::round(t.win_rate, 3)})
}

pub fn fold_json(data: &Data, f: &Fold) -> Value {
    let last = f.end.saturating_sub(1).max(f.start).min(data.n - 1);
    json!({"start": f.start, "end": f.end, "from": when(data.times[f.start.min(data.n - 1)]), "to": when(data.times[last]),
           "train_rows": f.train_rows, "val_rows": f.val_rows, "stats": stats::stats_json(&f.stats), "pmin": f.pmin,
           "threshold": threshold_json(&f.threshold), "rounds": f.rounds, "win_rounds": f.win_rounds,
           "val_mse": (f.val_mse * 1e5).round() / 1e5,
           "static": {"plan": data.plan(f.static_plan), "sum_r": (f.static_sum_r * 1e3).round() / 1e3},
           "always_buy_sum_r": (f.buy_sum_r * 1e3).round() / 1e3, "always_sell_sum_r": (f.sell_sum_r * 1e3).round() / 1e3})
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use crate::trade::ev::Rng;

    /// Rows where feature 0 decides: above 0 plan 0 pays and plan 2 loses, below 0 the other way round; plan 1 is noise.
    pub fn planted(n: usize, f: usize, hold: usize, edge: f32, seed: u64) -> Data {
        let mut rng = Rng::new(seed);
        let p = 3;
        let mut x = vec![0f32; n * f];
        let mut res = vec![0f32; n * p];
        for r in 0..n {
            for j in 0..f {
                x[r * f + j] = (rng.unit() * 2.0 - 1.0) as f32;
            }
            let side = if x[r * f] > 0.0 { 1.0 } else { -1.0 };
            let noise = |rng: &mut Rng| ((rng.unit() * 2.0 - 1.0) * 1.2) as f32;
            res[r * p] = edge * side + noise(&mut rng);
            res[r * p + 1] = noise(&mut rng);
            res[r * p + 2] = -edge * side + noise(&mut rng);
        }
        Data {
            n,
            f,
            p,
            hold,
            x,
            win: wins_of(&res),
            res,
            times: (0..n).map(|i| 1_700_000_000.0 + 900.0 * i as f64).collect(),
            atr: vec![5.0; n],
            variants: vec![("semua".into(), vec![true; f])],
            names: (0..f).map(|j| format!("x{j}")).collect(),
            plan_names: vec!["a".into(), "b".into(), "c".into()],
            ref_buy: 0,
            ref_sell: 2,
            usd_per_unit: 1.0,
        }
    }

    fn quick(variant: usize) -> Config {
        Config {
            label: "t".into(),
            depth: 2,
            rate: 0.1,
            min_leaf: 120,
            lambda: 20.0,
            rounds: 60,
            recency: false,
            variant,
            bags: 2,
            caution: 0.3,
            pmin: 0.0,
        }
    }

    #[test]
    fn dates_leave_room_to_train_and_never_touch_the_exam() {
        let starts = fold_starts(6000, 8, 5100, 6, window_for(5100));
        assert!(starts.len() >= 4, "{starts:?}");
        let window = window_for(5100);
        assert!(starts.iter().all(|&s| feasible(s, 8, window, 5100)));
        assert!(starts.iter().all(|&s| s + window + 8 <= 5100), "a window and its look-ahead end before the exam");
        assert!(starts.windows(2).all(|w| w[0] < w[1]));
        assert!(fold_starts(300, 8, 250, 6, 40).is_empty(), "too few rows: no dates");
        assert_eq!(fold_starts(6000, 8, 5100, 1, window).len(), 1);
    }

    #[test]
    fn a_fold_trades_a_planted_edge_after_training_only_before_its_date() {
        let data = planted(5000, 6, 4, 0.6, 3);
        let (folds, trained) = run_fold(&data, &quick(0), 3500, 4000, 1, &[0.0], 0.0).expect("fold");
        let fold = &folds[0];
        assert!(trained.rounds.iter().all(|&r| r > 3), "the edge is found: {:?}", trained.rounds);
        assert!(
            fold.threshold.trade && fold.stats.trades > 20,
            "trades {} threshold {:?}",
            fold.stats.trades,
            fold.threshold
        );
        assert!(fold.stats.avg_r > 0.3, "avg {}", fold.stats.avg_r);
        assert!(
            fold.stats.sum_r > fold.static_sum_r + 5.0,
            "better than the plan that paid in training: {} vs {}",
            fold.stats.sum_r,
            fold.static_sum_r
        );
        assert!(fold.trades.windows(2).all(|w| w[1].row >= w[0].row + data.hold), "one position at a time");
        assert!(fold.trades.iter().all(|t| (3500..4000).contains(&t.row)));
    }

    #[test]
    fn nothing_after_the_window_changes_the_fold() {
        // the fold must not depend on rows from its end on: scramble them and the answer is the same
        let a = planted(5000, 6, 4, 0.5, 8);
        let mut b = planted(5000, 6, 4, 0.5, 8);
        let mut rng = Rng::new(99);
        for r in 4000..5000 {
            for j in 0..b.p {
                b.res[r * b.p + j] = (rng.unit() * 10.0 - 5.0) as f32;
            }
            for j in 0..b.f {
                b.x[r * b.f + j] = (rng.unit() * 6.0 - 3.0) as f32;
            }
        }
        let pmins = [0.0, 0.6];
        let (fa, ta) = run_fold(&a, &quick(0), 3500, 4000, 2, &pmins, 0.7).expect("a");
        let (fb, tb) = run_fold(&b, &quick(0), 3500, 4000, 2, &pmins, 0.7).expect("b");
        for (x, y) in fa.iter().zip(&fb) {
            assert_eq!(x.trades, y.trades);
            assert_eq!(x.threshold, y.threshold);
            assert_eq!(x.rounds, y.rounds);
            assert_eq!(x.win_rounds, y.win_rounds);
        }
        assert_eq!(ta.cal, tb.cal, "the calibration reads nothing from after the window either");
    }

    #[test]
    fn without_an_edge_the_search_finds_no_money() {
        let data = planted(6000, 6, 4, 0.0, 5);
        let until = 5100;
        let window = window_for(until);
        let starts = fold_starts(until, 4, until, 5, window);
        let configs = vec![quick(0), Config { label: "dalam".into(), depth: 3, ..quick(0) }];
        let found = search(&data, &configs, &starts, window, 4, &[0.0], 0.0);
        let best = &found[champion(&found, 0.0)];
        let avg = best.pooled.avg_r;
        assert!(
            avg < 0.12,
            "noise must not look like an edge: pooled average {avg} over {} trades",
            best.pooled.trades
        );
    }

    #[test]
    fn the_search_prefers_the_setting_with_the_better_lower_bound() {
        let data = planted(6000, 6, 4, 0.6, 12);
        let until = 5100;
        let window = window_for(until);
        let starts = fold_starts(until, 4, until, 5, window);
        let weak = Config { label: "lemah".into(), rounds: 1, rate: 0.001, ..quick(0) };
        let found = search(&data, &[weak, quick(0)], &starts, window, 4, &[0.0], 0.0);
        assert_eq!(
            champion(&found, 0.0),
            1,
            "scores {:?}",
            found.iter().map(|c| (c.score, c.pooled.trades)).collect::<Vec<_>>()
        );
        assert!(found[1].profitable_folds >= starts.len() - 1);
    }

    #[test]
    fn the_win_head_tells_the_sure_calls_apart_and_the_ratio_holds_on_the_dates_after() {
        // plan a pays 75% of the time above 0 (plan c below it): a call asked to be 65% sure should win about that often
        let data = planted(5000, 6, 4, 0.6, 3);
        let (folds, trained) = run_fold(&data, &quick(0), 3500, 4000, 1, &[0.0, 0.65, 0.9], 0.7).expect("fold");
        assert!(!trained.win_bags.is_empty() && !trained.cal.x.is_empty(), "the win head and its calibration exist");
        let (plain, sure, impossible) = (&folds[0], &folds[1], &folds[2]);
        assert!(sure.stats.trades > 15, "{:?}", sure.stats);
        let (won, said) = (sure.stats.win_rate.unwrap_or(0.0), sure.stats.p_mean.unwrap_or(0.0));
        assert!(won >= 0.68, "the ratio held on rows after the date: {won}");
        assert!((said - won).abs() < 0.12 && said > 0.6, "the model said {said} and {won} came true");
        assert_eq!(impossible.stats.trades, 0, "no call is 90% sure on this data");
        assert!(plain.stats.trades + 5 >= sure.stats.trades, "asking for more only takes fewer calls");
        assert!(sure.threshold.win_rate >= 0.7, "the bar kept the ratio on the validation rows: {:?}", sure.threshold);
        let ece = sure.reliability["ece"].as_f64().unwrap_or(1.0);
        assert!(ece < 0.06, "calibrated on rows it never saw: {}", sure.reliability);
    }

    #[test]
    fn with_no_edge_no_call_is_sure_enough_to_be_taken_at_the_ratio() {
        let data = planted(6000, 6, 4, 0.0, 5);
        let until = 5100;
        let window = window_for(until);
        let starts = fold_starts(until, 4, until, 5, window);
        let pmins = pmin_grid(0.7);
        assert_eq!(pmins, vec![0.0, 0.65, 0.7, 0.75, 0.8]);
        let found = search(&data, &[quick(0)], &starts, window, 4, &pmins, 0.7);
        assert_eq!(found.len(), pmins.len());
        for c in found.iter().filter(|c| c.cfg.pmin >= 0.65) {
            assert!(c.pooled.trades < MIN_POOLED_TRADES, "{} took {} trades on noise", c.cfg.label, c.pooled.trades);
        }
        let chosen = &found[champion(&found, 0.7)];
        let passes = chosen.eligible && chosen.pooled.win_rate.unwrap_or(0.0) >= 0.7 && chosen.pooled.sum_r > 0.0;
        assert!(!passes, "noise must not pass for a ratio: {:?}", chosen.pooled);
    }

    fn candidate(label: &str, trades: usize, win_rate: f64, sum_r: f64, score: f64) -> Candidate {
        Candidate {
            cfg: Config { label: label.into(), ..quick(0) },
            folds: Vec::new(),
            errors: Vec::new(),
            pooled: Stats { trades, win_rate: Some(win_rate), sum_r, ..Stats::default() },
            score,
            eligible: trades >= MIN_POOLED_TRADES,
            profitable_folds: 1,
        }
    }

    #[test]
    fn the_ratio_decides_before_the_size_of_the_profit() {
        let found = vec![
            candidate("kaya", 80, 0.55, 30.0, 40.0),
            candidate("rasio", 60, 0.74, 9.0, 12.0),
            candidate("sedikit", 5, 0.9, 4.0, 99.0),
        ];
        assert_eq!(champion(&found, 0.7), 1, "the setting that pays and keeps the ratio, though it earns less");
        assert_eq!(champion(&found, 0.0), 0, "without a ratio the lower bound alone decides");
        assert_eq!(
            champion(&found[..1], 0.7),
            0,
            "none keeps it: the richest eligible one, which the exam then refuses"
        );
        let poor = vec![candidate("a", 5, 0.5, -3.0, -1.0), candidate("b", 8, 0.5, 2.0, 0.5)];
        assert_eq!(champion(&poor, 0.7), 1, "nothing has enough trades: whichever earned more");
        assert_eq!(champion(&[], 0.7), 0);
    }

    #[test]
    fn a_call_must_be_sure_enough_and_among_those_the_best_edge_wins() {
        let view = RowView {
            ev: vec![0.5, 0.9, 0.2],
            spread: vec![0.0; 3],
            edge: vec![0.5, 0.9, 0.2],
            win: vec![0.8, 0.6, 0.9],
            win_spread: vec![0.0; 3],
            typical: vec![0.8, 0.6, 0.9],
            chance: vec![0.8, 0.6, 0.9],
        };
        assert_eq!(view.pick(0.0).map(|c| c.plan), Some(1), "no chance asked: the best edge");
        assert_eq!(
            view.pick(0.7).map(|c| c.plan),
            Some(0),
            "plan 1 is not sure enough: the best edge among the sure ones"
        );
        assert_eq!(view.pick(0.95), None);
        assert_eq!(view.best(), 1, "what the panel shows when nothing is sure enough");
        assert_eq!(pmin_grid(0.0), vec![0.0]);
        assert_eq!(pmin_grid(0.93), vec![0.0, 0.88, 0.93], "no step goes past 95%");
    }

    #[test]
    fn a_final_fit_runs_the_rounds_it_is_given() {
        let data = planted(3000, 5, 4, 0.5, 6);
        let trained = final_fit(&data, &quick(0), 12, 7, 3);
        assert!(trained.bags.iter().all(|b| b.trees.len() <= 12 && !b.trees.is_empty()));
        assert!(
            trained.win_bags.iter().all(|b| b.trees.len() <= 7 && !b.trees.is_empty()),
            "the win head runs its own rounds"
        );
        assert_eq!(median(&[3, 9, 5]), 5);
    }

    #[test]
    fn explore_draws_new_settings_the_same_way_for_one_seed() {
        let known = grid(4, 2);
        let labels = |v: &[Config]| v.iter().map(|c| c.label.clone()).collect::<Vec<_>>();
        let (a, b, c) = (explore(4, 2, 12, 7, &known), explore(4, 2, 12, 7, &known), explore(4, 2, 12, 8, &known));
        assert_eq!(a.len(), 12);
        assert_eq!(labels(&a), labels(&b), "one seed, one draw");
        assert_ne!(labels(&a), labels(&c), "another seed, other settings");
        for (i, x) in a.iter().enumerate() {
            assert!(!known.iter().any(|k| same_setting(k, x)), "{} is in the grid already", x.label);
            assert!(!a[..i].iter().any(|k| same_setting(k, x)), "{} is drawn twice", x.label);
            assert!(x.variant < 4 && (2..=5).contains(&x.depth) && x.pmin == 0.0 && x.bags == 2, "{}", x.label);
        }
        assert!(
            explore(1, 2, 8, 7, &known).iter().all(|x| x.variant == 0),
            "one set of columns is the only one to read"
        );
        assert!(explore(4, 2, 0, 7, &known).is_empty());
        assert!(explore(4, 2, 10_000, 7, &known).len() <= MAX_EXPLORE);
    }

    #[test]
    fn two_settings_are_the_same_when_their_trees_columns_and_chance_are() {
        let a = quick(0);
        assert!(
            same_setting(&a, &Config { label: "other".into(), bags: 9, ..a.clone() }),
            "the label and the bags do not count"
        );
        assert!(!same_setting(&a, &Config { pmin: 0.7, ..a.clone() }), "another chance is another setting");
        assert!(!same_setting(&a, &Config { variant: 1, ..a.clone() }));
        assert!(!same_setting(&a, &Config { depth: 3, ..a.clone() }));
        assert!(!same_setting(&a, &Config { rate: 0.2, ..a.clone() }));
    }

    #[test]
    fn a_new_champion_must_clearly_beat_the_setting_that_is_trading() {
        let found = vec![
            candidate("tua", 60, 0.74, 9.0, 10.0),
            candidate("baru", 60, 0.75, 9.5, 11.0),
            candidate("jauh", 60, 0.78, 12.0, 14.0),
            candidate("rugi", 60, 0.5, -4.0, -3.0),
        ];
        assert_eq!(settle(&found, 0.7, 1, Some(0), KEEP_MARGIN), 0, "10% ahead is luck: the trading setting stays");
        assert_eq!(settle(&found, 0.7, 2, Some(0), KEEP_MARGIN), 2, "40% ahead takes over");
        assert_eq!(settle(&found, 0.7, 1, None, KEEP_MARGIN), 1, "nothing was trading: the champion");
        assert_eq!(settle(&found, 0.7, 1, Some(1), KEEP_MARGIN), 1, "the champion is the trading one");
        assert_eq!(
            settle(&found, 0.7, 1, Some(3), KEEP_MARGIN),
            1,
            "the trading setting stopped paying: a lower tier, no hold"
        );
        assert_eq!(settle(&found, 0.7, 1, Some(0), 0.0), 1, "no margin: any lead wins");
        assert_eq!(settle(&found, 0.7, 1, Some(99), KEEP_MARGIN), 1, "an index that is not there holds nothing");
    }
}
