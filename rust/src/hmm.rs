//! A Gaussian HMM with diagonal covariance: Baum-Welch training and the causal forward filter, ported
//! from addons/trading/quant/hmm.py step for step (same initialisation from quantile bins of the first
//! feature, same scaling, same floor on transitions and variances, same stopping rule). Python's loops
//! took 27 of the 28 seconds of a 12,000-bar backtest.

use serde::{Deserialize, Serialize};

const MIN_VAR: f64 = 1e-6;

#[derive(Serialize, Deserialize, Clone)]
pub struct Model {
    pub pi: Vec<f64>,
    #[serde(rename = "A")]
    pub a: Vec<Vec<f64>>,
    pub mu: Vec<Vec<f64>>,
    pub var: Vec<Vec<f64>>,
}

/// Python's `sum()` of floats (compensated, Neumaier, since 3.12), so the numbers match hmm.py's.
fn sum(values: impl Iterator<Item = f64>) -> f64 {
    let (mut total, mut fix) = (0.0f64, 0.0f64);
    for v in values {
        let t = total + v;
        fix += if total.abs() >= v.abs() { (total - t) + v } else { (v - t) + total };
        total = t;
    }
    total + fix
}

impl Model {
    fn log_pdf(&self, x: &[f64], j: usize) -> f64 {
        let mut s = 0.0;
        for (d, &v) in x.iter().enumerate() {
            let var = self.var[j][d];
            s += -0.5 * ((2.0 * std::f64::consts::PI * var).ln() + (v - self.mu[j][d]).powi(2) / var);
        }
        s
    }

    fn init(data: &[Vec<f64>], k: usize) -> Self {
        let (t_len, dims) = (data.len(), data[0].len());
        let mut order: Vec<usize> = (0..t_len).collect();
        order.sort_by(|&a, &b| data[a][0].total_cmp(&data[b][0]));
        let chunk = (t_len / k).max(1);
        let (mut mu, mut var) = (Vec::new(), Vec::new());
        for j in 0..k {
            let end = if j < k - 1 { ((j + 1) * chunk).min(t_len) } else { t_len };
            let idx = &order[(j * chunk).min(t_len)..end.max((j * chunk).min(t_len))];
            let rows: Vec<&Vec<f64>> =
                if idx.is_empty() { vec![&data[0]] } else { idx.iter().map(|&t| &data[t]).collect() };
            let n = rows.len() as f64;
            let m: Vec<f64> = (0..dims).map(|d| sum(rows.iter().map(|r| r[d])) / n).collect();
            let v: Vec<f64> = (0..dims)
                .map(|d| {
                    let pv = if rows.len() > 1 { sum(rows.iter().map(|r| (r[d] - m[d]).powi(2))) / n } else { 1.0 };
                    pv.max(MIN_VAR)
                })
                .collect();
            mu.push(m);
            var.push(v);
        }
        Self { pi: vec![1.0 / k as f64; k], a: vec![vec![1.0 / k as f64; k]; k], mu, var }
    }

    fn forward(&self, log_b: &[Vec<f64>]) -> (Vec<Vec<f64>>, Vec<f64>) {
        let k = self.pi.len();
        let t_len = log_b.len();
        let mut alpha = vec![vec![0.0; k]; t_len];
        let mut c = vec![0.0; t_len];
        for j in 0..k {
            alpha[0][j] = self.pi[j] * log_b[0][j].exp();
        }
        for t in 0..t_len {
            if t > 0 {
                for j in 0..k {
                    let s = sum((0..k).map(|i| alpha[t - 1][i] * self.a[i][j]));
                    alpha[t][j] = s * log_b[t][j].exp();
                }
            }
            let total = sum(alpha[t].iter().copied());
            c[t] = if total == 0.0 { 1e-300 } else { total };
            for value in alpha[t].iter_mut() {
                *value /= c[t];
            }
        }
        (alpha, c)
    }

    fn backward(&self, log_b: &[Vec<f64>], c: &[f64]) -> Vec<Vec<f64>> {
        let k = self.pi.len();
        let t_len = log_b.len();
        let mut beta = vec![vec![1.0; k]; t_len];
        for t in (0..t_len.saturating_sub(1)).rev() {
            for i in 0..k {
                let s = sum((0..k).map(|j| self.a[i][j] * log_b[t + 1][j].exp() * beta[t + 1][j]));
                beta[t][i] = s / c[t + 1];
            }
        }
        beta
    }

    fn log_b(&self, data: &[Vec<f64>]) -> Vec<Vec<f64>> {
        let k = self.pi.len();
        data.iter().map(|x| (0..k).map(|j| self.log_pdf(x, j)).collect()).collect()
    }

    /// `GaussianHMM.fit`. The index loops mirror hmm.py line for line, so the sums run in its order.
    #[allow(clippy::needless_range_loop)]
    pub fn fit(data: &[Vec<f64>], k: usize, iters: usize) -> Result<Self, String> {
        if data.is_empty() || data[0].is_empty() || k == 0 || data.iter().any(|r| r.len() != data[0].len()) {
            return Err("data HMM kosong atau tidak rata".into());
        }
        let (t_len, dims) = (data.len(), data[0].len());
        let mut model = Self::init(data, k);
        let mut prev_ll = f64::NEG_INFINITY;
        for _ in 0..iters {
            let log_b = model.log_b(data);
            let (alpha, c) = model.forward(&log_b);
            let beta = model.backward(&log_b, &c);
            let ll = -sum(c.iter().map(|ci| ci.ln()));
            let mut gamma = vec![vec![0.0; k]; t_len];
            for t in 0..t_len {
                let norm = sum((0..k).map(|j| alpha[t][j] * beta[t][j]));
                let norm = if norm == 0.0 { 1.0 } else { norm };
                for j in 0..k {
                    gamma[t][j] = alpha[t][j] * beta[t][j] / norm;
                }
            }
            let mut xi_sum = vec![vec![0.0; k]; k];
            let mut tmp = vec![vec![0.0; k]; k];
            for t in 0..t_len.saturating_sub(1) {
                let mut denom = 0.0;
                for i in 0..k {
                    for j in 0..k {
                        let v = alpha[t][i] * model.a[i][j] * log_b[t + 1][j].exp() * beta[t + 1][j];
                        tmp[i][j] = v;
                        denom += v;
                    }
                }
                let denom = if denom == 0.0 { 1.0 } else { denom };
                for i in 0..k {
                    for j in 0..k {
                        xi_sum[i][j] += tmp[i][j] / denom;
                    }
                }
            }
            model.pi = gamma[0].clone();
            for i in 0..k {
                let row = sum((0..t_len.saturating_sub(1)).map(|t| gamma[t][i]));
                let row = if row == 0.0 { 1.0 } else { row };
                for j in 0..k {
                    model.a[i][j] = (xi_sum[i][j] / row).max(1e-6);
                }
                let s = sum(model.a[i].iter().copied());
                for value in model.a[i].iter_mut() {
                    *value /= s;
                }
            }
            for j in 0..k {
                let w = sum((0..t_len).map(|t| gamma[t][j]));
                let w = if w == 0.0 { 1e-9 } else { w };
                for d in 0..dims {
                    let m = sum((0..t_len).map(|t| gamma[t][j] * data[t][d])) / w;
                    let v = sum((0..t_len).map(|t| gamma[t][j] * (data[t][d] - m).powi(2))) / w;
                    model.mu[j][d] = m;
                    model.var[j][d] = v.max(MIN_VAR);
                }
            }
            if (ll - prev_ll).abs() < 1e-4 {
                break;
            }
            prev_ll = ll;
        }
        Ok(model)
    }

    /// `GaussianHMM.filter`: P(state_t | obs_0..t) for every t.
    pub fn filter(&self, data: &[Vec<f64>]) -> Vec<Vec<f64>> {
        if data.is_empty() {
            return Vec::new();
        }
        self.forward(&self.log_b(data)).0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn two_clear_regimes_are_found_and_filtered() {
        let data: Vec<Vec<f64>> =
            (0..400)
                .map(|t| {
                    if (t / 50) % 2 == 0 {
                        vec![0.0 + (t % 7) as f64 * 0.01]
                    } else {
                        vec![5.0 + (t % 5) as f64 * 0.01]
                    }
                })
                .collect();
        let model = Model::fit(&data, 2, 25).unwrap();
        let low = if model.mu[0][0] < model.mu[1][0] { 0 } else { 1 };
        let post = model.filter(&data);
        assert!(post[10][low] > 0.99 && post[60][low] < 0.01);
        assert!((post[10].iter().sum::<f64>() - 1.0).abs() < 1e-9);
    }
}
