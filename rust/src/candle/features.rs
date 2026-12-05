//! Per-bar features and targets of M5 candles. Bar `i` only ever sees bars `<= i`.
//!
//! The first 19 columns are addons/trading/quant/candle_lm.py's `features()` (the GPT's inputs), the same
//! formulas in the same order. The next 12 describe volatility, which is what can be forecast on M5: the true
//! range of the last few bars against the ATR, and the time-of-day profile of the range (how busy the next
//! hour usually is compared with the hour the ATR was measured in), learnt from the training bars only.
//! The last 16 are the big model's (`Params::features` says how many a model may use): the last bars one by
//! one, the candle's body and wicks, tick volume against its usual level at that time of day, the room to
//! the day's high and low, how much of a usual day's range today has used, the time since the session
//! opened, and slower volatility. New columns only ever go at the end, so a saved model keeps reading.

use std::f64::consts::PI;

pub const ATR_N: usize = 14;
pub const H1: usize = 12;
pub const H4: usize = 48;
pub const DAY: usize = 288;
/// Bars before the first one that has every feature (candle_lm.WARMUP_BARS).
pub const WARMUP: usize = DAY + ATR_N + 2;
pub const SLOTS: usize = 288;
pub const N_GPT: usize = 19;
/// The fast model's columns.
pub const N_BASE: usize = N_GPT + 12;
pub const N_FEATURES: usize = N_BASE + 16;
/// Five days of bars, for the slow volatility columns.
const WEEK: usize = 5 * DAY;
const CLIP: f64 = 10.0;

/// M5 bars, oldest first.
#[derive(Clone, Default)]
pub struct Bars {
    pub t: Vec<f64>,
    pub o: Vec<f64>,
    pub h: Vec<f64>,
    pub l: Vec<f64>,
    pub c: Vec<f64>,
    pub v: Vec<f64>,
}

impl Bars {
    pub fn len(&self) -> usize {
        self.t.len()
    }

    pub fn from_rows(rows: &[[f64; 6]]) -> Bars {
        let mut bars = Bars::default();
        for r in rows {
            bars.push(r);
        }
        bars
    }

    fn push(&mut self, r: &[f64; 6]) {
        self.t.push(r[0]);
        self.o.push(r[1]);
        self.h.push(r[2]);
        self.l.push(r[3]);
        self.c.push(r[4]);
        self.v.push(r[5]);
    }

    /// The M5 store's CSV (`t,o,h,l,c,v` per line, addons/trading/quant/m5store.py); lines that do not parse are skipped.
    pub fn read_csv(text: &str) -> Bars {
        let mut bars = Bars::default();
        for line in text.lines() {
            let mut row = [0.0f64; 6];
            let mut fields = line.split(',');
            let ok = row.iter_mut().all(|slot| match fields.next().map(str::trim).map(str::parse::<f64>) {
                Some(Ok(value)) if value.is_finite() => {
                    *slot = value;
                    true
                }
                _ => false,
            });
            if ok && row[4] > 0.0 {
                bars.push(&row);
            }
        }
        bars
    }
}

/// The 5-minute slot of the day (0..288) of a bar time in seconds.
pub fn slot(t: f64) -> usize {
    ((t.rem_euclid(86400.0)) / 300.0) as usize % SLOTS
}

/// mean of x[i-w..i] at every i (NaN before there are w values): candle_lm._prev_mean.
fn prev_mean(x: &[f64], w: usize) -> Vec<f64> {
    let mut out = vec![f64::NAN; x.len()];
    let mut sum = 0.0;
    for i in 0..x.len() {
        if i >= w {
            out[i] = sum / w as f64;
            sum -= x[i - w];
        }
        sum += x[i];
    }
    out
}

/// mean of x[i-w+1..=i] (this bar included), NaN before there are w values.
fn mean_incl(x: &[f64], w: usize) -> Vec<f64> {
    let mut out = vec![f64::NAN; x.len()];
    let mut sum = 0.0;
    for i in 0..x.len() {
        sum += x[i];
        if i + 1 >= w {
            out[i] = sum / w as f64;
            sum -= x[i + 1 - w];
        }
    }
    out
}

/// max (or min) of x[i-w+1..=i], NaN before there are w values. A monotonic queue: O(n).
fn rolling_extreme(x: &[f64], w: usize, max: bool) -> Vec<f64> {
    let mut out = vec![f64::NAN; x.len()];
    let mut queue = std::collections::VecDeque::<usize>::new();
    for i in 0..x.len() {
        while let Some(&j) = queue.back() {
            if (max && x[j] <= x[i]) || (!max && x[j] >= x[i]) {
                queue.pop_back();
            } else {
                break;
            }
        }
        queue.push_back(i);
        if let Some(&j) = queue.front()
            && j + w <= i
        {
            queue.pop_front();
        }
        if i + 1 >= w {
            out[i] = x[*queue.front().unwrap_or(&i)];
        }
    }
    out
}

/// True range of every bar (the first bar's previous close is its own open).
pub fn true_range(b: &Bars) -> Vec<f64> {
    (0..b.len())
        .map(|i| {
            let prev = if i == 0 { b.o[0] } else { b.c[i - 1] };
            b.h[i].max(prev) - b.l[i].min(prev)
        })
        .collect()
}

/// The ATR every target of bar `i` is measured in, as a share of its close: the mean true range of bars
/// i-13..=i over c[i] (candle_lm.future_moves: the ATR of bar i+1, made of bars <= i).
pub fn target_atr(b: &Bars, tr: &[f64]) -> Vec<f64> {
    mean_incl(tr, ATR_N).iter().zip(&b.c).map(|(&a, &c)| if a > 0.0 { a / c } else { f64::NAN }).collect()
}

/// The time-of-day profile: per slot, the median of a bar's true range over the ATR known before it, from
/// bars `from..to` only. Slots with no bars get 1.
pub fn profile(b: &Bars, tr: &[f64], from: usize, to: usize) -> Vec<f64> {
    let atr = prev_mean(tr, ATR_N);
    let mut per: Vec<Vec<f64>> = vec![Vec::new(); SLOTS];
    for i in from.max(ATR_N)..to.min(b.len()) {
        if atr[i] > 0.0 && tr[i].is_finite() {
            per[slot(b.t[i])].push(tr[i] / atr[i]);
        }
    }
    per.into_iter()
        .map(|mut values| {
            if values.is_empty() {
                return 1.0;
            }
            let mid = values.len() / 2;
            values.select_nth_unstable_by(mid, f64::total_cmp);
            values[mid].max(1e-3)
        })
        .collect()
}

/// The time-of-day profile of tick volume: per slot, the median of ln(1 + volume) over bars `from..to`.
/// Slots with no bars get the overall median.
pub fn volume_profile(b: &Bars, from: usize, to: usize) -> Vec<f64> {
    let mut per: Vec<Vec<f64>> = vec![Vec::new(); SLOTS];
    let mut all = Vec::new();
    for i in from..to.min(b.len()) {
        let lv = b.v[i].max(0.0).ln_1p();
        per[slot(b.t[i])].push(lv);
        all.push(lv);
    }
    let median = |values: &mut Vec<f64>| {
        let mid = values.len() / 2;
        *values.select_nth_unstable_by(mid, f64::total_cmp).1
    };
    let overall = if all.is_empty() { 0.0 } else { median(&mut all) };
    per.into_iter().map(|mut values| if values.is_empty() { overall } else { median(&mut values) }).collect()
}

/// [n][N_FEATURES], NaN and infinities set to 0 and everything clipped to +-10 like candle_lm.features.
/// `vprof` empty (a model saved before it existed): the volume columns are 0.
pub fn features(b: &Bars, prof: &[f64], vprof: &[f64]) -> Vec<[f32; N_FEATURES]> {
    let n = b.len();
    if n == 0 {
        return Vec::new();
    }
    let (t, o, h, l, c, v) = (&b.t, &b.o, &b.h, &b.l, &b.c, &b.v);
    let prev: Vec<f64> = (0..n).map(|i| if i == 0 { o[0] } else { c[i - 1] }).collect();
    let tr = true_range(b);
    let rel_atr: Vec<f64> = prev_mean(&tr, ATR_N)
        .iter()
        .zip(&prev)
        .map(|(&a, &p)| {
            let r = a / p;
            if r > 0.0 { r } else { f64::NAN }
        })
        .collect();
    let mv = |x: f64, i: usize| (x / prev[i]).ln() / rel_atr[i];
    let lv: Vec<f64> = v.iter().map(|&x| x.ln_1p()).collect();
    let lv2: Vec<f64> = lv.iter().map(|x| x * x).collect();
    let (lv_mean, lv_sq) = (prev_mean(&lv, DAY), prev_mean(&lv2, DAY));
    let la: Vec<f64> = rel_atr.iter().map(|x| x.ln()).collect();
    let la0: Vec<f64> = la.iter().map(|&x| if x.is_nan() { 0.0 } else { x }).collect();
    let la_mean = prev_mean(&la0, DAY);
    let (hi4, lo4) = (rolling_extreme(h, H4, true), rolling_extreme(l, H4, false));
    let (hid, lod) = (rolling_extreme(h, DAY, true), rolling_extreme(l, DAY, false));
    let tr14 = mean_incl(&tr, ATR_N);
    let trs: Vec<Vec<f64>> = [3, 6, H4, DAY, WEEK].iter().map(|&w| mean_incl(&tr, w)).collect();
    let r1: Vec<f64> = (0..n).map(|i| (c[i] / prev[i]).ln()).collect();
    let r1sq: Vec<f64> = r1.iter().map(|x| x * x).collect();
    let (rv12, rv48) = (mean_incl(&r1sq, H1), mean_incl(&r1sq, H4));
    let lv_short = mean_incl(&lv, 6);
    let mut day_open = o[0];
    let (mut day_hi, mut day_lo, mut session_start) = (h[0], l[0], 0usize);
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        if i == 0 || (t[i] / 86400.0).floor() != (t[i - 1] / 86400.0).floor() {
            day_open = o[i];
            (day_hi, day_lo) = (h[i], l[i]);
        }
        day_hi = day_hi.max(h[i]);
        day_lo = day_lo.min(l[i]);
        if i > 0 && t[i] - t[i - 1] > 1800.0 {
            session_start = i; // the market was shut for more than half an hour: a session opens here
        }
        let minute = t[i].rem_euclid(86400.0) / 86400.0 * 2.0 * PI;
        let day_index = (t[i] / 86400.0).floor();
        let dow_n = (day_index + 3.0).rem_euclid(7.0);
        let dow = dow_n / 7.0 * 2.0 * PI;
        let step = if i == 0 { 300.0 } else { t[i] - t[i - 1] };
        let gap = (step / 300.0 - 1.0).max(0.0).ln_1p();
        let atr_c = c[i] * rel_atr[i];
        let ret = |k: usize| if i >= k { (c[i] / c[i - k]).ln() / rel_atr[i] / (k as f64).sqrt() } else { f64::NAN };
        let place = |hi: &[f64], lo: &[f64]| 2.0 * (c[i] - lo[i]) / (hi[i] - lo[i]).max(1e-9) - 1.0;
        let lv_std = (lv_sq[i] - lv_mean[i] * lv_mean[i]).max(1e-6).sqrt();
        let width_h4 = ((hi4[i] - lo4[i]).max(1e-9) / atr_c).ln() - (H4 as f64).sqrt().ln();
        let s = slot(t[i]);
        let ahead = |k: usize| prof[(s + k) % SLOTS];
        let next_hour: f64 = (1..=H1).map(ahead).sum::<f64>() / H1 as f64;
        let atr_hour: f64 = (0..ATR_N).map(|k| prof[(s + SLOTS - k) % SLOTS]).sum::<f64>() / ATR_N as f64;
        let tr_ago = |k: usize| if i >= k { (tr[i - k] / tr14[i]).ln() } else { f64::NAN };
        let vusual = |k: usize| if vprof.is_empty() { f64::NAN } else { vprof[(s + SLOTS - k) % SLOTS] };
        let vusual_short = (0..6).map(vusual).sum::<f64>() / 6.0;
        let vusual_ahead =
            if vprof.is_empty() { f64::NAN } else { (1..=H1).map(|k| vprof[(s + k) % SLOTS]).sum::<f64>() / H1 as f64 };
        let range = (h[i] - l[i]).max(1e-9);
        let row = [
            mv(o[i], i),
            mv(h[i], i),
            mv(l[i], i),
            mv(c[i], i),
            (lv[i] - lv_mean[i]) / lv_std,
            la[i] - la_mean[i],
            minute.sin(),
            minute.cos(),
            dow.sin(),
            dow.cos(),
            gap,
            ret(3),
            ret(H1),
            ret(H4),
            ret(DAY),
            place(&hi4, &lo4),
            place(&hid, &lod),
            width_h4,
            (c[i] - day_open) / atr_c / 10.0,
            // volatility, in the ATR the targets are measured in
            (trs[0][i] / tr14[i]).ln(),
            (trs[1][i] / tr14[i]).ln(),
            (trs[2][i] / tr14[i]).ln(),
            (trs[3][i] / tr14[i]).ln(),
            s as f64,
            dow_n,
            ahead(1).ln(),
            ahead(3).ln(),
            ahead(6).ln(),
            ahead(12).ln(),
            prof[s].ln(),
            (next_hour / atr_hour).ln(),
            // the big model's
            tr_ago(0),
            tr_ago(1),
            tr_ago(2),
            (c[i] - o[i]) / range,
            (h[i] - o[i].max(c[i])) / atr_c,
            (o[i].min(c[i]) - l[i]) / atr_c,
            lv[i] - vusual(0),
            lv_short[i] - vusual_short,
            vusual_ahead - vusual_short,
            ((hid[i] - c[i]) / atr_c).ln_1p(),
            ((c[i] - lod[i]) / atr_c).ln_1p(),
            (day_hi - day_lo) / (hid[i] - lod[i]).max(1e-9),
            ((i - session_start) as f64).ln_1p(),
            (trs[4][i] / tr14[i]).ln(),
            0.5 * (rv12[i] / (rel_atr[i] * rel_atr[i])).ln(),
            0.5 * (rv48[i] / (rel_atr[i] * rel_atr[i])).ln(),
        ];
        let mut cleaned = [0f32; N_FEATURES];
        for (slot_out, value) in cleaned.iter_mut().zip(row) {
            let value = if value.is_nan() { 0.0 } else { value };
            *slot_out = value.clamp(-CLIP, CLIP) as f32;
        }
        // the slot and the weekday are categories, not clipped
        cleaned[N_GPT + 4] = s as f32;
        cleaned[N_GPT + 5] = dow_n as f32;
        out.push(cleaned);
    }
    out
}

/// [n][horizon*3]: candle k's close, high and low from bar i's close, in bar i's target ATR (NaN when unknown).
pub fn targets(b: &Bars, atr: &[f64], horizon: usize) -> Vec<Vec<f64>> {
    let n = b.len();
    (0..n)
        .map(|i| {
            let mut row = vec![f64::NAN; horizon * 3];
            if !atr[i].is_finite() {
                return row;
            }
            for k in 1..=horizon {
                if i + k >= n {
                    break;
                }
                for (j, series) in [&b.c, &b.h, &b.l].iter().enumerate() {
                    row[(k - 1) * 3 + j] = (series[i + k] / b.c[i]).ln() / atr[i];
                }
            }
            row
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bars(n: usize) -> Bars {
        let rows: Vec<[f64; 6]> = (0..n)
            .map(|i| {
                let x = i as f64;
                let c = 2000.0 + (x * 0.37).sin() * 3.0 + x * 0.01;
                [1_700_000_100.0 + 300.0 * x, c - 0.2, c + 0.9 + (x * 0.11).cos().abs(), c - 0.8, c, 100.0 + x % 7.0]
            })
            .collect();
        Bars::from_rows(&rows)
    }

    #[test]
    fn rolling_helpers_match_their_definitions() {
        let x = [3.0, 1.0, 4.0, 1.0, 5.0, 9.0, 2.0, 6.0];
        assert!(prev_mean(&x, 3)[2].is_nan());
        assert_eq!(prev_mean(&x, 3)[3], (3.0 + 1.0 + 4.0) / 3.0);
        assert_eq!(mean_incl(&x, 3)[2], (3.0 + 1.0 + 4.0) / 3.0);
        assert_eq!(rolling_extreme(&x, 3, true)[5], 9.0);
        assert_eq!(rolling_extreme(&x, 3, false)[7], 2.0);
        assert_eq!(rolling_extreme(&x, 3, true)[4], 5.0);
    }

    #[test]
    fn features_never_look_ahead() {
        let all = bars(700);
        let prof = vec![1.0; SLOTS];
        let vprof = volume_profile(&all, 0, 300);
        let full = features(&all, &prof, &vprof);
        let mut cut = all.clone();
        for series in [&mut cut.t, &mut cut.o, &mut cut.h, &mut cut.l, &mut cut.c, &mut cut.v] {
            series.truncate(500);
        }
        let part = features(&cut, &prof, &vprof);
        assert_eq!(full[499], part[499], "bar 499 must not change when later bars are added");
    }

    #[test]
    fn the_fast_models_columns_do_not_change_with_the_big_models() {
        let b = bars(700);
        let prof = vec![1.0; SLOTS];
        let with = features(&b, &prof, &volume_profile(&b, 0, 600));
        let without = features(&b, &prof, &[]);
        for (x, y) in with.iter().zip(&without) {
            assert_eq!(x[..N_BASE], y[..N_BASE], "a model saved before the big columns must read the same");
        }
        assert!(with[650][N_BASE..].iter().any(|v| *v != 0.0));
    }

    #[test]
    fn targets_are_moves_in_the_atr_of_their_bar() {
        let b = bars(400);
        let tr = true_range(&b);
        let atr = target_atr(&b, &tr);
        let y = targets(&b, &atr, 12);
        let i = 350;
        let want = (b.h[i + 2] / b.c[i]).ln() / atr[i];
        assert!((y[i][3 + 1] - want).abs() < 1e-12);
        assert!(y[399][0].is_nan() && y[390][11 * 3].is_nan());
        let expected_atr = tr[i - 13..=i].iter().sum::<f64>() / 14.0 / b.c[i];
        assert!((atr[i] - expected_atr).abs() < 1e-15);
    }

    #[test]
    fn the_store_csv_is_read_and_junk_lines_skipped() {
        let b = Bars::read_csv("1,2,3,1,2.5,10\nnot,a,bar\n2,2.5,3,2,2.8,11\n3,1,1,1,0,1\n");
        assert_eq!(b.len(), 2);
        assert_eq!(b.c, vec![2.5, 2.8]);
    }
}
