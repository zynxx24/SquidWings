//! Trading a model's calls over rows the way a live run would (one position at a time), and the numbers that judge it.
//!
//! `replay`, `lower_bound`, `lowest_paying` and `choose_threshold` are addons/trading/quant/replay.py and neural.py ported
//! exactly, so a trial here and a trial of the numpy brain are read the same way (tests pin the Python answers).

use serde_json::{Value, json};

use super::ev::Rng;

/// The edges (in ATR) a call may be asked to clear.
pub const THRESHOLDS: [f64; 14] = [0.08, 0.12, 0.15, 0.2, 0.25, 0.32, 0.4, 0.5, 0.6, 0.8, 1.0, 1.3, 1.7, 2.2];
pub const LCB_Z: f64 = 1.0;
pub const MIN_THRESHOLD_TRADES: usize = 10;
/// Extra cost per trade (ATR) for the stress line: slippage and commission the memory does not know about.
pub const STRESS_ATR: f64 = 0.05;
/// The ratio the owner asked for: in every `BLOCK` trades at most `BLOCK_MAX_LOSSES` lose (a win share of 70%).
pub const BLOCK: usize = 10;
pub const BLOCK_MAX_LOSSES: usize = 3;
/// z of the one-sided 95% bound on a win share.
pub const WIN_Z: f64 = 1.645;
const MIN_WEIGHT: f64 = 0.15;
const HALF_LIFE_SHARE: f64 = 0.35;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Trade {
    pub row: usize,
    pub plan: usize,
    pub r: f64,
    /// The chance of paying the model gave this call (0 when the call came with none): what the trade is held against.
    pub p: f64,
}

/// Walks rows `from..to` in order; while flat it takes the plan `pick(i)` gives, then stays in that trade for the hold
/// (the next call can only come after it). Nothing from after a row decides that row.
pub fn replay(
    from: usize,
    to: usize,
    hold: usize,
    mut pick: impl FnMut(usize) -> Option<usize>,
    res: &[f32],
    p: usize,
) -> Vec<Trade> {
    let mut trades = Vec::new();
    let mut i = from;
    while i < to {
        match pick(i) {
            Some(plan) => {
                trades.push(Trade { row: i, plan, r: res[i * p + plan] as f64, p: 0.0 });
                i += hold.max(1);
            }
            None => i += 1,
        }
    }
    trades
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Stats {
    pub trades: usize,
    pub sum_r: f64,
    pub avg_r: f64,
    pub win_rate: Option<f64>,
    pub profit_factor: Option<f64>,
    pub max_drawdown_r: f64,
    pub t_stat: Option<f64>,
    /// The average result less one standard error: what it is at least, with some confidence.
    pub avg_lower: Option<f64>,
    pub sum_usd: f64,
    /// The total after `STRESS_ATR` more cost on every trade.
    pub stress_sum_r: f64,
    pub wins: usize,
    pub losses: usize,
    /// The share of wins that is still likely at 95% (Wilson): what a lucky run of trades cannot claim.
    pub win_lower: Option<f64>,
    /// Blocks of `BLOCK` trades in a row, and how many of them lost at most `BLOCK_MAX_LOSSES`.
    pub blocks: usize,
    pub blocks_ok: usize,
    /// The most losses in any `BLOCK` trades in a row (None under `BLOCK` trades).
    pub worst_block: Option<usize>,
    pub loss_streak: usize,
    /// What the model said its trades would win, on average (None when the calls came with no chance).
    pub p_mean: Option<f64>,
}

/// The lower end of a win share at `z` standard errors (the Wilson interval): 7 wins in 10 trades says less than 70 in 100.
pub fn wilson_lower(wins: usize, n: usize, z: f64) -> Option<f64> {
    if n == 0 {
        return None;
    }
    let (n, p) = (n as f64, wins as f64 / n as f64);
    let z2 = z * z;
    let centre = p + z2 / (2.0 * n);
    let spread = z * (p * (1.0 - p) / n + z2 / (4.0 * n * n)).sqrt();
    Some(((centre - spread) / (1.0 + z2 / n)).max(0.0))
}

/// `(blocks, blocks with at most BLOCK_MAX_LOSSES losses, the worst losses in BLOCK trades in a row, the longest losing run)`.
fn runs(lost: &[bool]) -> (usize, usize, Option<usize>, usize) {
    let blocks = lost.len() / BLOCK;
    let in_block = |chunk: &[bool]| chunk.iter().filter(|l| **l).count();
    let ok = lost.chunks_exact(BLOCK).filter(|c| in_block(c) <= BLOCK_MAX_LOSSES).count();
    let worst = (lost.len() >= BLOCK).then(|| lost.windows(BLOCK).map(in_block).max().unwrap_or(0));
    let (mut streak, mut longest) = (0usize, 0usize);
    for &l in lost {
        streak = if l { streak + 1 } else { 0 };
        longest = longest.max(streak);
    }
    (blocks, ok, worst, longest)
}

pub fn summarise(trades: &[Trade], atr: &[f32], usd_per_unit: f64) -> Stats {
    let n = trades.len();
    if n == 0 {
        return Stats::default();
    }
    let r: Vec<f64> = trades.iter().map(|t| t.r).collect();
    let total: f64 = r.iter().sum();
    let gross_win: f64 = r.iter().filter(|v| **v > 0.0).sum();
    let gross_loss: f64 = -r.iter().filter(|v| **v < 0.0).sum::<f64>();
    let wins = r.iter().filter(|v| **v > 0.0).count();
    let lost: Vec<bool> = r.iter().map(|v| *v < 0.0).collect();
    let (blocks, blocks_ok, worst_block, loss_streak) = runs(&lost);
    let said: Vec<f64> = trades.iter().map(|t| t.p).filter(|p| *p > 0.0).collect();
    let (mut curve, mut peak, mut drawdown) = (0.0f64, 0.0f64, 0.0f64);
    for v in &r {
        curve += v;
        peak = peak.max(curve);
        drawdown = drawdown.max(peak - curve);
    }
    let avg = total / n as f64;
    let se = if n > 1 { std(&r) / (n as f64).sqrt() } else { 0.0 };
    Stats {
        trades: n,
        sum_r: total,
        avg_r: avg,
        win_rate: Some(wins as f64 / n as f64),
        profit_factor: (gross_loss > 0.0).then(|| gross_win / gross_loss),
        max_drawdown_r: drawdown,
        t_stat: (se > 0.0).then(|| avg / se),
        avg_lower: (n > 1).then_some(avg - se),
        sum_usd: trades.iter().map(|t| t.r * atr[t.row] as f64 * usd_per_unit).sum(),
        stress_sum_r: total - STRESS_ATR * n as f64,
        wins,
        losses: lost.iter().filter(|l| **l).count(),
        win_lower: wilson_lower(wins, n, WIN_Z),
        blocks,
        blocks_ok,
        worst_block,
        loss_streak,
        p_mean: (!said.is_empty()).then(|| said.iter().sum::<f64>() / said.len() as f64),
    }
}

/// Rounds for the report. Never negative zero: the sum of nothing is -0.0 in Rust, and it would read "-0.0" on the panel.
pub fn round(v: f64, digits: i32) -> f64 {
    let k = 10f64.powi(digits);
    let out = (v * k).round() / k;
    if out == 0.0 { 0.0 } else { out }
}

fn opt(v: Option<f64>, digits: i32) -> Value {
    v.filter(|x| x.is_finite()).map_or(Value::Null, |x| json!(round(x, digits)))
}

pub fn stats_json(s: &Stats) -> Value {
    json!({"trades": s.trades, "sum_r": round(s.sum_r, 3), "avg_r": round(s.avg_r, 4), "win_rate": opt(s.win_rate, 3),
           "profit_factor": opt(s.profit_factor, 3), "max_drawdown_r": round(s.max_drawdown_r, 3), "t_stat": opt(s.t_stat, 3),
           "avg_lower": opt(s.avg_lower, 4), "sum_usd": round(s.sum_usd, 2), "stress_sum_r": round(s.stress_sum_r, 3),
           "wins": s.wins, "losses": s.losses, "win_lower": opt(s.win_lower, 3), "blocks10": s.blocks, "blocks10_ok": s.blocks_ok,
           "worst10": s.worst_block, "loss_streak": s.loss_streak, "p_mean": opt(s.p_mean, 3)})
}

/// The sample standard deviation (n - 1).
pub fn std(values: &[f64]) -> f64 {
    let n = values.len();
    if n < 2 {
        return 0.0;
    }
    let mean = values.iter().sum::<f64>() / n as f64;
    (values.iter().map(|v| (v - mean).powi(2)).sum::<f64>() / (n - 1) as f64).sqrt()
}

/// mean - z * standard error (neural.lower_bound): what the average result is at least, with some confidence.
pub fn lower_bound(values: &[f64]) -> f64 {
    let n = values.len();
    if n == 0 {
        return f64::NEG_INFINITY;
    }
    let mean = values.iter().sum::<f64>() / n as f64;
    let se = if n > 1 { std(values) / (n as f64).sqrt() } else { mean.abs() };
    mean - LCB_Z * se
}

/// How far the bar may come down (neural.lowest_paying_threshold): lowering it adds the calls whose edge lies between the two
/// bars, and that is allowed only while those added calls paid on their own.
pub fn lowest_paying(best: &[f64], realised: &[f64], min_trades: usize) -> f64 {
    let n = best.len();
    let mut floor = THRESHOLDS[THRESHOLDS.len() - 1];
    let mut above = vec![false; n];
    let mut pending = vec![false; n];
    for &t in THRESHOLDS.iter().rev() {
        for i in 0..n {
            let take = best[i] > t;
            if take && !above[i] {
                pending[i] = true;
            }
            above[i] = take;
        }
        let count = pending.iter().filter(|&&b| b).count();
        if count < min_trades {
            if count == 0 {
                floor = t;
            }
            continue;
        }
        let mean = (0..n).filter(|&i| pending[i]).map(|i| realised[i]).sum::<f64>() / count as f64;
        if mean <= 0.0 {
            return floor;
        }
        floor = t;
        pending.fill(false);
    }
    floor
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Threshold {
    pub value: f64,
    /// False when nothing paid on the validation rows: the model keeps out instead of trading a bar that did not earn.
    pub trade: bool,
    /// True when the lower confidence bound of the picks' average was above zero as well.
    pub confirmed: bool,
    pub picks: usize,
    pub mean: f64,
    /// The share of the picks that paid on the validation rows (0 when there were none).
    pub win_rate: f64,
}

/// The share of `values` above zero.
fn win_share(values: &[f64]) -> f64 {
    if values.is_empty() { 0.0 } else { values.iter().filter(|v| **v > 0.0).count() as f64 / values.len() as f64 }
}

/// The edge a call must clear, picked on the validation rows (neural.choose_threshold): where the lower bound of the picks'
/// total result is highest, so a bar with a few lucky rows does not win.
pub fn choose_threshold(best: &[f64], realised: &[f64]) -> Threshold {
    choose_threshold_with(best, realised, 0.0)
}

/// The same rule with a ratio asked of it: a bar is allowed only when at least `target` of its picks paid on the validation rows
/// (0 asks nothing). When no bar pays AND keeps the ratio, the model keeps out.
pub fn choose_threshold_with(best: &[f64], realised: &[f64], target: f64) -> Threshold {
    let floor = lowest_paying(best, realised, MIN_THRESHOLD_TRADES);
    let mut scored: Vec<(f64, f64, f64, f64, usize)> = Vec::new();
    for &t in &THRESHOLDS {
        let picks: Vec<f64> = (0..best.len()).filter(|&i| best[i] > t).map(|i| realised[i]).collect();
        if picks.len() >= MIN_THRESHOLD_TRADES && t >= floor && (target <= 0.0 || win_share(&picks) >= target) {
            let bound = lower_bound(&picks);
            let mean = picks.iter().sum::<f64>() / picks.len() as f64;
            scored.push((picks.len() as f64 * bound, bound, mean, t, picks.len()));
        }
    }
    let none = Threshold {
        value: THRESHOLDS[THRESHOLDS.len() - 1],
        trade: false,
        confirmed: false,
        picks: 0,
        mean: 0.0,
        win_rate: 0.0,
    };
    let Some(&(_, bound, mean, t, picks)) = scored.iter().max_by(|a, b| {
        a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)).then(a.2.total_cmp(&b.2)).then(a.3.total_cmp(&b.3))
    }) else {
        return none;
    };
    let won = win_share(&(0..best.len()).filter(|&i| best[i] > t).map(|i| realised[i]).collect::<Vec<f64>>());
    if mean <= 0.0 {
        return Threshold { picks, mean, win_rate: won, ..none };
    }
    Threshold { value: t, trade: true, confirmed: bound > 0.0, picks, mean, win_rate: won }
}

/// Sample weights that decay going back in time, mean 1: the newest row weighs most (neural.recency_weights).
pub fn recency_weights(n: usize) -> Vec<f32> {
    if n == 0 {
        return Vec::new();
    }
    let half_life = (HALF_LIFE_SHARE * n as f64).max(1.0);
    let w: Vec<f64> = (0..n).map(|i| 0.5f64.powf((n - 1 - i) as f64 / half_life).max(MIN_WEIGHT)).collect();
    let mean = w.iter().sum::<f64>() / n as f64;
    w.iter().map(|v| (v / mean) as f32).collect()
}

/// What always taking one plan did on rows `from..to` (one position at a time).
pub fn always(plan: usize, from: usize, to: usize, hold: usize, res: &[f32], p: usize) -> Vec<Trade> {
    replay(from, to, hold, |_| Some(plan), res, p)
}

/// The average result per trade of random entries (a fifth of the free rows, a random plan), over `draws` draws: what
/// trading without any model earns, spread included.
pub fn random_avg(from: usize, to: usize, hold: usize, res: &[f32], p: usize, draws: usize, seed: u64) -> f64 {
    let mut sum = 0.0;
    let mut counted = 0usize;
    for d in 0..draws {
        let mut rng = Rng::new(seed.wrapping_add(7919 * d as u64));
        let trades =
            replay(from, to, hold, |_| (rng.unit() < 0.2).then(|| (rng.unit() * p as f64) as usize % p), res, p);
        if !trades.is_empty() {
            sum += trades.iter().map(|t| t.r).sum::<f64>() / trades.len() as f64;
            counted += 1;
        }
    }
    if counted == 0 { 0.0 } else { sum / counted as f64 }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_replay_holds_one_position_for_the_hold() {
        // plans: 2 per row; every row would take plan 1
        let res: Vec<f32> = (0..10).flat_map(|i| [0.0, i as f32]).collect();
        let trades = replay(0, 10, 4, |_| Some(1), &res, 2);
        assert_eq!(trades.iter().map(|t| t.row).collect::<Vec<_>>(), vec![0, 4, 8]);
        assert_eq!(trades.iter().map(|t| t.r).collect::<Vec<_>>(), vec![0.0, 4.0, 8.0]);
        // calls only on some rows: the next call waits for the trade to end
        let few = replay(0, 10, 3, |i| (i % 2 == 1).then_some(1), &res, 2);
        assert_eq!(few.iter().map(|t| t.row).collect::<Vec<_>>(), vec![1, 5, 9]);
        assert!(replay(0, 0, 3, |_| Some(0), &res, 2).is_empty());
    }

    #[test]
    fn the_summary_matches_replay_py() {
        // replay.summarise of [1.0, -0.5, 2.0, -1.0, 0.5]
        let trades: Vec<Trade> = [1.0, -0.5, 2.0, -1.0, 0.5]
            .iter()
            .enumerate()
            .map(|(i, &r)| Trade { row: i, plan: 0, r, p: 0.0 })
            .collect();
        let atr = vec![2.0f32; 5];
        let s = summarise(&trades, &atr, 0.5);
        assert_eq!(s.trades, 5);
        assert!((s.sum_r - 2.0).abs() < 1e-12 && (s.avg_r - 0.4).abs() < 1e-12);
        assert_eq!(s.win_rate, Some(0.6));
        assert!((s.profit_factor.unwrap_or(0.0) - 3.5 / 1.5).abs() < 1e-12);
        assert!((s.max_drawdown_r - 1.0).abs() < 1e-12, "the deepest drop of the running total: {}", s.max_drawdown_r);
        assert!((s.sum_usd - 2.0 * 2.0 * 0.5).abs() < 1e-9, "R x ATR x dollars per unit: {}", s.sum_usd);
        assert!((s.stress_sum_r - (2.0 - 0.25)).abs() < 1e-12);
        assert!((s.t_stat.unwrap_or(0.0) - 0.4 / (1.1937342 / 5f64.sqrt())).abs() < 1e-3);
        assert_eq!(summarise(&[], &atr, 1.0), Stats::default());
    }

    #[test]
    fn a_report_never_prints_negative_zero() {
        let losses: Vec<Trade> =
            [-1.0, -0.5].iter().enumerate().map(|(i, &r)| Trade { row: i, plan: 0, r, p: 0.0 }).collect();
        let s = summarise(&losses, &[1.0, 1.0], 1.0);
        assert_eq!(s.profit_factor, Some(0.0));
        let text = stats_json(&s).to_string();
        assert!(!text.contains("-0.0") && text.contains("\"profit_factor\":0.0"), "{text}");
        assert!(round(-0.0001, 2).is_sign_positive() && round(-1.2345, 2) == -1.23);
    }

    fn run_of(results: &[f64]) -> Stats {
        let trades: Vec<Trade> =
            results.iter().enumerate().map(|(i, &r)| Trade { row: i, plan: 0, r, p: 0.7 }).collect();
        summarise(&trades, &vec![1.0; results.len()], 1.0)
    }

    #[test]
    fn ten_trades_with_at_most_three_losses_are_counted_block_by_block() {
        // block one loses 3 (inside the limit), block two loses 4 (outside it), two trades are left over
        let mut r = vec![1.0, 1.0, -1.0, 1.0, -1.0, -1.0, 1.0, 1.0, 1.0, 1.0];
        r.extend([-1.0, -1.0, -1.0, -1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]);
        r.extend([1.0, -1.0]);
        let s = run_of(&r);
        assert_eq!((s.trades, s.wins, s.losses), (22, 14, 8));
        assert_eq!((s.blocks, s.blocks_ok), (2, 1), "the two left over do not make a block");
        assert_eq!(s.worst_block, Some(6), "trades 5 to 14 lose six: {s:?}");
        assert_eq!(s.loss_streak, 4);
        assert_eq!(s.win_rate, Some(14.0 / 22.0));
        assert!((s.p_mean.unwrap_or(0.0) - 0.7).abs() < 1e-12);
        let few = run_of(&[1.0, -1.0, 1.0]);
        assert_eq!(
            (few.blocks, few.blocks_ok, few.worst_block),
            (0, 0, None),
            "under ten trades there is no block to judge"
        );
    }

    #[test]
    fn a_flat_trade_is_neither_a_win_nor_a_loss() {
        let s = run_of(&[1.0, 0.0, -1.0, 0.0]);
        assert_eq!((s.wins, s.losses, s.loss_streak), (1, 1, 1));
        assert_eq!(s.win_rate, Some(0.25));
    }

    #[test]
    fn a_win_share_is_read_with_its_error_bar() {
        // 7 wins in 10 trades is a lot less certain than 70 in 100
        let (few, many) = (wilson_lower(7, 10, WIN_Z).unwrap_or(0.0), wilson_lower(70, 100, WIN_Z).unwrap_or(0.0));
        assert!(few < many && many < 0.7 && few > 0.3, "{few} {many}");
        assert_eq!(wilson_lower(0, 0, WIN_Z), None);
        assert!(wilson_lower(10, 10, WIN_Z).unwrap_or(0.0) < 1.0 && wilson_lower(0, 10, WIN_Z) == Some(0.0));
        assert_eq!(run_of(&[]).win_lower, None);
    }

    #[test]
    fn the_report_carries_the_ratio_numbers() {
        let text = stats_json(&run_of(&[1.0, -1.0, 1.0, 1.0, 1.0, -1.0, 1.0, 1.0, 1.0, 1.0])).to_string();
        for key in [
            "\"wins\":8",
            "\"losses\":2",
            "\"blocks10\":1",
            "\"blocks10_ok\":1",
            "\"worst10\":2",
            "\"loss_streak\":1",
            "\"p_mean\":0.7",
        ] {
            assert!(text.contains(key), "{key} in {text}");
        }
        assert!(stats_json(&run_of(&[1.0])).to_string().contains("\"worst10\":null"));
    }

    #[test]
    fn a_ratio_target_keeps_a_bar_that_wins_too_rarely_from_being_chosen() {
        // the higher the edge the likelier a pick pays (45% at the bottom, 85% at the top), and every bar makes money
        let mut best = Vec::new();
        let mut realised = Vec::new();
        let mut rng = Rng::new(11);
        for _ in 0..1500 {
            let edge = 0.1 + rng.unit() * 1.4;
            let win = rng.unit() < 0.45 + 0.4 * (edge - 0.1) / 1.4;
            best.push(edge);
            realised.push(if win { 0.6 } else { -0.4 });
        }
        let plain = choose_threshold(&best, &realised);
        let asked = choose_threshold_with(&best, &realised, 0.7);
        assert!(plain.trade && asked.trade);
        assert!(asked.win_rate >= 0.7, "the bar kept its ratio on the rows it was picked on: {}", asked.win_rate);
        assert!(
            asked.value > plain.value,
            "a higher bar than the money alone would take: {} vs {}",
            asked.value,
            plain.value
        );
        assert!(plain.win_rate < 0.7, "without the ask the cheaper bar wins: {}", plain.win_rate);
        // nobody keeps the ratio: keep out rather than trade a bar that does not
        let coin: Vec<f64> = (0..best.len()).map(|i| if i % 2 == 0 { 0.7 } else { -0.5 }).collect();
        let none = choose_threshold_with(&best, &coin, 0.9);
        assert!(!none.trade, "{none:?}");
        assert_eq!(choose_threshold_with(&best, &realised, 0.0), plain, "0 asks nothing");
    }

    #[test]
    fn the_lower_bound_is_the_mean_less_one_standard_error() {
        let v = [0.5, -0.2, 1.0, 0.3, -0.1, 0.8];
        let mean = v.iter().sum::<f64>() / 6.0;
        assert!((lower_bound(&v) - (mean - std(&v) / 6f64.sqrt())).abs() < 1e-12);
        assert!((lower_bound(&[0.4]) - 0.0).abs() < 1e-12, "one value: its own size is the error");
        assert_eq!(lower_bound(&[]), f64::NEG_INFINITY);
    }

    /// Values and answers of neural.lowest_paying_threshold / choose_threshold on the same arrays (see the test's data).
    #[test]
    fn the_threshold_rules_are_neural_pys() {
        let best: Vec<f64> = GOLDEN_BEST.to_vec();
        let realised: Vec<f64> = GOLDEN_REALISED.to_vec();
        assert_eq!(lowest_paying(&best, &realised, 10), GOLDEN_FLOOR);
        let t = choose_threshold(&best, &realised);
        assert_eq!((t.value, t.trade, t.confirmed), (GOLDEN_THRESHOLD, GOLDEN_TRADE, GOLDEN_CONFIRMED));
        // nothing pays: keep out
        let losing: Vec<f64> = realised.iter().map(|r| -r.abs() - 0.1).collect();
        let none = choose_threshold(&best, &losing);
        assert!(!none.trade && !none.confirmed);
        // too few rows to judge anything
        assert!(!choose_threshold(&best[..5], &realised[..5]).trade);
    }

    #[test]
    fn recent_rows_weigh_more_and_the_mean_is_one() {
        let w = recency_weights(1000);
        let mean = w.iter().map(|v| *v as f64).sum::<f64>() / 1000.0;
        assert!((mean - 1.0).abs() < 1e-5);
        assert!(w[999] > w[500] && w[500] > w[0]);
        assert!(w[0] / w[999] > 0.14, "the oldest row still weighs something: {}", w[0] / w[999]);
        assert!(recency_weights(0).is_empty());
    }

    #[test]
    fn random_entries_with_no_edge_average_about_nothing() {
        let mut rng = Rng::new(3);
        let p = 4;
        let res: Vec<f32> = (0..40_000 * p).map(|_| (rng.unit() * 2.0 - 1.0) as f32).collect();
        let avg = random_avg(0, 40_000, 4, &res, p, 20, 1);
        assert!(avg.abs() < 0.05, "{avg}");
    }

    // numpy default_rng(42): best = |N(0.5, 0.6)|, realised = 0.35 * best - 0.05 + N(0, 0.9), both rounded to 3 decimals;
    // neural.lowest_paying_threshold gives 1.0, and neural.choose_threshold's rule gives (1.0, lower bound above zero)
    const GOLDEN_BEST: [f64; 80] = [
        0.683, 0.124, 0.950, 1.064, 0.671, 0.281, 0.577, 0.310, 0.490, 0.012, 1.028, 0.967, 0.540, 1.176, 0.781, 0.016,
        0.721, 0.075, 1.027, 0.470, 0.389, 0.091, 1.234, 0.407, 0.243, 0.289, 0.819, 0.719, 0.748, 0.758, 1.785, 0.256,
        0.193, 0.012, 0.870, 1.177, 0.432, 0.004, 0.005, 0.890, 0.946, 0.826, 0.101, 0.639, 0.570, 0.631, 1.023, 0.634,
        0.907, 0.541, 0.673, 0.879, 0.374, 0.308, 0.218, 0.117, 0.335, 1.397, 0.019, 1.081, 0.510, 0.299, 0.598, 0.852,
        0.927, 0.976, 0.291, 0.223, 1.015, 0.385, 0.265, 0.180, 0.052, 0.798, 0.585, 0.914, 0.244, 0.595, 0.875, 0.314,
    ];
    const GOLDEN_REALISED: [f64; 80] = [
        0.600, -0.602, -0.044, -0.021, -0.891, 0.487, -0.271, 0.070, 0.554, 0.356, 0.909, 0.200, -0.242, 0.290, -1.295,
        -1.347, -0.988, -0.921, 0.669, -0.700, -0.254, 1.151, 0.061, 0.756, -0.805, -0.134, -0.618, -0.103, 0.968,
        -1.339, 0.966, 0.254, -0.517, -1.347, 0.319, -0.115, 0.311, -0.029, 1.393, 0.046, -0.640, 0.400, 0.183, 1.397,
        0.901, 0.492, 1.625, -0.898, -0.308, -0.695, -0.165, -0.981, 0.653, -0.142, -1.297, -0.923, 0.349, 1.193,
        1.754, 2.951, 0.501, -0.836, -1.760, 0.489, -0.457, -0.082, -0.499, -0.099, 1.265, 0.226, -0.100, -0.919,
        -1.539, -0.208, 0.106, 1.861, 0.153, 1.043, -0.193, -1.007,
    ];
    const GOLDEN_FLOOR: f64 = 1.0;
    const GOLDEN_THRESHOLD: f64 = 1.0;
    const GOLDEN_TRADE: bool = true;
    const GOLDEN_CONFIRMED: bool = true;
}
