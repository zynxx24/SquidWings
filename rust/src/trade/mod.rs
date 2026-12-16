//! A trading learner: from the memory's rows (what was known at each bar close, and what each of the 24 plans then did) to a model
//! that says which plan to take, judged by the money it makes on dates it never trained on (addons/trading/quant/rust_trader.py).
//!
//! `fit` searches a small grid of settings on walk-forward folds (train before a date, trade the weeks after it), keeps the setting
//! whose pooled trades are worth the most at their lower confidence bound, sits the exam (the newest 15% of the rows, never shown to
//! a fold) once, and then trains the live model on every row. `refit` trains the same setting again on newer rows without a search.
//! `score` trades a saved model over the rows that came after its training: the forward test that grows by itself while the EA streams.
//!
//! A search that never stops asks `fit` for more each time: `--explore N` adds N settings drawn at random (the same ones for one `--seed`),
//! and `--incumbent model.json` makes the setting that is trading compete on the same folds, so it stays unless a rival clearly beats it
//! (`walk::settle`).
//!
//! Two heads read the rows: one says what each plan earns, the other how likely it is to pay at all (calibrated on rows it did not
//! train on, calib.rs). The ratio the owner asked for, 10 trades with at most 3 lost, is asked of the calls (`pmin`, the chance a
//! call must have) and measured on the walk-forward dates and on the exam, never assumed: a model that cannot keep it says so.
//!
//! Files in the data folder (little-endian): `meta.json`, `x.f32` (rows x features), `res.f32` (rows x plans, the result of each
//! plan in ATR after the spread), `times.f64` (when each row was decided), `atr.f32` (the ATR in price units, for dollars).

pub mod calib;
pub mod ev;
pub mod follow;
pub mod stats;
pub mod walk;

use std::path::Path;
use std::process::ExitCode;
use std::time::Instant;

use calib::Calibrator;
use ev::Booster;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use walk::{Config, Data};

use crate::candle::when;

/// Bump when a saved model of the previous design can no longer be read.
pub const ARCH: u32 = 2;
const MAX_TRADES_LISTED: usize = 120;
const CURVE_POINTS: usize = 240;

#[derive(Serialize, Deserialize)]
pub struct Model {
    pub arch: u32,
    pub features: usize,
    pub plans: usize,
    pub hold: usize,
    pub names: Vec<String>,
    pub plan_names: Vec<String>,
    pub caution: f64,
    /// The edge (ATR) a call must clear, picked on the stretch before the exam.
    pub threshold: f64,
    /// False: nothing paid on that stretch, so the model keeps out.
    pub trade: bool,
    pub confirmed: bool,
    pub config: Config,
    pub bags: Vec<Booster>,
    /// The win head (how likely each plan is to pay) and what its numbers mean as chances.
    #[serde(default)]
    pub win_bags: Vec<Booster>,
    #[serde(default)]
    pub calibrator: Calibrator,
    /// The share of calls that had to pay when the search chose this model (0: no ratio was asked).
    #[serde(default)]
    pub ratio: f64,
    #[serde(default)]
    pub importance: Vec<f64>,
    #[serde(default)]
    pub trained: Value,
    #[serde(default)]
    pub report: Value,
}

impl Model {
    /// The two heads and the calibration, as the walk-forward reads them.
    pub fn heads(&self) -> walk::Heads<'_> {
        walk::Heads { ev: &self.bags, win: &self.win_bags, cal: &self.calibrator, caution: self.caution }
    }
}

// ── reading the memory ───────────────────────────────────────────────────────
fn read_bytes(path: &Path, size: usize, count: usize) -> Result<Vec<u8>, String> {
    let bytes = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
    if bytes.len() != size * count {
        return Err(format!("{}: {} byte, seharusnya {}", path.display(), bytes.len(), size * count));
    }
    Ok(bytes)
}

fn read_f32(path: &Path, count: usize) -> Result<Vec<f32>, String> {
    let v = read_bytes(path, 4, count)?;
    Ok(v.chunks_exact(4)
        .map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]))
        .map(|v| if v.is_finite() { v } else { 0.0 })
        .collect())
}

fn read_f64(path: &Path, count: usize) -> Result<Vec<f64>, String> {
    let v = read_bytes(path, 8, count)?;
    Ok(v.chunks_exact(8).map(|c| f64::from_le_bytes([c[0], c[1], c[2], c[3], c[4], c[5], c[6], c[7]])).collect())
}

fn field(meta: &Value, key: &str) -> Result<usize, String> {
    meta[key].as_u64().map(|v| v as usize).ok_or_else(|| format!("meta.json: {key} hilang"))
}

fn strings(meta: &Value, key: &str) -> Vec<String> {
    meta[key].as_array().map(|a| a.iter().map(|v| v.as_str().unwrap_or("").to_string()).collect()).unwrap_or_default()
}

pub fn load_data(dir: &Path) -> Result<Data, String> {
    let text = std::fs::read_to_string(dir.join("meta.json"))
        .map_err(|e| format!("{}: {e}", dir.join("meta.json").display()))?;
    let meta: Value = serde_json::from_str(&text).map_err(|e| format!("meta.json rusak: {e}"))?;
    let (n, f, p, hold) =
        (field(&meta, "rows")?, field(&meta, "features")?, field(&meta, "plans")?, field(&meta, "hold")?);
    if n < 100 || f == 0 || p == 0 || hold == 0 {
        return Err(format!(
            "memori terlalu kecil atau salah bentuk: {n} baris, {f} ukuran, {p} rencana, tahan {hold}"
        ));
    }
    let variants: Vec<(String, Vec<bool>)> = meta["variants"]
        .as_array()
        .map(|a| {
            a.iter()
                .map(|v| {
                    let allowed = v["allowed"]
                        .as_array()
                        .map(|m| m.iter().map(|b| b.as_u64().unwrap_or(0) > 0).collect())
                        .unwrap_or_default();
                    (v["label"].as_str().unwrap_or("").to_string(), allowed)
                })
                .collect()
        })
        .unwrap_or_default();
    if variants.is_empty() || variants.iter().any(|(_, allowed): &(String, Vec<bool>)| allowed.len() != f) {
        return Err("meta.json: variants harus ada dan sepanjang jumlah ukuran".into());
    }
    let names = strings(&meta, "names");
    let plan_names = strings(&meta, "plan_names");
    if names.len() != f || plan_names.len() != p {
        return Err("meta.json: names atau plan_names tidak sesuai".into());
    }
    if p > ev::MAX_PLANS {
        return Err(format!("meta.json: {p} rencana, paling banyak {}", ev::MAX_PLANS));
    }
    let (ref_buy, ref_sell) = (field(&meta, "ref_buy")?, field(&meta, "ref_sell")?);
    if ref_buy >= p || ref_sell >= p {
        return Err("meta.json: ref_buy atau ref_sell di luar rencana".into());
    }
    let res = read_f32(&dir.join("res.f32"), n * p)?;
    Ok(Data {
        n,
        f,
        p,
        hold,
        x: read_f32(&dir.join("x.f32"), n * f)?,
        win: walk::wins_of(&res),
        res,
        times: read_f64(&dir.join("times.f64"), n)?,
        atr: read_f32(&dir.join("atr.f32"), n)?,
        variants,
        names,
        plan_names,
        ref_buy,
        ref_sell,
        usd_per_unit: meta["usd_per_unit"].as_f64().filter(|v| v.is_finite() && *v > 0.0).unwrap_or(1.0),
    })
}

// ── the model on disk ────────────────────────────────────────────────────────
pub fn load(path: &Path) -> Result<Model, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let model: Model = serde_json::from_str(&text).map_err(|e| format!("model trade rusak: {e}"))?;
    if model.arch != ARCH {
        return Err(format!("model trade desain lama ({}), latih ulang", model.arch));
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

// ── learning ─────────────────────────────────────────────────────────────────
pub struct Options {
    pub folds: usize,
    pub seed: u64,
    /// Fits averaged per setting while searching, and for the model that trades live.
    pub search_bags: usize,
    pub final_bags: usize,
    /// The share of calls that should pay (0.7: 10 trades, at most 3 lost); 0 asks no ratio.
    pub ratio: f64,
    /// Settings drawn at random in addition to the grid, and the seed of the draw. The draw has a seed of its own: the fits and
    /// the exam keep `seed`, so a setting gives the same exam on the same rows whichever round asks, and trying other seeds
    /// is not a way to re-roll the exam.
    pub explore: usize,
    pub explore_seed: u64,
    /// The setting that is trading now: it competes with the others and is kept unless one clearly beats it.
    pub incumbent: Option<Config>,
}

impl Default for Options {
    fn default() -> Options {
        Options {
            folds: walk::DEFAULT_FOLDS,
            seed: 1,
            search_bags: 2,
            final_bags: 4,
            ratio: walk::DEFAULT_RATIO,
            explore: 0,
            explore_seed: 1,
            incumbent: None,
        }
    }
}

fn rounded(v: f64, digits: i32) -> f64 {
    stats::round(v, digits)
}

/// The model's trades as a short list and an equity curve in R (at most `CURVE_POINTS` points).
fn trades_json(data: &Data, trades: &[stats::Trade]) -> (Value, Value) {
    let listed: Vec<Value> = trades
        .iter()
        .rev()
        .take(MAX_TRADES_LISTED)
        .map(|t| {
            json!({"time": when(data.times[t.row]), "plan": data.plan(t.plan), "r": rounded(t.r, 3),
                   "usd": rounded(t.r * data.atr[t.row] as f64 * data.usd_per_unit, 2)})
        })
        .collect();
    let mut total = 0.0;
    let points: Vec<(f64, f64)> = trades
        .iter()
        .map(|t| {
            total += t.r;
            (data.times[t.row], total)
        })
        .collect();
    let step = points.len().div_ceil(CURVE_POINTS).max(1);
    let curve: Vec<Value> = points
        .iter()
        .enumerate()
        .filter(|(i, _)| i % step == 0 || *i + 1 == points.len())
        .map(|(_, (t, r))| json!([t, rounded(*r, 3)]))
        .collect();
    (json!(listed), json!(curve))
}

fn exam_json(data: &Data, fold: &walk::Fold, seed: u64) -> Value {
    let (from, to, p) = (fold.start, fold.end, data.p);
    let random = stats::random_avg(from, to, data.hold, &data.res, p, 60, seed);
    let (listed, curve) = trades_json(data, &fold.trades);
    json!({"rows": to - from, "from": when(data.times[from]), "to": when(data.times[to - 1]),
           "from_ts": data.times[from], "to_ts": data.times[to - 1],
           "stats": stats::stats_json(&fold.stats), "threshold": walk::threshold_json(&fold.threshold),
           "static": {"plan": data.plan(fold.static_plan), "sum_r": rounded(fold.static_sum_r, 3)},
           "always_buy_sum_r": rounded(fold.buy_sum_r, 3), "always_sell_sum_r": rounded(fold.sell_sum_r, 3),
           "random_avg_r": rounded(random, 4), "random_sum_r": rounded(random * fold.stats.trades as f64, 3),
           "calibration": fold.reliability, "trades": listed, "curve": curve})
}

fn importance_json(data: &Data, gain: &[f64]) -> Value {
    let total: f64 = gain.iter().sum();
    let mut order: Vec<usize> = (0..gain.len()).collect();
    order.sort_by(|&a, &b| gain[b].total_cmp(&gain[a]));
    json!(
        order
            .iter()
            .take(12)
            .filter(|&&i| gain[i] > 0.0)
            .map(|&i| json!({"name": data.names[i], "share": rounded(gain[i] / total.max(1e-12), 4)}))
            .collect::<Vec<_>>()
    )
}

fn model_of(
    data: &Data,
    cfg: &Config,
    trained: walk::Trained,
    threshold: &stats::Threshold,
    ratio: f64,
    started: &Instant,
    report: Value,
) -> Model {
    Model {
        arch: ARCH,
        features: data.f,
        plans: data.p,
        hold: data.hold,
        names: data.names.clone(),
        plan_names: data.plan_names.clone(),
        caution: cfg.caution,
        threshold: threshold.value,
        trade: threshold.trade,
        confirmed: threshold.confirmed,
        config: cfg.clone(),
        bags: trained.bags,
        win_bags: trained.win_bags,
        calibrator: trained.cal,
        ratio,
        importance: trained.gain,
        trained: json!({"rows": data.n, "first": when(data.times[0]), "last": when(data.times[data.n - 1]),
                        "last_time": data.times[data.n - 1], "seconds": rounded(started.elapsed().as_secs_f64(), 2),
                        "features": data.f, "plans": data.p}),
        report,
    }
}

/// The label of a setting without the " pNN" the search adds for the chance a call must have.
fn base_label(label: &str) -> String {
    match label.rsplit_once(" p") {
        Some((head, tail)) if !tail.is_empty() && tail.bytes().all(|b| b.is_ascii_digit()) => head.to_string(),
        _ => label.to_string(),
    }
}

/// What became of the setting that was trading: whether this search found it, how it scored, and whether it stayed.
fn incumbent_json(
    found: &[walk::Candidate],
    held: Option<&Config>,
    at: Option<usize>,
    champ: usize,
    plain: usize,
) -> Value {
    let score = |c: &walk::Candidate| if c.score.is_finite() { json!(rounded(c.score, 3)) } else { Value::Null };
    match (held, at) {
        (Some(_), Some(i)) => {
            json!({"label": found[i].cfg.label, "found": true, "kept": i == champ, "eligible": found[i].eligible,
                                    "score": score(&found[i]), "leader": found[plain].cfg.label, "leader_score": score(&found[plain])})
        }
        (Some(c), None) => json!({"label": c.label, "found": false}),
        _ => Value::Null,
    }
}

/// The whole procedure: search, exam, and the model that trades live. Returns the model and its report.
pub fn learn(data: &Data, opts: &Options) -> Result<(Model, Value), String> {
    let started = Instant::now();
    let n = data.n;
    let exam_start = (n as f64 * (1.0 - walk::EXAM_SHARE)) as usize;
    let window = walk::window_for(exam_start);
    let starts = walk::fold_starts(exam_start, data.hold, exam_start, opts.folds, window);
    if starts.is_empty() {
        return Err(format!(
            "terlalu sedikit baris ({n}) untuk uji mundur: perlu sekitar {}",
            (walk::MIN_TRAIN_ROWS as f64 / walk::FIRST_SHARE / 0.85) as usize
        ));
    }
    let variants = data.variants.len();
    let mut configs = walk::grid(variants, opts.search_bags);
    let drawn = if opts.explore > 0 {
        walk::explore(variants, opts.search_bags, opts.explore, opts.explore_seed, &configs)
    } else {
        Vec::new()
    };
    configs.extend(drawn.iter().cloned());
    let mut pmins = walk::pmin_grid(opts.ratio);
    // the setting that is trading competes on the same folds, at the chance it was chosen for
    let incumbent = opts.incumbent.as_ref().filter(|c| c.variant < variants).map(|c| Config {
        label: base_label(&c.label),
        bags: opts.search_bags,
        ..c.clone()
    });
    if let Some(held) = &incumbent {
        let plain = Config { pmin: 0.0, ..held.clone() };
        if !configs.iter().any(|c| walk::same_setting(c, &plain)) {
            configs.push(plain);
        }
        if !pmins.iter().any(|p| (p - held.pmin).abs() < 1e-9) {
            pmins.push(held.pmin);
        }
    }
    eprintln!(
        "[trade] cari: {} setelan ({} acak) di {} lipatan, ujian dari baris {exam_start} dari {n}",
        configs.len(),
        drawn.len(),
        starts.len()
    );
    let found = walk::search(data, &configs, &starts, window, opts.seed, &pmins, opts.ratio);
    let plain_champ = walk::champion(&found, opts.ratio);
    let held_at = incumbent.as_ref().and_then(|held| found.iter().position(|c| walk::same_setting(&c.cfg, held)));
    let champ = walk::settle(&found, opts.ratio, plain_champ, held_at, walk::KEEP_MARGIN);
    let cfg = found[champ].cfg.clone();
    eprintln!("[trade] juara: {}; ujian", cfg.label);
    let (mut sat, exam_fit) = walk::run_fold(data, &cfg, exam_start, n, opts.seed ^ 0xE4A1, &[cfg.pmin], opts.ratio)?;
    let exam = sat.remove(0);
    let live = Config { bags: opts.final_bags.max(1), ..cfg.clone() };
    let rounds = walk::median(&exam.rounds);
    let trained = walk::Trained {
        cal: exam_fit.cal,
        ..walk::final_fit(data, &live, rounds, walk::median(&exam.win_rounds), opts.seed ^ 0xF1_7A)
    };
    let mut shown: Vec<usize> = (0..found.len()).collect();
    if opts.explore > 0 && shown.len() > walk::BOARD_KEEP {
        // a wide search lists the chosen setting, the one that was trading, and the best of the rest (a plain one lists all)
        let score = |i: usize| if found[i].score.is_finite() { found[i].score } else { f64::NEG_INFINITY };
        shown.sort_by(|&a, &b| score(b).total_cmp(&score(a)).then(a.cmp(&b)));
        shown.truncate(walk::BOARD_KEEP);
        for must in [Some(champ), held_at].into_iter().flatten() {
            if !shown.contains(&must) {
                shown.pop();
                shown.push(must);
            }
        }
        shown.sort_unstable();
    }
    let board: Vec<Value> = shown
        .iter()
        .map(|&i| (i, &found[i]))
        .map(|(i, c)| {
            json!({"label": c.cfg.label, "columns": data.variants[c.cfg.variant.min(data.variants.len() - 1)].0, "recency": c.cfg.recency,
                   "depth": c.cfg.depth, "pmin": c.cfg.pmin, "chosen": i == champ, "eligible": c.eligible, "folds": c.folds.len(),
                   "profitable_folds": c.profitable_folds, "score": if c.score.is_finite() { json!(rounded(c.score, 3)) } else { Value::Null },
                   "stats": stats::stats_json(&c.pooled), "errors": c.errors})
        })
        .collect();
    let best = &found[champ];
    let report = json!({
        "ok": true, "rows": n, "features": data.f, "plans": data.p, "hold": data.hold,
        "first": when(data.times[0]), "last": when(data.times[n - 1]), "exam_from": when(data.times[exam_start]),
        "config": cfg, "fit_rounds": rounds, "win_rounds": walk::median(&exam.win_rounds), "bags": live.bags, "constant": rounds == 0,
        "ratio": {"asked": opts.ratio, "block": stats::BLOCK, "max_losses": stats::BLOCK_MAX_LOSSES, "pmin": cfg.pmin,
                  "pmins_tried": pmins},
        "search": {"folds": starts.len(), "window": window, "configs_tried": configs.len(), "tries": found.len(), "board": board},
        "explore": {"asked": opts.explore, "added": drawn.len(), "seed": opts.explore_seed},
        "incumbent": incumbent_json(&found, incumbent.as_ref(), held_at, champ, plain_champ),
        "walk_forward": {"folds": best.folds.iter().map(|f| walk::fold_json(data, f)).collect::<Vec<_>>(),
                         "pooled": stats::stats_json(&best.pooled), "profitable_folds": best.profitable_folds,
                         "static_sum_r": rounded(best.folds.iter().map(|f| f.static_sum_r).sum(), 3),
                         "always_buy_sum_r": rounded(best.folds.iter().map(|f| f.buy_sum_r).sum(), 3),
                         "always_sell_sum_r": rounded(best.folds.iter().map(|f| f.sell_sum_r).sum(), 3)},
        "exam": exam_json(data, &exam, opts.seed),
        "top_features": importance_json(data, &trained.gain),
        "seconds": rounded(started.elapsed().as_secs_f64(), 2),
    });
    let model = model_of(data, &live, trained, &exam.threshold, opts.ratio, &started, report.clone());
    Ok((model, report))
}

/// The same setting trained again on newer rows, without a search: the trees stop early on the newest stretch (which also picks the
/// bar to clear), then the live model is trained on every row for as many rounds.
pub fn refit(data: &Data, cfg: &Config, opts: &Options) -> Result<(Model, Value), String> {
    let started = Instant::now();
    let (mut sat, fit) = walk::run_fold(data, cfg, data.n, data.n, opts.seed, &[cfg.pmin], opts.ratio)?;
    let fold = sat.remove(0);
    let live = Config { bags: opts.final_bags.max(1), ..cfg.clone() };
    let rounds = walk::median(&fold.rounds);
    let trained = walk::Trained {
        cal: fit.cal,
        ..walk::final_fit(data, &live, rounds, walk::median(&fold.win_rounds), opts.seed ^ 0xF1_7A)
    };
    let report = json!({
        "ok": true, "refit": true, "rows": data.n, "first": when(data.times[0]), "last": when(data.times[data.n - 1]),
        "config": cfg, "fit_rounds": rounds, "win_rounds": walk::median(&fold.win_rounds), "bags": live.bags, "constant": rounds == 0,
        "ratio": {"asked": opts.ratio, "block": stats::BLOCK, "max_losses": stats::BLOCK_MAX_LOSSES, "pmin": cfg.pmin},
        "validation": {"rows": fold.val_rows, "threshold": walk::threshold_json(&fold.threshold)},
        "top_features": importance_json(data, &trained.gain), "seconds": rounded(started.elapsed().as_secs_f64(), 2),
    });
    let model = model_of(data, &live, trained, &fold.threshold, opts.ratio, &started, report.clone());
    Ok((model, report))
}

/// A saved model traded over the rows decided after `after`: what it earned on a stretch it has not trained on.
pub fn score(model: &Model, data: &Data, after: f64) -> Result<Value, String> {
    if model.features != data.f || model.plans != data.p || model.names != data.names {
        return Err("ukuran memori berubah sejak model ini dilatih: latih ulang".into());
    }
    let first = data.times.partition_point(|&t| t <= after);
    if first >= data.n {
        return Ok(json!({"rows": 0, "trade": model.trade, "stats": stats::stats_json(&stats::Stats::default())}));
    }
    let window = model.heads().rows(&data.x, data.f, data.p, first, data.n);
    let calls: Vec<Option<walk::Call>> = window.iter().map(|view| view.pick(model.config.pmin)).collect();
    let mut trades = if model.trade {
        stats::replay(
            first,
            data.n,
            data.hold,
            |i| calls[i - first].filter(|c| c.edge > model.threshold).map(|c| c.plan),
            &data.res,
            data.p,
        )
    } else {
        Vec::new()
    };
    for t in &mut trades {
        t.p = calls[t.row - first].map_or(0.0, |c| c.typical);
    }
    let summary = stats::summarise(&trades, &data.atr, data.usd_per_unit);
    let calibration = if model.win_bags.is_empty() {
        Value::Null
    } else {
        let said: Vec<f64> = window.iter().flat_map(|v| v.typical.iter().copied()).collect();
        let (ece, bins) = calib::reliability(&said, &data.win[first * data.p..data.n * data.p]);
        json!({"rows": data.n - first, "ece": rounded(ece, 4), "bins": bins})
    };
    let always =
        |plan: usize| stats::always(plan, first, data.n, data.hold, &data.res, data.p).iter().map(|t| t.r).sum::<f64>();
    let random = stats::random_avg(first, data.n, data.hold, &data.res, data.p, 60, 5);
    let (listed, curve) = trades_json(data, &trades);
    Ok(
        json!({"rows": data.n - first, "from": when(data.times[first]), "to": when(data.times[data.n - 1]), "trade": model.trade,
              "threshold": model.threshold, "stats": stats::stats_json(&summary),
              "always_buy_sum_r": rounded(always(data.ref_buy), 3), "always_sell_sum_r": rounded(always(data.ref_sell), 3),
              "random_avg_r": rounded(random, 4), "random_sum_r": rounded(random * summary.trades as f64, 3),
              "pmin": model.config.pmin, "calibration": calibration, "trades": listed, "curve": curve}),
    )
}

/// What the model says about each of `x`'s rows (`features` numbers each).
pub fn predict(model: &Model, x: &[f32]) -> Result<Value, String> {
    if model.features == 0 || !x.len().is_multiple_of(model.features) || x.is_empty() {
        return Err(format!("{} angka bukan kelipatan {} ukuran", x.len(), model.features));
    }
    let heads = model.heads();
    let round_all = |v: &[f64]| v.iter().map(|x| rounded(*x, 4)).collect::<Vec<_>>();
    let rows: Vec<Value> = x
        .chunks_exact(model.features)
        .map(|row| {
            let view = heads.row(row, model.plans);
            let call = view.pick(model.config.pmin);
            let shown = call.map_or_else(|| view.best(), |c| c.plan);
            json!({"ev": round_all(&view.ev), "spread": round_all(&view.spread), "p_win": round_all(&view.typical),
                   "p_low": round_all(&view.chance), "best": shown, "edge": rounded(view.edge[shown], 4),
                   "p": rounded(view.typical[shown], 4), "eligible": call.is_some(),
                   "take": model.trade && call.is_some_and(|c| c.edge > model.threshold)})
        })
        .collect();
    Ok(
        json!({"plans": model.plan_names, "threshold": model.threshold, "trade": model.trade, "confirmed": model.confirmed,
              "caution": model.caution, "pmin": model.config.pmin, "ratio": model.ratio, "rows": rows}),
    )
}

// ── the command line ─────────────────────────────────────────────────────────
fn flag<T: std::str::FromStr>(args: &[String], name: &str) -> Option<T> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).and_then(|v| v.parse().ok())
}

fn options(args: &[String]) -> Options {
    let base = Options::default();
    Options {
        folds: flag(args, "--folds").unwrap_or(base.folds),
        seed: flag(args, "--seed").unwrap_or(base.seed),
        search_bags: flag(args, "--search-bags").unwrap_or(base.search_bags),
        final_bags: flag(args, "--bags").unwrap_or(base.final_bags),
        ratio: flag::<f64>(args, "--ratio").filter(|r| (0.0..1.0).contains(r)).unwrap_or(base.ratio),
        explore: flag::<usize>(args, "--explore").unwrap_or(0).min(walk::MAX_EXPLORE),
        explore_seed: flag(args, "--explore-seed").unwrap_or(base.explore_seed),
        incumbent: None,
    }
}

/// The setting in a saved model (or a file holding just a setting) and the ratio that model was chosen for.
fn config_of(path: &str) -> Result<(Config, Option<f64>), String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))?;
    let value: Value = serde_json::from_str(&text).map_err(|e| format!("{path}: {e}"))?;
    let ratio = value.get("ratio").and_then(Value::as_f64);
    let config = value.get("config").cloned().unwrap_or(value);
    serde_json::from_value(config).map(|c| (c, ratio)).map_err(|e| format!("{path}: setelan salah: {e}"))
}

fn rules(text: &str) -> Result<Value, String> {
    let value: Value = serde_json::from_str(text).map_err(|e| format!("masukan bukan JSON: {e}"))?;
    let numbers = |key: &str| -> Result<Vec<f64>, String> {
        value[key]
            .as_array()
            .ok_or_else(|| format!("{key} hilang"))?
            .iter()
            .map(|v| v.as_f64().ok_or_else(|| format!("{key}: bukan angka")))
            .collect()
    };
    let (best, realised) = (numbers("best")?, numbers("realised")?);
    if best.len() != realised.len() {
        return Err("best dan realised harus sama panjang".into());
    }
    let t = stats::choose_threshold(&best, &realised);
    Ok(
        json!({"floor": stats::lowest_paying(&best, &realised, stats::MIN_THRESHOLD_TRADES), "threshold": t.value, "trade": t.trade,
              "confirmed": t.confirmed, "lower_bound": stats::lower_bound(&realised)}),
    )
}

/// Runs `work` on a pool of `threads` workers (0: one per core), so a niced job can be told to take only a few.
fn run<T: Send>(threads: usize, work: impl FnOnce() -> Result<T, String> + Send) -> Result<T, String> {
    let pool = rayon::ThreadPoolBuilder::new().num_threads(threads).build().map_err(|e| e.to_string())?;
    pool.install(work)
}

pub fn main(args: &[String]) -> ExitCode {
    let threads = flag::<usize>(args, "--threads").unwrap_or(0);
    let result = match args.first().map(String::as_str) {
        Some("fit") if args.len() >= 3 => run(threads, || {
            let data = load_data(Path::new(&args[1]))?;
            let mut opts = options(args);
            // a model that cannot be read must not stop every search after it: the search goes on without it
            opts.incumbent = flag::<String>(args, "--incumbent")
                .and_then(|path| config_of(&path).map_err(|e| eprintln!("[trade] setelan yang berjalan tidak terbaca ({e}); lanjut tanpa itu")).ok())
                .map(|(config, _)| config);
            let (model, report) = learn(&data, &opts)?;
            save(&model, Path::new(&args[2]))?;
            Ok(report)
        }),
        Some("refit") if args.len() >= 4 => run(threads, || {
            let data = load_data(Path::new(&args[1]))?;
            let (config, saved) = config_of(&args[3])?;
            let mut opts = options(args);
            if flag::<f64>(args, "--ratio").is_none() {
                opts.ratio = saved.unwrap_or(opts.ratio);
            }
            let (model, report) = refit(&data, &config, &opts)?;
            save(&model, Path::new(&args[2]))?;
            Ok(report)
        }),
        Some("score") if args.len() >= 3 => run(threads, || {
            let model = load(Path::new(&args[1]))?;
            let data = load_data(Path::new(&args[2]))?;
            let after = flag::<f64>(args, "--after").unwrap_or_else(|| model.trained["last_time"].as_f64().unwrap_or(0.0));
            score(&model, &data, after)
        }),
        Some("predict") if args.len() >= 3 => run(threads, || {
            let model = load(Path::new(&args[1]))?;
            let x = read_f32(Path::new(&args[2]), std::fs::metadata(&args[2]).map_err(|e| format!("{}: {e}", args[2]))?.len() as usize / 4)?;
            predict(&model, &x)
        }),
        Some("rules") => {
            let mut text = String::new();
            std::io::Read::read_to_string(&mut std::io::stdin(), &mut text).map_err(|e| e.to_string()).and_then(|_| rules(&text))
        }
        Some("follow") => {
            let mut text = String::new();
            std::io::Read::read_to_string(&mut std::io::stdin(), &mut text)
                .map_err(|e| e.to_string())
                .and_then(|_| follow::follow_all(&text))
        }
        _ => Err("pakai: squidwings trade fit <folder> <model.json> [--folds N] [--seed N] [--bags N] [--ratio 0.7] [--explore N] [--explore-seed N] [--incumbent model.json] [--threads N] | \
                  squidwings trade refit <folder> <model.json> <setelan.json> [--seed N] [--bags N] [--ratio 0.7] [--threads N] | \
                  squidwings trade score <model.json> <folder> [--after DETIK] | squidwings trade predict <model.json> <baris.f32> | \
                  squidwings trade rules (JSON best dan realised di stdin) | \
                  squidwings trade follow (JSON bar_s, trades, bars di stdin)"
            .into()),
    };
    match result {
        Ok(value) => {
            println!("{value}");
            ExitCode::SUCCESS
        }
        Err(err) => {
            eprintln!("{err}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use walk::tests::planted;

    fn quick() -> Options {
        Options { folds: 5, seed: 3, search_bags: 2, final_bags: 3, ratio: 0.7, ..Options::default() }
    }

    #[test]
    fn learning_a_planted_edge_makes_money_on_the_exam_and_the_saved_model_says_the_same() {
        let data = planted(6000, 6, 4, 0.6, 21);
        let (model, report) = learn(&data, &quick()).expect("learn");
        let exam = &report["exam"]["stats"];
        assert!(exam["trades"].as_u64().unwrap_or(0) >= 30, "{exam}");
        assert!(exam["avg_r"].as_f64().unwrap_or(0.0) > 0.3 && exam["t_stat"].as_f64().unwrap_or(0.0) > 3.0, "{exam}");
        assert!(
            report["exam"]["stats"]["sum_r"].as_f64().unwrap_or(0.0)
                > report["exam"]["static"]["sum_r"].as_f64().unwrap_or(9.0)
        );
        assert!(report["exam"]["random_avg_r"].as_f64().unwrap_or(1.0).abs() < 0.1);
        let tries = walk::grid(1, 2).len() * walk::pmin_grid(0.7).len();
        assert_eq!(
            report["search"]["board"].as_array().map(Vec::len),
            Some(tries),
            "every setting at every chance asked"
        );
        assert!(report["walk_forward"]["profitable_folds"].as_u64().unwrap_or(0) >= 4, "{}", report["walk_forward"]);
        // the ratio: asked, kept on the exam, and the model's own chances matched what happened there
        assert_eq!(report["ratio"]["asked"], 0.7);
        let (won, said) = (exam["win_rate"].as_f64().unwrap_or(0.0), exam["p_mean"].as_f64().unwrap_or(0.0));
        assert!(
            won >= 0.68 && (won - said).abs() < 0.12,
            "the exam kept the ratio and the model knew it: won {won}, said {said}"
        );
        assert!(
            exam["blocks10"].as_u64().unwrap_or(0) >= 2 && exam["blocks10_ok"].as_u64().unwrap_or(0) >= 1,
            "{exam}"
        );
        assert!(
            report["exam"]["calibration"]["ece"].as_f64().unwrap_or(1.0) < 0.08,
            "{}",
            report["exam"]["calibration"]
        );
        assert_eq!(report["top_features"][0]["name"], "x0", "the trees lean on the column that decides");
        // the saved model reads like the model: JSON in, JSON out, the same answer
        let back: Model = serde_json::from_str(&serde_json::to_string(&model).expect("save")).expect("load");
        let up = [0.7f32, 0.0, 0.0, 0.0, 0.0, 0.0];
        let down = [-0.7f32, 0.0, 0.0, 0.0, 0.0, 0.0];
        let a = model.heads().row(&up, 3).ev;
        let b = back.heads().row(&up, 3).ev;
        assert_eq!(a, b);
        assert!(a[0] > 0.2 && a[2] < -0.2, "above 0 plan a pays: {a:?}");
        assert_eq!(model.heads().row(&up, 3).typical, back.heads().row(&up, 3).typical, "the chances survive the file");
        let said = predict(&back, &[up, down].concat()).expect("predict");
        assert_eq!(said["rows"][0]["best"], 0);
        assert_eq!(said["rows"][1]["best"], 2);
        assert_eq!(said["rows"][0]["take"], true, "{said}");
        assert!(said["rows"][0]["p"].as_f64().unwrap_or(0.0) > 0.6 && said["rows"][0]["eligible"] == true, "{said}");
        assert_eq!(said["rows"][0]["p_win"].as_array().map(Vec::len), Some(3));
        assert!(predict(&back, &[0.0; 5]).is_err(), "a row of the wrong width is refused");
    }

    #[test]
    fn a_run_that_asks_no_ratio_tries_each_setting_once_and_takes_any_call_that_pays() {
        let data = planted(5000, 6, 4, 0.6, 21);
        let (model, report) = learn(&data, &Options { ratio: 0.0, ..quick() }).expect("learn");
        assert_eq!(report["search"]["board"].as_array().map(Vec::len), Some(walk::grid(1, 2).len()));
        assert_eq!((model.config.pmin, model.ratio), (0.0, 0.0));
        let said = predict(&model, &[0.7, 0.0, 0.0, 0.0, 0.0, 0.0]).expect("predict");
        assert_eq!(said["rows"][0]["eligible"], true);
    }

    #[test]
    fn a_model_of_the_old_design_is_refused_with_a_reason() {
        let data = planted(4000, 6, 4, 0.6, 30);
        let (model, _) = learn(&data, &quick()).expect("learn");
        let dir = tempfile::tempdir().expect("dir");
        let mut value = serde_json::to_value(&model).expect("json");
        value["arch"] = json!(1);
        for key in ["win_bags", "calibrator", "ratio"] {
            value.as_object_mut().expect("object").remove(key);
        }
        let old = dir.path().join("old.json");
        std::fs::write(&old, value.to_string()).expect("write");
        assert!(load(&old).err().unwrap_or_default().contains("desain lama"));
        let new = dir.path().join("new.json");
        save(&model, &new).expect("save");
        assert!(load(&new).is_ok());
    }

    #[test]
    fn without_an_edge_nothing_is_made_up() {
        let data = planted(6000, 6, 4, 0.0, 33);
        let (_, report) = learn(&data, &quick()).expect("learn");
        let exam = &report["exam"]["stats"];
        let t = exam["t_stat"].as_f64().unwrap_or(0.0);
        assert!(t < 2.0, "noise passed as an edge: {exam}");
    }

    #[test]
    fn a_saved_model_trades_the_rows_after_its_training_and_only_those() {
        let all = planted(6000, 6, 4, 0.6, 5);
        let head = Data {
            n: 4500,
            x: all.x[..4500 * 6].to_vec(),
            res: all.res[..4500 * 3].to_vec(),
            win: all.win[..4500 * 3].to_vec(),
            times: all.times[..4500].to_vec(),
            atr: all.atr[..4500].to_vec(),
            variants: all.variants.clone(),
            names: all.names.clone(),
            plan_names: all.plan_names.clone(),
            ..all
        };
        let (model, _) = learn(&head, &quick()).expect("learn");
        assert_eq!(model.trained["last_time"].as_f64(), Some(head.times[4499]));
        let full = planted(6000, 6, 4, 0.6, 5);
        let forward = score(&model, &full, model.trained["last_time"].as_f64().unwrap_or(0.0)).expect("score");
        assert_eq!(forward["rows"], 1500);
        assert!(forward["stats"]["sum_r"].as_f64().unwrap_or(0.0) > 20.0, "{forward}");
        assert!(forward["trades"].as_array().map_or(0, Vec::len) > 10);
        let none = score(&model, &full, full.times[5999]).expect("score");
        assert_eq!(none["rows"], 0);
        let other = Data { names: vec!["z".into(); 6], ..planted(6000, 6, 4, 0.6, 5) };
        assert!(score(&model, &other, 0.0).is_err(), "other columns: the model cannot read them");
    }

    #[test]
    fn a_refit_trains_the_same_setting_on_newer_rows() {
        let data = planted(5000, 6, 4, 0.6, 14);
        let (model, _) = learn(&data, &quick()).expect("learn");
        let newer = planted(5600, 6, 4, 0.6, 14);
        let (again, report) = refit(&newer, &model.config, &quick()).expect("refit");
        assert_eq!(again.trained["rows"], 5600);
        assert!(report["fit_rounds"].as_u64().unwrap_or(0) > 3 && report["refit"] == true);
        let a = again.heads().row(&[0.7, 0.0, 0.0, 0.0, 0.0, 0.0], 3).ev;
        assert!(a[0] > 0.2, "{a:?}");
    }

    #[test]
    fn the_rules_command_answers_like_neural_py() {
        let best = [0.1, 0.5, 0.9, 1.4, 0.3, 0.7, 1.1, 0.2, 0.6, 0.95, 1.2, 0.4, 0.8, 1.05];
        let realised = [0.2, -0.1, 0.5, 0.9, -0.3, 0.1, 0.6, -0.2, 0.3, 0.4, 0.8, -0.1, 0.2, 0.5];
        let out = rules(&json!({"best": best, "realised": realised}).to_string()).expect("rules");
        let t = stats::choose_threshold(&best, &realised);
        assert_eq!(out["threshold"], t.value);
        assert!(rules("{}").is_err() && rules("nope").is_err());
        assert!(rules(&json!({"best": [1.0], "realised": [1.0, 2.0]}).to_string()).is_err());
    }

    #[test]
    fn a_memory_folder_is_read_back_exactly_and_a_bad_one_is_refused() {
        let data = planted(300, 4, 4, 0.5, 2);
        let dir = tempfile::tempdir().expect("dir");
        let write = |name: &str, bytes: Vec<u8>| std::fs::write(dir.path().join(name), bytes).expect("write");
        write("x.f32", data.x.iter().flat_map(|v| v.to_le_bytes()).collect());
        write("res.f32", data.res.iter().flat_map(|v| v.to_le_bytes()).collect());
        write("times.f64", data.times.iter().flat_map(|v| v.to_le_bytes()).collect());
        write("atr.f32", data.atr.iter().flat_map(|v| v.to_le_bytes()).collect());
        let meta = json!({"rows": 300, "features": 4, "plans": 3, "hold": 4, "names": data.names, "plan_names": data.plan_names,
                          "ref_buy": 0, "ref_sell": 2, "usd_per_unit": 0.5,
                          "variants": [{"label": "semua", "allowed": [1, 1, 1, 1]}, {"label": "dua", "allowed": [1, 1, 0, 0]}]});
        std::fs::write(dir.path().join("meta.json"), meta.to_string()).expect("meta");
        let back = load_data(dir.path()).expect("load");
        assert_eq!((back.n, back.f, back.p, back.hold), (300, 4, 3, 4));
        assert_eq!(back.x, data.x);
        assert_eq!(back.times, data.times);
        assert_eq!(back.usd_per_unit, 0.5);
        assert_eq!(back.variants[1].1, vec![true, true, false, false]);
        write("x.f32", vec![0u8; 8]);
        assert!(load_data(dir.path()).is_err(), "a file of the wrong size");
        std::fs::write(dir.path().join("meta.json"), json!({"rows": 300}).to_string()).expect("meta");
        assert!(load_data(dir.path()).is_err(), "a meta without its fields");
    }

    fn wide_options(first: &Model) -> Options {
        Options { explore: 4, explore_seed: 5, incumbent: Some(first.config.clone()), ..quick() }
    }

    #[test]
    fn a_wider_search_brings_the_setting_that_is_trading_and_says_whether_it_stayed() {
        let data = planted(5000, 6, 4, 0.6, 21);
        let (first, plain) = learn(&data, &quick()).expect("first");
        assert_eq!(plain["incumbent"], Value::Null, "no setting was trading");
        assert_eq!(plain["explore"]["added"], 0);
        assert!(
            plain["exam"]["from_ts"].as_f64() < plain["exam"]["to_ts"].as_f64(),
            "the exam says when it was, in seconds"
        );
        let wide = wide_options(&first);
        let (model, report) = learn(&data, &wide).expect("wide");
        assert_eq!(report["explore"]["added"], 4);
        let tries = (walk::grid(1, 2).len() + 4) * walk::pmin_grid(0.7).len();
        assert_eq!(
            report["search"]["tries"].as_u64(),
            Some(tries as u64),
            "the grid, the drawn settings, every chance asked"
        );
        assert_eq!(report["search"]["board"].as_array().map(Vec::len), Some(tries.min(walk::BOARD_KEEP)));
        assert_eq!(report["incumbent"]["found"], true, "{}", report["incumbent"]);
        assert_eq!(
            report["incumbent"]["label"],
            first.config.label.as_str(),
            "it is the same setting the first search chose"
        );
        assert!(report["incumbent"]["kept"].is_boolean() && report["incumbent"]["score"].is_number());
        let board = report["search"]["board"].as_array().expect("board");
        assert_eq!(board.iter().filter(|c| c["chosen"] == true).count(), 1, "the chosen setting is listed");
        // one seed, one answer
        let (again, repeat) = learn(&data, &wide).expect("again");
        assert_eq!(
            (again.config.label.as_str(), &repeat["exam"]["stats"]),
            (model.config.label.as_str(), &report["exam"]["stats"])
        );
        // another draw looks at other settings, yet the exam of a setting both draws chose is the same one
        let (other, elsewhere) =
            learn(&data, &Options { explore_seed: 6, ..wide_options(&first) }).expect("other draw");
        if other.config.label == model.config.label {
            assert_eq!(
                elsewhere["exam"]["stats"], report["exam"]["stats"],
                "the same setting on the same rows, the same exam"
            );
        }
        // a setting that is gone from the columns, or a model that cannot be read, never stops the search
        let gone = Options { incumbent: Some(Config { variant: 9, ..first.config.clone() }), ..quick() };
        let (_, report) = learn(&data, &gone).expect("a setting for columns that are not there");
        assert_eq!(report["incumbent"], Value::Null);
    }

    #[test]
    fn the_command_line_asks_for_more_settings_but_never_too_many() {
        let args = |list: &[&str]| list.iter().map(|a| (*a).to_string()).collect::<Vec<_>>();
        assert_eq!(options(&args(&["fit", "a", "b"])).explore, 0);
        assert_eq!(options(&args(&["fit", "a", "b", "--explore", "12"])).explore, 12);
        assert_eq!(options(&args(&["fit", "a", "b", "--explore", "99999"])).explore, walk::MAX_EXPLORE);
        assert_eq!(options(&args(&["fit", "a", "b", "--explore", "x"])).explore, 0);
        assert_eq!(options(&args(&["fit", "a", "b", "--explore-seed", "9", "--seed", "4"])).explore_seed, 9);
        assert_eq!(
            options(&args(&["fit", "a", "b", "--seed", "4"])).explore_seed,
            1,
            "the draw does not follow the fits' seed"
        );
        assert_eq!(base_label("d3 baru v1 p70"), "d3 baru v1");
        assert_eq!(base_label("d3 baru v1"), "d3 baru v1");
        assert_eq!(base_label("x d4 e5 h250 l50 n160 c0.5 v1 p65"), "x d4 e5 h250 l50 n160 c0.5 v1");
        assert_eq!(base_label("kopi p"), "kopi p", "a label that only looks like it ends in a chance is left alone");
    }
}
