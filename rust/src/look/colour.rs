//! Colour maths for the picture map: sRGB to CIE Lab (D65), plain Indonesian names, hex, and the
//! WCAG contrast ratio between two colours.

/// sRGB 0..255 to linear light 0..1.
fn linear(c: f64) -> f64 {
    let c = c / 255.0;
    if c <= 0.04045 { c / 12.92 } else { ((c + 0.055) / 1.055).powf(2.4) }
}

/// CIE Lab under D65 from sRGB 0..255: L 0..100, a green to red, b blue to yellow.
pub fn lab(rgb: [f64; 3]) -> [f64; 3] {
    let (r, g, b) = (linear(rgb[0]), linear(rgb[1]), linear(rgb[2]));
    let x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047;
    let y = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    let z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883;
    let f = |t: f64| if t > 0.008856 { t.cbrt() } else { 7.787 * t + 16.0 / 116.0 };
    let (fx, fy, fz) = (f(x), f(y), f(z));
    [116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)]
}

/// Distance between two Lab colours (CIE76): about 2 is the smallest a person notices.
pub fn delta(a: [f64; 3], b: [f64; 3]) -> f64 {
    ((a[0] - b[0]).powi(2) + (a[1] - b[1]).powi(2) + (a[2] - b[2]).powi(2)).sqrt()
}

pub fn chroma(lab: [f64; 3]) -> f64 {
    lab[1].hypot(lab[2])
}

pub fn hex(rgb: [f64; 3]) -> String {
    let c = |v: f64| v.round().clamp(0.0, 255.0) as u8;
    format!("#{:02x}{:02x}{:02x}", c(rgb[0]), c(rgb[1]), c(rgb[2]))
}

/// WCAG relative luminance.
fn luminance(rgb: [f64; 3]) -> f64 {
    0.2126 * linear(rgb[0]) + 0.7152 * linear(rgb[1]) + 0.0722 * linear(rgb[2])
}

/// WCAG contrast ratio, 1 to 21.
pub fn contrast(a: [f64; 3], b: [f64; 3]) -> f64 {
    let (la, lb) = (luminance(a), luminance(b));
    (la.max(lb) + 0.05) / (la.min(lb) + 0.05)
}

/// A plain Indonesian name a person would use: hue family, then tua (dark), muda (light) or pudar
/// (greyish). Greys by lightness; brown and cream for dark and pale oranges.
pub fn name(lab: [f64; 3]) -> String {
    let [l, a, b] = lab;
    let c = chroma(lab);
    if c < 8.0 {
        return match l {
            l if l < 12.0 => "hitam",
            l if l < 35.0 => "abu tua",
            l if l < 65.0 => "abu-abu",
            l if l < 92.0 => "abu muda",
            _ => "putih",
        }
        .to_string();
    }
    let hue = b.atan2(a).to_degrees().rem_euclid(360.0);
    // Lab hue angles of everyday colours: red about 40, orange 65, yellow 95, green 140, teal 200,
    // sky 235, blue 300, purple 330, pink 350.
    let family = match hue {
        h if h < 20.0 => "merah muda",
        h if h < 50.0 => "merah",
        h if h < 80.0 => "oranye",
        h if h < 110.0 => "kuning",
        h if h < 135.0 => "hijau kekuningan",
        h if h < 195.0 => "hijau",
        h if h < 230.0 => "toska",
        h if h < 300.0 => "biru",
        h if h < 335.0 => "ungu",
        _ => "merah muda",
    };
    if matches!(family, "oranye" | "kuning") {
        if c < 30.0 && l > 75.0 {
            return "krem".to_string();
        }
        if family == "oranye" && l < 50.0 {
            return if l < 28.0 { "cokelat tua" } else { "cokelat" }.to_string();
        }
    }
    if family == "merah muda" {
        // Pink is a light red; a dark one is simply red.
        return if l < 45.0 { "merah tua" } else { "merah muda" }.to_string();
    }
    // Saturated blue and purple are dark by nature: (0, 0, 255) has L 32.
    let dark = if matches!(family, "biru" | "ungu") { 25.0 } else { 30.0 };
    let shade = if l < dark {
        " tua"
    } else if l > 72.0 && c < 50.0 {
        " muda"
    } else {
        ""
    };
    let dull = if c < 20.0 && shade.is_empty() { " pudar" } else { "" };
    format!("{family}{shade}{dull}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_people_use() {
        let named = |r: f64, g: f64, b: f64| name(lab([r, g, b]));
        assert_eq!(named(0.0, 0.0, 0.0), "hitam");
        assert_eq!(named(255.0, 255.0, 255.0), "putih");
        assert_eq!(named(128.0, 128.0, 128.0), "abu-abu");
        assert_eq!(named(220.0, 30.0, 30.0), "merah");
        assert_eq!(named(30.0, 60.0, 200.0), "biru");
        assert_eq!(named(20.0, 30.0, 80.0), "biru tua");
        assert_eq!(named(40.0, 160.0, 60.0), "hijau");
        assert_eq!(named(250.0, 220.0, 40.0), "kuning");
        assert_eq!(named(120.0, 70.0, 30.0), "cokelat");
        assert_eq!(named(240.0, 225.0, 200.0), "krem");
        assert_eq!(named(245.0, 140.0, 30.0), "oranye");
        assert_eq!(named(135.0, 206.0, 235.0), "biru muda");
        assert_eq!(named(255.0, 182.0, 193.0), "merah muda");
        assert_eq!(named(128.0, 0.0, 128.0), "ungu");
        assert_eq!(named(130.0, 20.0, 20.0), "merah tua");
    }

    #[test]
    fn contrast_matches_wcag() {
        assert!((contrast([0.0; 3], [255.0; 3]) - 21.0).abs() < 1e-9);
        assert!((contrast([118.0; 3], [255.0; 3]) - 4.54).abs() < 0.01);
        assert_eq!(hex([255.0, 128.4, 0.0]), "#ff8000");
    }
}
