//! Python's arithmetic where ported code must give the same float to the last bit.

/// `sum()` of floats as CPython 3.12+ computes it: Neumaier's compensated summation, left to right.
pub fn sum<I: IntoIterator<Item = f64>>(values: I) -> f64 {
    let (mut total, mut carry) = (0.0f64, 0.0f64);
    for x in values {
        let t = total + x;
        if total.abs() >= x.abs() {
            carry += (total - t) + x;
        } else {
            carry += (x - t) + total;
        }
        total = t;
    }
    if carry != 0.0 && carry.is_finite() {
        total += carry;
    }
    total
}

#[cfg(test)]
mod tests {
    #[test]
    fn matches_python_sum() {
        assert_eq!(super::sum([0.1; 10]), 1.0);
        assert_eq!(super::sum([1e16, 1.0, -1e16]), 1.0);
        assert_eq!(super::sum([]), 0.0);
    }
}
