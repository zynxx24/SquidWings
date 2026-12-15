//! Turning the win head's numbers into chances that come true.
//!
//! The win head is a regression on 0 and 1 (did the plan pay?), so its output is only roughly a probability: it can sit above 1,
//! and a trader who asks for "70% or better" needs to know that 0.7 from this model really wins about 7 times in 10. The
//! calibrator is an isotonic fit (pool adjacent violators) from the head's raw number to the share of plans that really paid
//! with that number, made on rows the head did not train on. `reliability` then reads the same thing back on rows the
//! calibrator never saw: for each tenth of the chance axis, what the model said and what happened.

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

/// Breakpoints kept in a saved calibrator.
pub const MAX_POINTS: usize = 64;
pub const BINS: usize = 10;

/// A non-decreasing line from the raw number (`x`) to the chance that came true (`y`); empty means "leave the number as it is".
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Calibrator {
    pub x: Vec<f32>,
    pub y: Vec<f32>,
}

impl Calibrator {
    /// Pool adjacent violators on `raw` against `won` (1 or 0), thinned to at most `MAX_POINTS` breakpoints of equal weight.
    pub fn fit(raw: &[f32], won: &[f32]) -> Calibrator {
        let n = raw.len().min(won.len());
        if n == 0 {
            return Calibrator::default();
        }
        let mut order: Vec<usize> = (0..n).filter(|&i| raw[i].is_finite() && won[i].is_finite()).collect();
        order.sort_by(|&a, &b| raw[a].total_cmp(&raw[b]));
        // (weight, sum of won, sum of raw): a block is one level of the step line
        let mut blocks: Vec<(f64, f64, f64)> = Vec::new();
        for &i in &order {
            blocks.push((1.0, f64::from(won[i]), f64::from(raw[i])));
            while let [.., a, b] = blocks[..] {
                if a.1 / a.0 <= b.1 / b.0 {
                    break;
                }
                blocks.truncate(blocks.len() - 2);
                blocks.push((a.0 + b.0, a.1 + b.1, a.2 + b.2));
            }
        }
        let total: f64 = blocks.iter().map(|b| b.0).sum();
        if total <= 0.0 {
            return Calibrator::default();
        }
        let share = total / MAX_POINTS as f64;
        let (mut x, mut y) = (Vec::new(), Vec::new());
        let mut group = (0.0f64, 0.0f64, 0.0f64);
        for (k, b) in blocks.iter().enumerate() {
            group = (group.0 + b.0, group.1 + b.1, group.2 + b.2);
            if group.0 >= share || k + 1 == blocks.len() {
                x.push((group.2 / group.0) as f32);
                y.push((group.1 / group.0) as f32);
                group = (0.0, 0.0, 0.0);
            }
        }
        Calibrator { x, y }
    }

    /// The chance a raw number stands for: straight lines between the breakpoints, flat beyond the first and the last.
    pub fn apply(&self, p: f64) -> f64 {
        let p = if p.is_finite() { p } else { 0.0 };
        let Some((&first, &last)) = self.x.first().zip(self.x.last()) else {
            return p.clamp(0.0, 1.0);
        };
        if p <= f64::from(first) {
            return f64::from(self.y[0]);
        }
        if p >= f64::from(last) {
            return f64::from(self.y[self.y.len() - 1]);
        }
        let hi = self.x.partition_point(|&v| f64::from(v) <= p);
        let (x0, x1) = (f64::from(self.x[hi - 1]), f64::from(self.x[hi]));
        let (y0, y1) = (f64::from(self.y[hi - 1]), f64::from(self.y[hi]));
        if x1 <= x0 { y1 } else { y0 + (y1 - y0) * (p - x0) / (x1 - x0) }
    }
}

/// What the model said against what happened, tenth by tenth: `(expected calibration error, the bins as JSON)`. The error is
/// the average gap between the two, weighted by how many plans fell in each tenth.
pub fn reliability(chance: &[f64], won: &[f32]) -> (f64, Value) {
    let n = chance.len().min(won.len());
    let mut bins = [(0usize, 0.0f64, 0.0f64); BINS];
    for (c, w) in chance.iter().zip(won).take(n) {
        let slot = ((c.clamp(0.0, 1.0) * BINS as f64) as usize).min(BINS - 1);
        bins[slot].0 += 1;
        bins[slot].1 += c.clamp(0.0, 1.0);
        bins[slot].2 += f64::from(*w);
    }
    let mut gap = 0.0;
    let mut listed = Vec::new();
    for (k, &(count, said, real)) in bins.iter().enumerate() {
        if count == 0 {
            continue;
        }
        let (said, real) = (said / count as f64, real / count as f64);
        gap += (said - real).abs() * count as f64;
        listed.push(json!({"from": k as f64 / BINS as f64, "to": (k + 1) as f64 / BINS as f64, "n": count,
                           "said": super::stats::round(said, 4), "real": super::stats::round(real, 4)}));
    }
    let ece = if n == 0 { 0.0 } else { gap / n as f64 };
    (ece, json!(listed))
}

/// The mean squared gap between the chances and what happened (0 is perfect, 0.25 is as good as always saying one half).
pub fn brier(chance: &[f64], won: &[f32]) -> f64 {
    let n = chance.len().min(won.len());
    if n == 0 {
        return 0.0;
    }
    chance.iter().zip(won).map(|(c, w)| (c - f64::from(*w)).powi(2)).sum::<f64>() / n as f64
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::trade::ev::Rng;

    /// Raw numbers that overstate the truth: the real chance is raw squared.
    fn overconfident(n: usize, seed: u64) -> (Vec<f32>, Vec<f32>) {
        let mut rng = Rng::new(seed);
        let raw: Vec<f32> = (0..n).map(|_| rng.unit() as f32).collect();
        let won: Vec<f32> = raw.iter().map(|&r| f32::from(rng.unit() < f64::from(r * r))).collect();
        (raw, won)
    }

    #[test]
    fn the_fit_is_a_non_decreasing_line_that_finds_the_real_chance() {
        let (raw, won) = overconfident(60_000, 4);
        let cal = Calibrator::fit(&raw, &won);
        assert!(cal.x.len() <= MAX_POINTS && cal.x.len() == cal.y.len() && cal.x.len() > 8);
        assert!(cal.y.windows(2).all(|w| w[0] <= w[1]), "isotonic: never goes down");
        assert!(cal.x.windows(2).all(|w| w[0] <= w[1]));
        for said in [0.2f64, 0.5, 0.7, 0.9] {
            assert!((cal.apply(said) - said * said).abs() < 0.04, "{said}: {}", cal.apply(said));
        }
    }

    #[test]
    fn calibrating_shrinks_the_gap_between_what_was_said_and_what_happened() {
        let (raw, won) = overconfident(40_000, 9);
        let cal = Calibrator::fit(&raw[..20_000], &won[..20_000]);
        let (test_raw, test_won) = (&raw[20_000..], &won[20_000..]);
        let before: Vec<f64> = test_raw.iter().map(|&r| f64::from(r)).collect();
        let after: Vec<f64> = test_raw.iter().map(|&r| cal.apply(f64::from(r))).collect();
        let (ece_before, _) = reliability(&before, test_won);
        let (ece_after, bins) = reliability(&after, test_won);
        assert!(ece_before > 0.1 && ece_after < 0.03, "{ece_before} -> {ece_after}");
        assert!(brier(&after, test_won) < brier(&before, test_won));
        assert!(bins.as_array().is_some_and(|b| !b.is_empty() && b.iter().all(|x| x["n"].as_u64().unwrap_or(0) > 0)));
    }

    #[test]
    fn an_empty_calibrator_only_keeps_the_number_between_zero_and_one() {
        let none = Calibrator::default();
        assert_eq!((none.apply(0.4), none.apply(1.3), none.apply(-0.2)), (0.4, 1.0, 0.0));
        assert_eq!(none.apply(f64::NAN), 0.0);
        assert_eq!(Calibrator::fit(&[], &[]), Calibrator::default());
    }

    #[test]
    fn beyond_the_ends_the_line_stays_flat_and_a_perfect_head_is_left_alone() {
        let raw: Vec<f32> = (0..2000).map(|i| (i % 100) as f32 / 100.0).collect();
        let won: Vec<f32> = raw.iter().map(|&r| f32::from(r >= 0.5)).collect();
        let cal = Calibrator::fit(&raw, &won);
        assert_eq!(cal.apply(-5.0), f64::from(cal.y[0]));
        assert_eq!(cal.apply(9.0), f64::from(cal.y[cal.y.len() - 1]));
        assert!(cal.apply(0.2) < 0.05 && cal.apply(0.8) > 0.95, "{} {}", cal.apply(0.2), cal.apply(0.8));
    }

    #[test]
    fn the_saved_line_reads_back_the_same() {
        let (raw, won) = overconfident(5000, 2);
        let cal = Calibrator::fit(&raw, &won);
        let back: Calibrator = serde_json::from_str(&serde_json::to_string(&cal).expect("save")).expect("load");
        assert_eq!(cal, back);
        assert_eq!(cal.apply(0.63), back.apply(0.63));
    }
}
