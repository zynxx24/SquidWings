//! Test trades followed candle by candle (addons/trading/quant/ai_trading.py): each open test trade is walked over the M5 bars
//! that came after it opened until it reaches its stop, its target or the end of its hold.
//!
//! Bars are bid prices, as the EA sends them. A buy opens at the ask and closes at the bid; a sell opens at the bid and closes at
//! the ask (bid + spread), the same way the memory labels each plan (memory.outcomes). When the stop and the target are both inside
//! one bar the stop counts, since the bar does not say which came first. A bar that opens beyond the stop fills at its open (a gap
//! loses more than the stop); a bar that opens beyond the target fills at the target (a gap is never counted as extra profit).
//! When the market is shut at the end of the hold (a weekend), the trade closes at the first price after it, by the same rules.

use serde::Deserialize;
use serde_json::{Value, json};

#[derive(Clone, Debug, Deserialize)]
pub struct TestTrade {
    pub id: String,
    /// 1 buy, -1 sell
    pub side: i8,
    pub entry: f64,
    pub sl: f64,
    pub tp: f64,
    /// when it opened (seconds): bars that open before this are not part of it
    pub opened: f64,
    /// the end of the hold (seconds): the trade closes at the close of the last bar that ends by then
    pub until: f64,
    #[serde(default)]
    pub spread: f64,
    /// the ATR at entry in price units, for the excursions in ATR (0: not reported)
    #[serde(default)]
    pub atr: f64,
}

#[derive(Clone, Copy, Debug, Deserialize)]
pub struct Bar {
    pub t: f64,
    pub o: f64,
    pub h: f64,
    pub l: f64,
    pub c: f64,
}

/// Where one trade stands after `bars` (bar_s seconds each, in time order).
pub fn follow(trade: &TestTrade, bars: &[Bar], bar_s: f64) -> Value {
    let side = if trade.side >= 0 { 1.0 } else { -1.0 };
    let exit_cost = if side > 0.0 { 0.0 } else { trade.spread }; // what closing adds to the bid: nothing for a buy, the spread for a sell
    let risk = (trade.entry - trade.sl).abs();
    let (mut best, mut worst) = (0.0_f64, 0.0_f64); // the most the trade was up and down, in price
    let mut seen = 0usize;
    let mut last_price = None;
    for bar in bars.iter().filter(|b| b.t >= trade.opened) {
        let (lo, hi, open) = (bar.l + exit_cost, bar.h + exit_cost, bar.o + exit_cost);
        if bar.t >= trade.until {
            let (status, price) = if side * (open - trade.sl) <= 0.0 {
                ("sl", open)
            } else if side * (open - trade.tp) >= 0.0 {
                ("tp", trade.tp)
            } else {
                ("time", open)
            };
            let (up, down) = (side * (open - trade.entry), side * (trade.entry - open));
            return closed(trade, status, price, bar.t, seen, risk, best.max(up), worst.max(down));
        }
        seen += 1;
        let (up, down) =
            if side > 0.0 { (hi - trade.entry, trade.entry - lo) } else { (trade.entry - lo, hi - trade.entry) };
        best = best.max(up);
        worst = worst.max(down);
        let stop_hit = if side > 0.0 { lo <= trade.sl } else { hi >= trade.sl };
        let target_hit = if side > 0.0 { hi >= trade.tp } else { lo <= trade.tp };
        let ends = bar.t + bar_s;
        if stop_hit {
            let gapped = if side > 0.0 { open < trade.sl } else { open > trade.sl };
            return closed(trade, "sl", if gapped { open } else { trade.sl }, ends, seen, risk, best, worst);
        }
        if target_hit {
            return closed(trade, "tp", trade.tp, ends, seen, risk, best, worst);
        }
        last_price = Some(bar.c + exit_cost);
        if ends >= trade.until {
            return closed(trade, "time", bar.c + exit_cost, ends, seen, risk, best, worst);
        }
    }
    let mut out = excursions(trade, seen, best, worst);
    out["status"] = json!("open");
    if let Some(price) = last_price {
        out["price"] = json!(price);
        out["r_now"] = json!(r_of(trade, price, risk));
    }
    out
}

fn r_of(trade: &TestTrade, price: f64, risk: f64) -> f64 {
    let side = if trade.side >= 0 { 1.0 } else { -1.0 };
    if risk > 0.0 { side * (price - trade.entry) / risk } else { 0.0 }
}

fn excursions(trade: &TestTrade, seen: usize, best: f64, worst: f64) -> Value {
    let in_atr = |v: f64| if trade.atr > 0.0 { json!((v / trade.atr * 1000.0).round() / 1000.0) } else { Value::Null };
    json!({"id": trade.id, "bars": seen, "best_atr": in_atr(best), "worst_atr": in_atr(worst)})
}

#[allow(clippy::too_many_arguments)]
fn closed(
    trade: &TestTrade,
    status: &str,
    price: f64,
    at: f64,
    seen: usize,
    risk: f64,
    best: f64,
    worst: f64,
) -> Value {
    let mut out = excursions(trade, seen, best, worst);
    out["status"] = json!(status);
    out["exit"] = json!(price);
    out["exit_at"] = json!(at);
    out["r"] = json!((r_of(trade, price, risk) * 1000.0).round() / 1000.0);
    out
}

/// `squidwings trade follow`: {"bar_s": 300, "trades": [...], "bars": [...]} on stdin, {"trades": [...]} out.
pub fn follow_all(text: &str) -> Result<Value, String> {
    #[derive(Deserialize)]
    struct Input {
        #[serde(default = "five_minutes")]
        bar_s: f64,
        trades: Vec<TestTrade>,
        bars: Vec<Bar>,
    }
    fn five_minutes() -> f64 {
        300.0
    }
    let input: Input = serde_json::from_str(text).map_err(|e| format!("masukan follow tidak terbaca: {e}"))?;
    let mut bars = input.bars;
    bars.sort_by(|a, b| a.t.total_cmp(&b.t));
    Ok(json!({"trades": input.trades.iter().map(|t| follow(t, &bars, input.bar_s)).collect::<Vec<_>>()}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bar(t: f64, o: f64, h: f64, l: f64, c: f64) -> Bar {
        Bar { t, o, h, l, c }
    }

    fn buy() -> TestTrade {
        TestTrade {
            id: "a".into(),
            side: 1,
            entry: 100.0,
            sl: 98.0,
            tp: 104.0,
            opened: 0.0,
            until: 3000.0,
            spread: 0.2,
            atr: 2.0,
        }
    }

    fn sell() -> TestTrade {
        TestTrade { id: "b".into(), side: -1, entry: 100.0, sl: 102.0, tp: 96.0, ..buy() }
    }

    #[test]
    fn a_buy_reaches_its_target_and_earns_target_over_risk() {
        let out = follow(&buy(), &[bar(0.0, 100.0, 101.0, 99.5, 100.5), bar(300.0, 100.5, 104.5, 100.0, 104.0)], 300.0);
        assert_eq!(out["status"], "tp");
        assert_eq!(out["r"], 2.0);
        assert_eq!(out["exit_at"], 600.0);
        assert_eq!(out["bars"], 2);
        assert_eq!(out["best_atr"], 2.25);
    }

    #[test]
    fn stop_and_target_in_one_bar_count_as_the_stop() {
        let out = follow(&buy(), &[bar(0.0, 100.0, 105.0, 97.0, 101.0)], 300.0);
        assert_eq!(out["status"], "sl");
        assert_eq!(out["r"], -1.0);
    }

    #[test]
    fn a_sell_closes_at_the_ask_so_the_spread_moves_its_stop_and_target() {
        // the bid's high 101.85 is an ask of 102.05: the stop at 102 is touched
        let stopped = follow(&sell(), &[bar(0.0, 100.0, 101.85, 99.0, 100.0)], 300.0);
        assert_eq!(stopped["status"], "sl");
        // the bid's low 95.9 is an ask of 96.1: the target at 96 is not reached yet
        let short = follow(&sell(), &[bar(0.0, 100.0, 100.5, 95.9, 96.5)], 300.0);
        assert_eq!(short["status"], "open");
        assert_eq!(short["price"], 96.7);
    }

    #[test]
    fn the_hold_ends_at_the_close_of_the_last_bar_inside_it() {
        let t = TestTrade { until: 600.0, ..buy() };
        let out = follow(
            &t,
            &[
                bar(0.0, 100.0, 101.0, 99.0, 100.5),
                bar(300.0, 100.5, 101.0, 99.5, 101.0),
                bar(600.0, 101.0, 105.0, 101.0, 105.0),
            ],
            300.0,
        );
        assert_eq!(out["status"], "time");
        assert_eq!(out["exit"], 101.0);
        assert_eq!(out["r"], 0.5);
    }

    #[test]
    fn a_hold_that_ends_while_the_market_is_shut_closes_at_the_first_price_after_it() {
        let friday = bar(0.0, 100.0, 101.0, 99.0, 100.5);
        let t = TestTrade { until: 600.0, ..buy() };
        assert_eq!(follow(&t, &[friday], 300.0)["status"], "open", "no price after the hold yet");
        let quiet = follow(&t, &[friday, bar(9000.0, 101.0, 109.0, 90.0, 100.0)], 300.0);
        assert_eq!(
            (&quiet["status"], &quiet["exit"], &quiet["exit_at"]),
            (&json!("time"), &json!(101.0), &json!(9000.0))
        );
        let fell = follow(&t, &[friday, bar(9000.0, 96.0, 97.0, 95.0, 96.0)], 300.0);
        assert_eq!((&fell["status"], &fell["r"]), (&json!("sl"), &json!(-2.0)));
        let rose = follow(&t, &[friday, bar(9000.0, 108.0, 109.0, 107.0, 108.0)], 300.0);
        assert_eq!((&rose["status"], &rose["r"]), (&json!("tp"), &json!(2.0)));
        let never_seen = follow(&t, &[bar(9000.0, 100.0, 101.0, 99.0, 100.0)], 300.0);
        assert_eq!(never_seen["status"], "time");
    }

    #[test]
    fn a_gap_through_the_stop_fills_at_the_open_and_a_gap_through_the_target_at_the_target() {
        let gap_down = follow(&buy(), &[bar(0.0, 97.0, 97.5, 96.0, 97.0)], 300.0);
        assert_eq!(gap_down["exit"], 97.0);
        assert_eq!(gap_down["r"], -1.5);
        let gap_up = follow(&buy(), &[bar(0.0, 106.0, 107.0, 105.0, 106.0)], 300.0);
        assert_eq!(gap_up["status"], "tp");
        assert_eq!(gap_up["exit"], 104.0);
    }

    #[test]
    fn bars_before_the_entry_are_not_part_of_the_trade_and_an_open_trade_says_where_it_is() {
        let t = TestTrade { opened: 300.0, ..buy() };
        let out = follow(&t, &[bar(0.0, 100.0, 120.0, 80.0, 100.0), bar(300.0, 100.0, 101.0, 99.0, 101.0)], 300.0);
        assert_eq!(out["status"], "open");
        assert_eq!(out["bars"], 1);
        assert_eq!(out["r_now"], 0.5);
        assert_eq!(follow(&t, &[], 300.0)["bars"], 0);
    }

    #[test]
    fn the_command_reads_trades_and_bars_in_any_order() {
        let text = r#"{"bar_s": 300, "trades": [{"id": "x", "side": 1, "entry": 100, "sl": 98, "tp": 104, "opened": 0, "until": 9000}],
                       "bars": [{"t": 300, "o": 100, "h": 104.2, "l": 100, "c": 104}, {"t": 0, "o": 100, "h": 101, "l": 97.9, "c": 100}]}"#;
        let out = follow_all(text).expect("follow");
        assert_eq!(out["trades"][0]["status"], "sl", "the bar at 0 comes first once sorted");
        assert!(follow_all("{}").is_err());
    }
}
