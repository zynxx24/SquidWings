//! The exam: how close the guesses land on bars never trained on, next to the guess without a brain.
//!
//! The per-candle numbers are candle_lm.evaluate's (closeness, error in dollars, range overlap, direction,
//! how often the close fell in the 10-90% band) so the GPT and this model read the same. Two scores are
//! added, both as a share of the brainless guess's: `band_score` for the 10% and 90% guesses (pinball
//! loss), and `loss` for all three weighted like the GPT's training loss (0.5, 1, 0.5).

use serde_json::{Value, json};

use super::Stats;
use super::gbdt::pinball;

const TAUS: [f64; 3] = [0.1, 0.5, 0.9];
const WEIGHTS: [f64; 3] = [0.5, 1.0, 0.5];
/// The middle guesses must be this much closer for `edge` (candle_lm.evaluate).
const EDGE: f64 = 0.99;
/// The 10% and 90% guesses must be this much closer for `band_edge`.
pub const BAND_EDGE: f64 = 0.98;

#[derive(Default, Clone)]
struct Sums {
    err: f64,
    err_b: f64,
    close: f64,
    close_b: f64,
    usd: f64,
    usd_b: f64,
    inband: f64,
    n: f64,
}

/// `guess(row)` gives [target][10%, 50%, 90%] for an exam row; `y[row]` the real moves; `unit[row]` one ATR in price.
pub fn exam(
    rows: &[usize],
    guess: impl Fn(usize) -> Vec<[f64; 3]>,
    y: &[Vec<f64>],
    unit: &[f64],
    stats: &Stats,
    horizon: usize,
) -> Value {
    let targets = horizon * 3;
    let mut sums = vec![Sums::default(); targets];
    let (mut band, mut band_b, mut loss, mut loss_b) = (0.0, 0.0, 0.0, 0.0);
    let mut iou = vec![0f64; horizon];
    let mut iou_b = vec![0f64; horizon];
    let mut hit = vec![0f64; horizon];
    let mut dir_n = vec![0f64; horizon];
    let mut ups = vec![0f64; horizon];
    let mut both = vec![0f64; horizon];
    for &row in rows {
        let q = guess(row);
        let yr = &y[row];
        for t in 0..targets {
            let actual = yr[t];
            if !actual.is_finite() || !unit[row].is_finite() {
                continue;
            }
            let s = &mut sums[t];
            let (err, err_b) = ((q[t][1] - actual).abs(), (stats.median[t] - actual).abs());
            s.err += err;
            s.err_b += err_b;
            s.close += (1.0 - err).max(0.0);
            s.close_b += (1.0 - err_b).max(0.0);
            s.usd += err * unit[row];
            s.usd_b += err_b * unit[row];
            s.inband += f64::from(u8::from(q[t][0] <= actual && actual <= q[t][2]));
            s.n += 1.0;
            let brainless = [stats.q10[t], stats.median[t], stats.q90[t]];
            let scale = stats.scale[t].max(1e-9);
            for j in 0..3 {
                let (p, pb) =
                    (pinball(actual - q[t][j], TAUS[j]) / scale, pinball(actual - brainless[j], TAUS[j]) / scale);
                loss += WEIGHTS[j] * p;
                loss_b += WEIGHTS[j] * pb;
                if j != 1 {
                    band += p;
                    band_b += pb;
                }
            }
        }
        for k in 0..horizon {
            let (yc, yh, yl) = (yr[k * 3], yr[k * 3 + 1], yr[k * 3 + 2]);
            if !(yc.is_finite() && yh.is_finite() && yl.is_finite()) {
                continue;
            }
            let (mc, mh, ml) = (q[k * 3][1], q[k * 3 + 1][1], q[k * 3 + 2][1]);
            let overlap = |lo: f64, hi: f64| {
                let inter = (hi.min(yh) - lo.max(yl)).max(0.0);
                inter / (hi.max(yh) - lo.min(yl)).max(1e-9)
            };
            iou[k] += overlap(ml.min(mc), mh.max(mc));
            iou_b[k] += overlap(stats.median[k * 3 + 2], stats.median[k * 3 + 1]);
            both[k] += 1.0;
            if yc != 0.0 {
                dir_n[k] += 1.0;
                hit[k] += f64::from(u8::from((mc > 0.0) == (yc > 0.0)));
                ups[k] += f64::from(u8::from(yc > 0.0));
            }
        }
    }
    let mean = |t: usize, f: fn(&Sums) -> f64| f(&sums[t]) / sums[t].n.max(1.0);
    let round = |v: f64, d: i32| (v * 10f64.powi(d)).round() / 10f64.powi(d);
    let mut per_candle = Vec::with_capacity(horizon);
    let (mut closeness_all, mut gain_all) = (0.0, 0.0);
    for k in 0..horizon {
        let avg = |f: fn(&Sums) -> f64| (0..3).map(|j| mean(k * 3 + j, f)).sum::<f64>() / 3.0;
        let (close, close_b) = (avg(|s| s.close), avg(|s| s.close_b));
        let (dn, cnt) = (dir_n[k].max(1.0), both[k].max(1.0));
        let share = ups[k] / dn;
        closeness_all += round(100.0 * close, 2);
        gain_all += round(100.0 * (close - close_b), 3);
        per_candle.push(json!({
            "candle": k + 1,
            "closeness": round(100.0 * close, 2),
            "closeness_no_brain": round(100.0 * close_b, 2),
            "gain_points": round(100.0 * (close - close_b), 3),
            "error_usd_close": round(mean(k * 3, |s| s.usd), 3),
            "error_usd_close_no_brain": round(mean(k * 3, |s| s.usd_b), 3),
            "range_overlap": round(100.0 * iou[k] / cnt, 2),
            "range_overlap_no_brain": round(100.0 * iou_b[k] / cnt, 2),
            "direction_hit": round(100.0 * hit[k] / dn, 2),
            "direction_majority": round(100.0 * share.max(1.0 - share), 2),
            "band_80_hit": round(100.0 * mean(k * 3, |s| s.inband), 1),
        }));
    }
    let rel = sums.iter().map(|s| s.err).sum::<f64>() / sums.iter().map(|s| s.err_b).sum::<f64>().max(1e-12);
    let band_score = band / band_b.max(1e-12);
    let loss_score = loss / loss_b.max(1e-12);
    let first_gain = per_candle.first().and_then(|c| c["gain_points"].as_f64()).unwrap_or(0.0);
    let edge = rel < EDGE && first_gain > 0.0;
    let band_edge = band_score <= BAND_EDGE;
    let lines: Vec<String> = per_candle
        .iter()
        .take(3)
        .map(|c| {
            format!(
                "+{}: {:.1}% ({:+.2})",
                c["candle"],
                c["closeness"].as_f64().unwrap_or(0.0),
                c["gain_points"].as_f64().unwrap_or(0.0)
            )
        })
        .collect();
    let verdict = format!(
        "{} dari tebakan tanpa otak: error {:.2}% dari error tanpa otak; kedekatan {} poin vs tanpa otak; pita 10-90%: {:.2}% dari tanpa otak{}",
        if edge { "LEBIH DEKAT" } else { "belum lebih dekat" },
        100.0 * rel,
        lines.join(", "),
        100.0 * band_score,
        if band_edge { " (teruji)" } else { "" },
    );
    let target_scores: Vec<f64> = sums.iter().map(|s| round(s.err / s.err_b.max(1e-12), 4)).collect();
    json!({
        "score": round(rel, 5),
        "target_scores": target_scores,
        "band_score": round(band_score, 5),
        "loss": round(loss_score, 5),
        "edge": edge,
        "band_edge": band_edge,
        "closeness_avg": round(closeness_all / horizon.max(1) as f64, 3),
        "gain_avg_points": round(gain_all / horizon.max(1) as f64, 3),
        "per_candle": per_candle,
        "exam_bars": sums.first().map_or(0.0, |s| s.n) as u64,
        "verdict": verdict,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stats(t: usize) -> Stats {
        Stats { median: vec![0.0; t], scale: vec![1.0; t], q10: vec![-1.0; t], q90: vec![1.0; t] }
    }

    #[test]
    fn the_brainless_guess_scores_exactly_one() {
        let y: Vec<Vec<f64>> = (0..50).map(|i| (0..6).map(|t| ((i * 7 + t) % 5) as f64 - 2.0).collect()).collect();
        let unit = vec![1.0; 50];
        let rows: Vec<usize> = (0..50).collect();
        let st = stats(6);
        let out = exam(&rows, |_| vec![[-1.0, 0.0, 1.0]; 6], &y, &unit, &st, 2);
        assert_eq!(out["score"], 1.0);
        assert_eq!(out["band_score"], 1.0);
        assert_eq!(out["loss"], 1.0);
        assert_eq!(out["edge"], false);
        assert_eq!(out["per_candle"][0]["gain_points"], 0.0);
    }

    #[test]
    fn a_perfect_guess_scores_zero_and_hits_every_direction() {
        let y: Vec<Vec<f64>> =
            (0..40).map(|i| (0..6).map(|t| (i as f64 - 20.0) * 0.1 + t as f64 * 0.01).collect()).collect();
        let unit = vec![2.0; 40];
        let rows: Vec<usize> = (0..40).collect();
        let st = stats(6);
        let out = exam(&rows, |r| y[r].iter().map(|&v| [v, v, v]).collect(), &y, &unit, &st, 2);
        assert_eq!(out["score"], 0.0);
        assert_eq!(out["edge"], true);
        assert_eq!(out["band_edge"], true);
        assert_eq!(out["per_candle"][0]["error_usd_close"], 0.0);
        assert_eq!(out["per_candle"][1]["direction_hit"], 100.0);
    }
}
