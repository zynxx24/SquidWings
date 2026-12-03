//! What a ported tool returns: Python's JSON-like values, with int and float kept apart (`0` and `0.0`
//! print differently to the model), and the float maths Python does with its errors.

/// A tool's answer as Python builds it.
#[derive(Clone, Debug, PartialEq)]
pub enum Value {
    None,
    Bool(bool),
    Int(i64),
    /// An integer made from a float (`math.ceil`, `round(x)`), possibly beyond i64: Python's `int(x)`.
    IntF(f64),
    Float(f64),
    Str(String),
    List(Vec<Value>),
    Map(Vec<(String, Value)>),
    /// The caller's own argument number `n`, handed back unchanged (Python returned the object it got).
    Echo(usize),
}

impl Value {
    pub fn map(pairs: Vec<(&str, Value)>) -> Value {
        Value::Map(pairs.into_iter().map(|(k, v)| (k.to_string(), v)).collect())
    }

    pub fn str(text: impl Into<String>) -> Value {
        Value::Str(text.into())
    }

    pub fn opt_float(value: Option<f64>) -> Value {
        value.map_or(Value::None, Value::Float)
    }
}

/// A failed Python operation: the message `str(exc)` gives, which is all a tool reports.
pub type Fail = String;

/// Python 3.14's wording (3.12 said "float division by zero"); the venv runs 3.14.
pub const ZERO_DIVISION: &str = "division by zero";

/// `a / b` for floats, with Python's ZeroDivisionError.
pub fn div(a: f64, b: f64) -> Result<f64, Fail> {
    if b == 0.0 { Err(ZERO_DIVISION.into()) } else { Ok(a / b) }
}

/// `a ** b` for floats as CPython's float_pow does it: 0 to a negative power and overflow raise, and a
/// negative base to a fractional power gives a complex number, which every caller here turns into a
/// float and fails on.
pub fn pow(a: f64, b: f64) -> Result<f64, Fail> {
    if b == 0.0 {
        return Ok(1.0);
    }
    if a.is_nan() {
        return Ok(if b == 0.0 { 1.0 } else { a });
    }
    if b.is_nan() {
        return Ok(if a == 1.0 { 1.0 } else { b });
    }
    if a == 0.0 && b < 0.0 && b.is_finite() {
        return Err("zero to a negative power".into());
    }
    if a < 0.0 && a.is_finite() && b.is_finite() && b.fract() != 0.0 {
        return Err(COMPLEX.into());
    }
    let out = a.powf(b);
    if out.is_infinite() && a.is_finite() && b.is_finite() {
        return Err("(34, 'Numerical result out of range')".into());
    }
    Ok(out)
}

/// What `float(z)` says about the complex result of a negative base to a fractional power.
pub const COMPLEX: &str = "float() argument must be a string or a real number, not 'complex'";

/// Python's `round(x)` and `math.ceil(x)` refuse infinities and NaN.
fn integral(value: f64) -> Result<Value, Fail> {
    if value.is_nan() {
        Err("cannot convert float NaN to integer".into())
    } else if value.is_infinite() {
        Err("cannot convert float infinity to integer".into())
    } else {
        Ok(Value::IntF(value + 0.0)) // a Python int has no negative zero
    }
}

/// `round(x)`: half to even, an int.
pub fn round_int(value: f64) -> Result<Value, Fail> {
    integral(value.round_ties_even())
}

/// `math.ceil(x)`: an int.
pub fn ceil(value: f64) -> Result<Value, Fail> {
    integral(value.ceil())
}

/// `round(x, digits)`.
pub fn round(value: f64, digits: usize) -> f64 {
    crate::pytext::round(value, digits)
}

/// `max(x, 0)`: x unless 0 is larger (NaN stays).
pub fn max0(value: f64) -> f64 {
    if 0.0 > value { 0.0 } else { value }
}

/// `min(a, b)`: a unless b is smaller.
pub fn min(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_float_rules() {
        assert_eq!(pow(0.0, -1.0).unwrap_err(), "zero to a negative power");
        assert_eq!(pow(-8.0, 0.5).unwrap_err(), COMPLEX);
        assert_eq!(pow(-2.0, 3.0), Ok(-8.0));
        assert!(pow(10.0, 400.0).is_err());
        assert_eq!(pow(f64::NAN, 0.0), Ok(1.0));
        assert_eq!(round_int(2.5), Ok(Value::IntF(2.0)));
        assert!(ceil(f64::INFINITY).is_err());
        assert_eq!(div(1.0, 0.0).unwrap_err(), ZERO_DIVISION);
    }
}
