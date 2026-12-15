//! A fast quantile model for the next 12 M5 candles (addons/trading/quant/candle_boost.py), and the base
//! the GPT candle model (candle_lm.py) learns its corrections on.
//!
//! For every candle k = 1..12 and each of its close, high and low (in the ATR of the current bar), three
//! gradient-boosted tree models give the 10%, 50% and 90% guesses. Each is fitted with the newest 15% of the
//! training bars held out, then blended with the brainless guess (the training bars' own quantile): the
//! weight, 0 to 1, is the one that scored best on the held-out bars, and 0 (the brainless guess alone) when
//! the trees did not beat it there. A model in doubt so falls back to no brain instead of guessing; the exam
//! on the newest bars (never trained on) and the walk-forward periods before it show how that holds on bars
//! it has not seen.
//!
//! The train and exam split is candle_lm.Dataset's, so both models sit the same exam.
//!
//! Two sizes (`Setup::profile`): `cepat` (depth-3 trees on 31 columns, about 40 s on a laptop) and `besar`
//! (depth-5 trees on all 47 columns, a slower rate, and several fits averaged per guess). An average of
//! fits is stored as one booster: the mean of their starting values and every tree with its leaves divided
//! by their number.

pub mod exam;
pub mod features;
pub mod gbdt;

use std::path::Path;
use std::time::Instant;

use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use features::{Bars, N_FEATURES, WARMUP};
use gbdt::{Binned, Booster, Params};

/// Bump when a saved model of the previous design can no longer be read.
pub const ARCH: u32 = 1;
pub const TAUS: [f64; 3] = [0.1, 0.5, 0.9];
/// A held-out loss at most this share of the brainless one keeps the trees of a 10% or 90% guess.
const KEEP_BELOW: f64 = 0.998;
/// The same for a middle guess, stricter: direction is mostly noise, and the panel shows closeness per candle.
const KEEP_MIDDLE_BELOW: f64 = 0.995;
/// Middle guesses get trees for the first candles only. Further out the move is a random walk: on gold M5
/// (2026-06 .. 2026-11) trees for candles 4 and 5 passed the held-out check and still lost the next month.
const MIDDLE_CANDLES: usize = 3;
/// The blend weights tried on the held-out bars.
const WEIGHTS: [f64; 5] = [0.25, 0.5, 0.75, 1.0, 1.25];
/// Share of the training bars held out while fitting (the newest).
const HELD_OUT: f64 = 0.15;
/// A walk-forward period is only scored with at least this many training bars before it (about 20 days).
const MIN_TRAIN_BARS: usize = 5760;

/// One bar's [target][10%, 50%, 90%] guesses.
pub type Guesses = Vec<[f64; 3]>;

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Stats {
    pub median: Vec<f64>,
    pub scale: Vec<f64>,
    pub q10: Vec<f64>,
    pub q90: Vec<f64>,
}

#[derive(Serialize, Deserialize)]
pub struct Model {
    pub arch: u32,
    pub horizon: usize,
    pub profile: Vec<f64>,
    /// The volume profile (empty in a model saved before it existed).
    #[serde(default)]
    pub vprofile: Vec<f64>,
    pub stats: Stats,
    pub boosters: Vec<[Booster; 3]>,
    /// The weight of the trees in each guess (0: the brainless guess alone).
    pub weights: Vec<[f64; 3]>,
    #[serde(default)]
    pub exam: Value,
    #[serde(default)]
    pub walk_forward: Vec<Value>,
    #[serde(default)]
    pub trained: Value,
}

impl Model {
    /// [target][10%, 50%, 90%] for one bar's features, in order (the three never cross).
    pub fn predict(&self, x: &[f32]) -> Vec<[f64; 3]> {
        self.boosters
            .iter()
            .map(|three| {
                let mut q = [three[0].predict(x), three[1].predict(x), three[2].predict(x)];
                q.sort_by(f64::total_cmp);
                q
            })
            .collect()
    }

    /// The model without its trees: what the panel and the log read.
    pub fn summary(&self) -> Value {
        let kept = self.weights.iter().flatten().filter(|&&w| w > 0.0).count();
        json!({"arch": self.arch, "horizon": self.horizon, "exam": self.exam, "walk_forward": self.walk_forward,
               "trained": self.trained, "stats": self.stats, "kept": kept, "models": self.weights.len() * 3,
               "weights": self.weights})
    }
}

pub struct Setup {
    pub name: String,
    pub horizon: usize,
    pub ctx: usize,
    pub val_fraction: f64,
    pub folds: usize,
    pub params: Params,
    /// Fits averaged per guess, each with its own sample of rows and columns.
    pub bags: usize,
    pub seed: u64,
}

impl Default for Setup {
    fn default() -> Setup {
        Setup {
            name: "cepat".into(),
            horizon: 12,
            ctx: 128,
            val_fraction: 0.10,
            folds: 4,
            params: Params::default(),
            bags: 1,
            seed: 0,
        }
    }
}

impl Setup {
    /// `cepat` or `besar`.
    pub fn profile(name: &str) -> Option<Setup> {
        match name {
            "cepat" => Some(Setup::default()),
            "besar" => Some(Setup {
                name: "besar".into(),
                params: Params {
                    rounds: 1000,
                    rate: 0.05,
                    depth: 5,
                    min_leaf: 200,
                    subsample: 0.7,
                    colsample: 0.6,
                    patience: 50,
                    lambda: 50.0,
                    features: N_FEATURES,
                },
                bags: 4,
                ..Setup::default()
            }),
            _ => None,
        }
    }
}

/// The average of several fits, as one booster.
fn average(boosters: &[Booster]) -> Booster {
    let k = boosters.len().max(1) as f64;
    let mut out = Booster::constant(boosters.iter().map(|b| b.init).sum::<f64>() / k);
    for booster in boosters {
        for tree in &booster.trees {
            let mut tree = tree.clone();
            for node in tree.iter_mut().filter(|node| node.0 < 0) {
                node.4 /= k;
            }
            out.trees.push(tree);
        }
    }
    out
}

/// candle_lm.Dataset's split: (first trained bar, first exam bar, end of training).
pub fn split(n: usize, ctx: usize, val_fraction: f64) -> Option<(usize, usize, usize)> {
    let val_start = n.checked_sub(ctx.max(((n.saturating_sub(WARMUP)) as f64 * val_fraction) as usize))?;
    let train_end = val_start.checked_sub(ctx)?;
    (train_end > WARMUP + ctx * 4).then_some((WARMUP, val_start, train_end))
}

struct Prepared {
    tr: Vec<f64>,
    unit: Vec<f64>,
    y: Vec<Vec<f64>>,
}

fn prepare(bars: &Bars, horizon: usize) -> Prepared {
    let tr = features::true_range(bars);
    let atr = features::target_atr(bars, &tr);
    let y = features::targets(bars, &atr, horizon);
    let unit = atr.iter().zip(&bars.c).map(|(a, c)| a * c).collect();
    Prepared { tr, unit, y }
}

/// The bars from..to whose targets and ATR are all known.
fn usable(data: &Prepared, from: usize, to: usize) -> Vec<usize> {
    (from..to).filter(|&i| data.unit[i].is_finite() && data.y[i].iter().all(|v| v.is_finite())).collect()
}

/// Fits on bars [WARMUP, train_end): every target's three quantile models in parallel.
fn train(bars: &Bars, data: &Prepared, train_end: usize, setup: &Setup) -> Model {
    train_on(bars, data, &usable(data, WARMUP, train_end.saturating_sub(setup.horizon)), train_end, setup)
}

/// Fits on `rows` (oldest first, the newest held out while fitting), with the volatility and volume profiles
/// of bars [WARMUP, train_end).
fn train_on(bars: &Bars, data: &Prepared, rows: &[usize], train_end: usize, setup: &Setup) -> Model {
    let horizon = setup.horizon;
    let targets = horizon * 3;
    let profile = features::profile(bars, &data.tr, WARMUP, train_end);
    let vprofile = features::volume_profile(bars, WARMUP, train_end);
    let x = features::features(bars, &profile, &vprofile);
    let held_from = rows.get(rows.len() - (rows.len() as f64 * HELD_OUT) as usize).copied().unwrap_or(train_end);
    let fit_rows: Vec<usize> = rows.iter().copied().filter(|&r| r + horizon < held_from).collect();
    let held: Vec<usize> = rows.iter().copied().filter(|&r| r >= held_from).collect();
    let binned = Binned::new(&x, &fit_rows);
    let column = |t: usize| -> Vec<f64> { data.y.iter().map(|row| row[t]).collect() };
    let mut stats = Stats { median: vec![], scale: vec![], q10: vec![], q90: vec![] };
    for t in 0..targets {
        let mut values: Vec<f64> = rows.iter().map(|&r| data.y[r][t]).collect();
        let median = gbdt::quantile(&mut values, 0.5);
        stats.scale.push(values.iter().map(|v| (v - median).abs()).sum::<f64>() / values.len().max(1) as f64);
        stats.q10.push(gbdt::quantile(&mut values, 0.1));
        stats.q90.push(gbdt::quantile(&mut values, 0.9));
        stats.median.push(median);
    }
    let jobs: Vec<(usize, usize)> = (0..targets).flat_map(|t| (0..3).map(move |j| (t, j))).collect();
    let fitted: Vec<(Booster, f64)> = jobs
        .par_iter()
        .map(|&(t, j)| {
            let y = column(t);
            let tau = TAUS[j];
            let brainless = [stats.q10[t], stats.median[t], stats.q90[t]][j];
            let seed = setup.seed.wrapping_mul(1_000_003).wrapping_add((t * 3 + j) as u64);
            if j == 1 && t / 3 >= MIDDLE_CANDLES {
                return (Booster::constant(brainless), 0.0);
            }
            let bag_seed = |k: usize| seed.wrapping_add((k as u64).wrapping_mul(0x9E37_79B9));
            let firsts: Vec<gbdt::Fitted> = (0..setup.bags.max(1))
                .map(|k| gbdt::fit(&binned, &y, &fit_rows, &held, tau, &setup.params, bag_seed(k)))
                .collect();
            let first = average(&firsts.iter().map(|f| f.booster.clone()).collect::<Vec<_>>());
            let grown = firsts.iter().any(|f| f.rounds > 0);
            let weight = if grown { blend_weight(&first, &x, &y, &held, tau) } else { 0.0 };
            if weight == 0.0 {
                return (Booster::constant(brainless), 0.0);
            }
            let again: Vec<Booster> = firsts
                .iter()
                .enumerate()
                .map(|(k, f)| {
                    let params = Params { rounds: f.rounds, ..setup.params };
                    gbdt::fit(&binned, &y, rows, &[], tau, &params, bag_seed(k)).booster
                })
                .collect();
            let mut booster = average(&again);
            for tree in &mut booster.trees {
                for node in tree.iter_mut().filter(|node| node.0 < 0) {
                    node.4 *= weight; // init is the brainless quantile, so this blends the trees with it
                }
            }
            (booster, weight)
        })
        .collect();
    let mut boosters = Vec::with_capacity(targets);
    let mut weights = Vec::with_capacity(targets);
    for three in fitted.chunks(3) {
        boosters.push([three[0].0.clone(), three[1].0.clone(), three[2].0.clone()]);
        weights.push([three[0].1, three[1].1, three[2].1]);
    }
    Model {
        arch: ARCH,
        horizon,
        profile,
        vprofile,
        stats,
        boosters,
        weights,
        exam: Value::Null,
        walk_forward: Vec::new(),
        trained: Value::Null,
    }
}

/// The weight of the trees that scores best on the held-out bars, or 0 when none beats the constant there
/// by `KEEP_BELOW` (`KEEP_MIDDLE_BELOW` for a middle guess, which must not lose closeness there either) and
/// in both halves of them: one good stretch is not enough.
fn blend_weight(booster: &Booster, x: &[[f32; N_FEATURES]], y: &[f64], held: &[usize], tau: f64) -> f64 {
    let lift: Vec<f64> = held.iter().map(|&r| booster.predict(&x[r]) - booster.init).collect();
    let half = held.len() / 2;
    let middle = tau == 0.5;
    let limit = if middle { KEEP_MIDDLE_BELOW } else { KEEP_BELOW };
    // (pinball loss, closeness) of the held-out rows from..to at weight w
    let score = |w: f64, from: usize, to: usize| -> (f64, f64) {
        held[from..to].iter().zip(&lift[from..to]).fold((0.0, 0.0), |(loss, close), (&r, &d)| {
            let err = y[r] - booster.init - w * d;
            (loss + gbdt::pinball(err, tau), close + (1.0 - err.abs()).max(0.0))
        })
    };
    let passes = |w: f64| {
        [(0, held.len()), (0, half), (half, held.len())].iter().enumerate().all(|(i, &(from, to))| {
            let ((loss, close), (loss0, close0)) = (score(w, from, to), score(0.0, from, to));
            let bar = if i == 0 { limit } else { 1.0 }; // the whole by the margin, each half at least even
            loss0 > 0.0 && loss / loss0 <= bar && (!middle || close >= close0)
        })
    };
    let mut best: Option<(f64, f64)> = None;
    for w in WEIGHTS {
        let loss = score(w, 0, held.len()).0;
        if passes(w) && best.is_none_or(|(_, l)| loss < l) {
            best = Some((w, loss));
        }
    }
    best.map_or(0.0, |(w, _)| w)
}

pub(crate) fn when(t: f64) -> String {
    let secs = t as i64;
    let (days, rest) = (secs.div_euclid(86400), secs.rem_euclid(86400));
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!("{year:04}-{month:02}-{day:02} {:02}:{:02}", rest / 3600, rest % 3600 / 60)
}

/// The exam of `model` on bars from..to, against the guess without a brain of `stats`.
fn score_with(model: &Model, bars: &Bars, data: &Prepared, from: usize, to: usize, stats: &Stats) -> Value {
    let x = features::features(bars, &model.profile, &model.vprofile);
    let rows: Vec<usize> = (from..to).collect();
    exam::exam(&rows, |r| model.predict(&x[r]), &data.y, &data.unit, stats, model.horizon)
}

fn score(model: &Model, bars: &Bars, data: &Prepared, from: usize, to: usize) -> Value {
    score_with(model, bars, data, from, to, &model.stats)
}

/// `model`'s exam on the bars a new fit of `bars` would be examined on, against `reference`'s guess without
/// a brain: how a saved model and a new one are compared fairly.
pub fn exam_on(model: &Model, bars: &Bars, reference: &Stats) -> Result<Value, String> {
    let n = bars.len();
    let (_, val_start, _) = split(n, Setup::default().ctx, Setup::default().val_fraction)
        .ok_or_else(|| format!("terlalu sedikit bar ({n})"))?;
    Ok(score_with(model, bars, &prepare(bars, model.horizon), val_start, n, reference))
}

/// The `val_fraction` that gives a file of `n` bars the same number of exam bars as `own` has with the default
/// fraction: a fit on proxy history plus the real bars then sits the real bars' exam, so the two models are scored
/// on identical bars. The half bar keeps the cut from rounding down.
pub fn exam_fraction_like(own: &Bars, n: usize, setup: &Setup) -> Result<f64, String> {
    let default = Setup::default();
    let (_, own_start, _) = split(own.len(), setup.ctx, default.val_fraction)
        .ok_or_else(|| format!("terlalu sedikit bar ({}) untuk ujian pembanding", own.len()))?;
    let exam = own.len() - own_start;
    let room = n.saturating_sub(WARMUP);
    if exam < setup.ctx || room <= exam {
        return Err(format!("ujian {exam} bar tidak muat di {n} bar"));
    }
    Ok((exam as f64 + 0.5) / room as f64)
}

/// Trains the model that sits the exam, after scoring the same recipe on `setup.folds` earlier periods of
/// the exam's length (each trained only on the bars before it): the walk-forward.
pub fn fit(bars: &Bars, setup: &Setup) -> Result<Model, String> {
    let started = Instant::now();
    let n = bars.len();
    let (_, val_start, train_end) =
        split(n, setup.ctx, setup.val_fraction).ok_or_else(|| format!("terlalu sedikit bar ({n}) untuk dilatih"))?;
    let data = prepare(bars, setup.horizon);
    let period = n - val_start;
    let mut walk = Vec::new();
    for back in (1..=setup.folds).rev() {
        let Some(from) = val_start.checked_sub(back * period) else { continue };
        let Some(end) = from.checked_sub(setup.ctx) else { continue };
        if end < WARMUP + MIN_TRAIN_BARS {
            continue;
        }
        let model = train(bars, &data, end, setup);
        walk.push(period_row(&score(&model, bars, &data, from, from + period), bars, from, from + period, end));
    }
    let mut model = train(bars, &data, train_end, setup);
    model.exam = score(&model, bars, &data, val_start, n);
    walk.push(period_row(&model.exam, bars, val_start, n, train_end));
    model.walk_forward = walk;
    model.trained = json!({
        "bars": n, "first": when(bars.t[0]), "last": when(bars.t[n - 1]), "train_end": when(bars.t[train_end - 1]),
        "exam_from": when(bars.t[val_start]), "seconds": (started.elapsed().as_secs_f64() * 100.0).round() / 100.0,
        "params": format!("{:?}", setup.params), "features": setup.params.features.min(N_FEATURES),
        "profile": setup.name, "bags": setup.bags, "val_fraction": setup.val_fraction,
    });
    Ok(model)
}

fn period_row(exam: &Value, bars: &Bars, from: usize, to: usize, train_end: usize) -> Value {
    json!({
        "from": when(bars.t[from]), "to": when(bars.t[to - 1]), "trained_bars": train_end - WARMUP,
        "score": exam["score"], "band_score": exam["band_score"], "loss": exam["loss"],
        "gain_avg_points": exam["gain_avg_points"], "edge": exam["edge"], "band_edge": exam["band_edge"],
        "band_80_hit_1": exam["per_candle"][0]["band_80_hit"],
        "gain_points": exam["per_candle"].as_array().map(|c| c.iter().map(|x| x["gain_points"].clone()).collect::<Vec<_>>()),
        "target_scores": exam["target_scores"],
    })
}

/// Every bar's guesses where no bar is guessed by trees trained on it: the GPT's start, so it learns its
/// corrections on guesses as good as the ones it gets on new bars (in sample the trees look better than they
/// are: on gold M5, 96.6% of the brainless error on their own training bars against 98.7% on the exam). The bars
/// `model` was trained on are cut into `blocks` stretches; each is guessed by the same recipe trained on the
/// others, without the bars whose targets reach into the stretch or start within `horizon` bars after it.
/// Every other bar gets `model`'s own guess, which never saw it. Also returns the trained bars' total error
/// (as a share of no brain) both ways.
pub fn out_of_fold(model: &Model, bars: &Bars, setup: &Setup, blocks: usize) -> Result<(Vec<Guesses>, Value), String> {
    let n_model = model.trained["bars"].as_u64().map_or(0, |v| v as usize);
    if n_model == 0 || bars.len() < n_model || model.trained["last"].as_str() != Some(&when(bars.t[n_model - 1])) {
        return Err("gudang M5 tidak lagi memuat bar tempat model Rust ini dilatih: latih ulang model Rust".into());
    }
    let (_, _, train_end) = split(n_model, setup.ctx, setup.val_fraction).ok_or("terlalu sedikit bar")?;
    let horizon = model.horizon;
    let data = prepare(bars, horizon);
    let x = features::features(bars, &model.profile, &model.vprofile);
    let mut all: Vec<Guesses> = x.par_iter().map(|row| model.predict(row)).collect();
    let rows = usable(&data, WARMUP, train_end - horizon);
    let in_sample = exam::exam(&rows, |r| all[r].clone(), &data.y, &data.unit, &model.stats, horizon);
    let blocks = blocks.max(2);
    let span = (train_end - WARMUP) / blocks;
    for k in 0..blocks {
        let lo = WARMUP + k * span;
        let hi = if k + 1 == blocks { train_end } else { lo + span };
        let keep: Vec<usize> = rows.iter().copied().filter(|&r| r + horizon < lo || r >= hi + horizon).collect();
        let fold = train_on(bars, &data, &keep, train_end, setup);
        let guessed: Vec<Guesses> = x[lo..hi].par_iter().map(|row| fold.predict(row)).collect();
        all.splice(lo..hi, guessed);
    }
    let held = exam::exam(&rows, |r| all[r].clone(), &data.y, &data.unit, &model.stats, horizon);
    let report = json!({
        "blocks": blocks, "rows": rows.len(), "train_end": when(bars.t[train_end - 1]),
        "in_sample": {"loss": in_sample["loss"], "score": in_sample["score"], "band_score": in_sample["band_score"]},
        "out_of_fold": {"loss": held["loss"], "score": held["score"], "band_score": held["band_score"]},
    });
    Ok((all, report))
}

/// Guesses as little-endian f32 [bars][targets][3], the GPT's base as candle_lm reads it.
pub fn write_guesses(all: &[Guesses], path: &Path) -> Result<(), String> {
    let mut bytes = Vec::with_capacity(all.len() * all.first().map_or(0, Vec::len) * 12);
    for v in all.iter().flatten().flatten() {
        bytes.extend_from_slice(&(*v as f32).to_le_bytes());
    }
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, bytes)
        .and_then(|()| std::fs::rename(&tmp, path))
        .map_err(|e| format!("{}: {e}", path.display()))
}

/// Every bar's guesses (for the GPT's base) and the newest bar's, with what turns them into prices.
pub struct Forecast {
    pub all: Vec<Vec<[f64; 3]>>,
    pub unit: f64,
    pub close: f64,
    pub time: f64,
}

pub fn forecast(model: &Model, bars: &Bars, every_bar: bool) -> Result<Forecast, String> {
    let n = bars.len();
    if n < WARMUP + 1 {
        return Err(format!("butuh minimal {} bar M5, baru ada {n}", WARMUP + 1));
    }
    let x = features::features(bars, &model.profile, &model.vprofile);
    let data = prepare(bars, model.horizon);
    let all =
        if every_bar { x.par_iter().map(|row| model.predict(row)).collect() } else { vec![model.predict(&x[n - 1])] };
    Ok(Forecast { all, unit: data.unit[n - 1], close: bars.c[n - 1], time: bars.t[n - 1] })
}

pub fn load(path: &Path) -> Result<Model, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let model: Model = serde_json::from_str(&text).map_err(|e| format!("model candle rusak: {e}"))?;
    if model.arch != ARCH {
        return Err(format!("model candle desain lama ({}), latih ulang", model.arch));
    }
    Ok(model)
}

pub fn save(model: &Model, path: &Path) -> Result<(), String> {
    let tmp = path.with_extension("json.tmp");
    let text = serde_json::to_string(model).map_err(|e| e.to_string())?;
    std::fs::write(&tmp, text)
        .and_then(|()| std::fs::rename(&tmp, path))
        .map_err(|e| format!("{}: {e}", path.display()))
}

/// `squidwings candle fit <store.csv> <model.json> [--profile cepat|besar] [--folds N] [--threads N] [--seed N]
/// [--exam-of <real.csv>]
/// [--depth N] [--rate X] [--rounds N] [--min-leaf N] [--bags N] [--features N] [--colsample X]`,
/// `squidwings candle score <model.json> <store.csv> <reference.json>`,
/// `squidwings candle oof <model.json> <store.csv> <out.f32> [--blocks N] [--threads N]` and
/// `squidwings candle predict <model.json> <store.csv>`: print JSON.
fn flag<T: std::str::FromStr>(args: &[String], name: &str) -> Option<T> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).and_then(|v| v.parse().ok())
}

pub fn main(args: &[String]) -> std::process::ExitCode {
    let flag_usize = |name: &str| flag::<usize>(args, name);
    let result = match args.first().map(String::as_str) {
        Some("fit") if args.len() >= 3 => {
            let name = flag::<String>(args, "--profile").unwrap_or_else(|| "cepat".into());
            let Some(mut setup) = Setup::profile(&name) else {
                eprintln!("profil tidak dikenal: {name} (cepat atau besar)");
                return std::process::ExitCode::FAILURE;
            };
            let p = &mut setup.params;
            p.depth = flag_usize("--depth").unwrap_or(p.depth);
            p.rate = flag::<f64>(args, "--rate").unwrap_or(p.rate);
            p.rounds = flag_usize("--rounds").unwrap_or(p.rounds);
            p.min_leaf = flag_usize("--min-leaf").unwrap_or(p.min_leaf);
            p.features = flag_usize("--features").unwrap_or(p.features).clamp(1, N_FEATURES);
            p.colsample = flag::<f64>(args, "--colsample").unwrap_or(p.colsample);
            setup.bags = flag_usize("--bags").unwrap_or(setup.bags).max(1);
            setup.folds = flag_usize("--folds").unwrap_or(setup.folds);
            setup.seed = flag::<u64>(args, "--seed").unwrap_or(0);
            let threads = flag_usize("--threads").unwrap_or(0);
            let exam_of = flag::<String>(args, "--exam-of");
            std::fs::read_to_string(&args[1]).map_err(|e| format!("{}: {e}", args[1])).and_then(|text| {
                let bars = Bars::read_csv(&text);
                if let Some(path) = &exam_of {
                    let own = std::fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))?;
                    setup.val_fraction = exam_fraction_like(&Bars::read_csv(&own), bars.len(), &setup)?;
                }
                let pool = rayon::ThreadPoolBuilder::new().num_threads(threads).build().map_err(|e| e.to_string())?;
                let model = pool.install(|| fit(&bars, &setup))?;
                save(&model, Path::new(&args[2]))?;
                Ok(model.summary())
            })
        }
        Some("score") if args.len() == 4 => load(Path::new(&args[1])).and_then(|model| {
            let reference = load(Path::new(&args[3]))?;
            let text = std::fs::read_to_string(&args[2]).map_err(|e| format!("{}: {e}", args[2]))?;
            exam_on(&model, &Bars::read_csv(&text), &reference.stats)
        }),
        Some("oof") if args.len() >= 4 => load(Path::new(&args[1])).and_then(|model| {
            let name = model.trained["profile"].as_str().unwrap_or("cepat").to_string();
            let mut setup = Setup::profile(&name).ok_or_else(|| format!("profil tidak dikenal: {name}"))?;
            if let Some(columns) = model.trained["features"].as_u64() {
                setup.params.features = (columns as usize).clamp(1, N_FEATURES);
            }
            if let Some(bags) = model.trained["bags"].as_u64() {
                setup.bags = (bags as usize).max(1);
            }
            setup.horizon = model.horizon;
            if let Some(fraction) = model.trained["val_fraction"].as_f64() {
                setup.val_fraction = fraction;
            }
            let text = std::fs::read_to_string(&args[2]).map_err(|e| format!("{}: {e}", args[2]))?;
            let bars = Bars::read_csv(&text);
            let started = Instant::now();
            let threads = flag_usize("--threads").unwrap_or(0);
            let pool = rayon::ThreadPoolBuilder::new().num_threads(threads).build().map_err(|e| e.to_string())?;
            let (all, mut report) =
                pool.install(|| out_of_fold(&model, &bars, &setup, flag_usize("--blocks").unwrap_or(5)))?;
            write_guesses(&all, Path::new(&args[3]))?;
            report["bars"] = json!(bars.len());
            report["horizon"] = json!(model.horizon);
            report["seconds"] = json!((started.elapsed().as_secs_f64() * 100.0).round() / 100.0);
            Ok(report)
        }),
        Some("predict") if args.len() == 3 => load(Path::new(&args[1])).and_then(|model| {
            let text = std::fs::read_to_string(&args[2]).map_err(|e| format!("{}: {e}", args[2]))?;
            let started = Instant::now();
            let found = forecast(&model, &Bars::read_csv(&text), false)?;
            Ok(json!({"quantiles": found.all[0], "close": found.close, "unit": found.unit, "time": found.time,
                      "ms": started.elapsed().as_secs_f64() * 1000.0}))
        }),
        _ => Err("pakai: squidwings candle fit <store.csv> <model.json> [--profile cepat|besar] [--folds N] \
                  [--threads N] [--seed N] | squidwings candle score <model.json> <store.csv> <reference.json> | \
                  squidwings candle oof <model.json> <store.csv> <out.f32> [--blocks N] [--threads N] | \
                  squidwings candle predict <model.json> <store.csv>"
            .into()),
    };
    match result {
        Ok(value) => {
            println!("{value}");
            std::process::ExitCode::SUCCESS
        }
        Err(err) => {
            eprintln!("{err}");
            std::process::ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bar_times_read_as_utc_dates() {
        assert_eq!(when(1_768_374_900.0), "2026-01-14 07:15");
        assert_eq!(when(0.0), "1970-01-01 00:00");
        assert_eq!(when(951_782_400.0), "2000-02-29 00:00");
    }

    #[test]
    fn the_split_is_candle_lm_datasets() {
        // candle_lm.Dataset with 60_982 bars, ctx 128: train 304..54_787, exam from 54_915
        assert_eq!(split(60_982, 128, 0.10), Some((304, 54_915, 54_787)));
        assert_eq!(split(500, 128, 0.10), None);
    }

    fn flat_bars(n: usize) -> Bars {
        let text: String = (0..n).map(|i| format!("{},2000,2001,1999,2000.5,10\n", 1_700_000_000 + 300 * i)).collect();
        Bars::read_csv(&text)
    }

    #[test]
    fn a_longer_file_sits_the_exam_of_a_shorter_one() {
        let setup = Setup::default();
        let own = flat_bars(60_982);
        let (_, own_start, _) = split(own.len(), setup.ctx, setup.val_fraction).expect("split");
        let exam = own.len() - own_start;
        for n in [65_000usize, 200_000, 453_000] {
            let fraction = exam_fraction_like(&own, n, &setup).expect("fraction");
            let (_, start, _) = split(n, setup.ctx, fraction).expect("split");
            assert_eq!(n - start, exam, "{n} bars");
        }
        assert!(exam_fraction_like(&flat_bars(300), 1000, &setup).is_err(), "no exam to copy");
        assert!(exam_fraction_like(&own, 5000, &setup).is_err(), "an exam that does not fit");
    }

    /// Bars whose range follows the hour of the day and whose direction is a coin toss: the model must learn the
    /// range (band and high/low) and leave the close's middle guess at no brain.
    #[test]
    fn a_daily_volatility_rhythm_is_learnt_and_direction_is_not_invented() {
        let mut rng = gbdt_rng(11);
        let n = 30_000;
        let mut price = 2000.0;
        let mut rows = Vec::with_capacity(n);
        for i in 0..n {
            let t = 1_700_000_000.0 + 300.0 * i as f64;
            let hour = (t.rem_euclid(86400.0) / 3600.0) as usize;
            let vol = if (7..16).contains(&hour) { 3.0 } else { 0.8 };
            let open = price;
            let step = |r: &mut gbdt::Rng| (r_unit(r) * 2.0 - 1.0) * vol;
            let close = open + step(&mut rng);
            let high = open.max(close) + r_unit(&mut rng) * vol;
            let low = open.min(close) - r_unit(&mut rng) * vol;
            rows.push([t, open, high, low, close, 100.0]);
            price = close;
        }
        let bars = Bars::from_rows(&rows);
        let setup = Setup { folds: 1, ..Setup::default() };
        let model = fit(&bars, &setup).expect("fit");
        let band = model.exam["band_score"].as_f64().unwrap_or(1.0);
        assert!(band < 0.95, "the band must learn the rhythm: {band}");
        assert!(model.exam["score"].as_f64().unwrap_or(9.0) < 1.0);
        assert_eq!(model.walk_forward.len(), 2);
        let again = exam_on(&model, &bars, &model.stats).expect("score");
        assert_eq!(again["loss"], model.exam["loss"], "a saved model scored again sits the same exam");
        let back: Model = serde_json::from_str(&serde_json::to_string(&model).expect("save")).expect("load");
        let x = features::features(&bars, &back.profile, &back.vprofile);
        assert_eq!(back.predict(&x[n - 1]), model.predict(&x[n - 1]), "a saved model forecasts the same");

        let (all, report) = out_of_fold(&model, &bars, &setup, 2).expect("out of fold");
        let (_, val_start, train_end) = split(n, setup.ctx, setup.val_fraction).expect("split");
        assert_eq!(all.len(), n);
        assert_eq!(all[val_start], model.predict(&x[val_start]), "a bar the model never saw keeps its guess");
        assert!((WARMUP..train_end).any(|r| all[r] != model.predict(&x[r])), "trained bars get other trees' guesses");
        let held = report["out_of_fold"]["band_score"].as_f64().unwrap_or(9.0);
        assert!(held < 0.95, "the rhythm holds on bars the trees never saw: {held}");
        assert!(report["in_sample"]["loss"].as_f64().is_some());
        let fewer = Bars::from_rows(&rows[..n - 10]);
        assert!(out_of_fold(&model, &fewer, &setup, 2).is_err(), "a store without the model's bars is refused");
    }

    #[test]
    fn an_average_of_fits_predicts_the_mean_of_their_guesses() {
        let leaf =
            |v: f64| vec![gbdt::Node(0, 0.5, 1, 2, 0.0), gbdt::Node(-1, 0.0, 0, 0, v), gbdt::Node(-1, 0.0, 0, 0, -v)];
        let a = Booster { init: 1.0, trees: vec![leaf(0.4), leaf(0.2)] };
        let b = Booster { init: 3.0, trees: vec![leaf(-1.0)] };
        let both = average(&[a.clone(), b.clone()]);
        for x0 in [0.0f32, 1.0] {
            let mut x = [0f32; N_FEATURES];
            x[0] = x0;
            assert!((both.predict(&x) - (a.predict(&x) + b.predict(&x)) / 2.0).abs() < 1e-12);
        }
    }

    #[test]
    fn the_two_sizes_are_known_by_name() {
        let big = Setup::profile("besar").expect("besar");
        assert!(big.bags > 1 && big.params.depth > Setup::default().params.depth && big.params.features == N_FEATURES);
        assert_eq!(Setup::profile("cepat").map(|s| s.params.features), Some(features::N_BASE));
        assert!(Setup::profile("raksasa").is_none());
    }

    fn gbdt_rng(seed: u64) -> gbdt::Rng {
        gbdt::Rng::new(seed)
    }

    fn r_unit(r: &mut gbdt::Rng) -> f64 {
        r.unit_pub()
    }
}
