//! Which vector instructions this processor has, asked once at run time.
//!
//! The hot loops of the tree learners (rust/src/trade/ev.rs, rust/src/candle/multi.rs) are compiled twice: once for
//! AVX2 and once for any processor. Both copies do the same arithmetic in the same order (no fused multiply-add), so
//! they give the same numbers to the bit; the AVX2 copy is only faster. `SQUIDWINGS_SIMD=off` keeps the plain copy,
//! for a comparison or a processor that misreports what it has.

use std::sync::OnceLock;

/// True when the AVX2 copies of the hot loops may run on this processor.
pub fn avx2() -> bool {
    static FOUND: OnceLock<bool> = OnceLock::new();
    *FOUND.get_or_init(|| {
        if std::env::var("SQUIDWINGS_SIMD").is_ok_and(|v| v.trim().eq_ignore_ascii_case("off")) {
            return false;
        }
        detected()
    })
}

#[cfg(target_arch = "x86_64")]
fn detected() -> bool {
    std::arch::is_x86_feature_detected!("avx2")
}

#[cfg(not(target_arch = "x86_64"))]
fn detected() -> bool {
    false
}
