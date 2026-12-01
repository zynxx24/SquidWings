//! Direction (`TextClassifier`) and recognition (`TextRecognizer`, `CTCLabelDecode`) of cropped
//! lines, as RapidOCR does them (rapidocr/ch_ppocr_cls, rapidocr/ch_ppocr_rec).

use serde::Serialize;

use super::det::normalized_chw;
use super::image::Bgr;

pub const CLS_SHAPE: (usize, usize) = (48, 192);
pub const CLS_BATCH: usize = 6;
pub const CLS_THRESH: f32 = 0.9;
pub const REC_HEIGHT: usize = 48;
pub const REC_WIDTH: usize = 320;
pub const REC_BATCH: usize = 6;

/// One line's words as RapidOCR groups them, with the CTC columns each letter came from.
#[derive(Serialize, Clone, Default, Debug)]
pub struct WordInfo {
    pub words: Vec<String>,
    pub word_cols: Vec<Vec<usize>>,
    pub cjk: Vec<bool>,
    pub line_txt_len: f64,
    pub confs: Vec<f64>,
}

#[derive(Clone, Debug)]
pub struct Recognized {
    pub text: String,
    pub score: f64,
    pub words: WordInfo,
}

/// The order RapidOCR batches crops in: by width over height, narrowest first.
pub fn by_ratio(crops: &[Bgr]) -> Vec<usize> {
    let mut order: Vec<usize> = (0..crops.len()).collect();
    order.sort_by(|&a, &b| ratio(&crops[a]).total_cmp(&ratio(&crops[b])));
    order
}

fn ratio(img: &Bgr) -> f64 {
    img.width as f64 / img.height as f64
}

/// A crop resized to `height` keeping its proportions (at most `width` wide), normalised, padded
/// with zeros to `width`. Channels first.
pub fn resize_pad(img: &Bgr, height: usize, width: usize) -> Vec<f32> {
    let wanted = (height as f64 * ratio(img)).ceil() as usize;
    let resized_w = wanted.min(width).max(1);
    let resized = img.resize(resized_w, height);
    let plane = normalized_chw(&resized);
    let mut out = vec![0.0f32; 3 * height * width];
    for c in 0..3 {
        for y in 0..height {
            let src = c * height * resized_w + y * resized_w;
            let dst = c * height * width + y * width;
            out[dst..dst + resized_w].copy_from_slice(&plane[src..src + resized_w]);
        }
    }
    out
}

/// `CTCLabelDecode`: per time step the most likely class; repeats and blanks dropped. `probs` is
/// (steps, classes) for one line; `characters` has the blank first and the space last.
pub fn ctc_decode(probs: &[f32], steps: usize, classes: usize, characters: &[String], line_txt_len: f64) -> Recognized {
    let mut text = String::new();
    let mut confs = Vec::new();
    let mut cols = Vec::new();
    let mut previous = usize::MAX;
    for t in 0..steps {
        let row = &probs[t * classes..(t + 1) * classes];
        let (idx, prob) =
            row.iter().enumerate().fold((0, f32::MIN), |best, (i, &p)| if p > best.1 { (i, p) } else { best });
        if idx != 0 && idx != previous {
            text.push_str(characters.get(idx).map_or("", String::as_str));
            confs.push(round5(prob as f64));
            cols.push(t);
        }
        previous = idx;
    }
    let score = if confs.is_empty() { 0.0 } else { round5(confs.iter().sum::<f64>() / confs.len() as f64) };
    let mut words = word_info(&text, &cols);
    words.line_txt_len = line_txt_len;
    words.confs = if confs.is_empty() { vec![0.0] } else { confs };
    Recognized { text, score, words }
}

fn round5(x: f64) -> f64 {
    let scaled = x * 1e5;
    let r = scaled.round();
    (if (scaled - scaled.trunc()).abs() == 0.5 { 2.0 * (scaled / 2.0).round() } else { r }) / 1e5
}

fn is_cjk(ch: char) -> bool {
    ('\u{4e00}'..='\u{9fff}').contains(&ch)
        || ('\u{3000}'..='\u{303f}').contains(&ch)
        || ('\u{ff00}'..='\u{ffef}').contains(&ch)
}

/// `get_word_info`: letters grouped into words, split at spaces, at a change between CJK and other
/// letters, and where the gap between two letters' columns is more than 5.
fn word_info(text: &str, cols: &[usize]) -> WordInfo {
    let chars: Vec<char> = text.chars().collect();
    if cols.is_empty() || chars.len() != cols.len() {
        return WordInfo::default();
    }
    let mut width = vec![0usize; cols.len()];
    for i in 1..cols.len() {
        width[i] = cols[i] - cols[i - 1];
    }
    width[0] = (if is_cjk(chars[0]) { 3 } else { 2 }).min(cols[0]);
    let mut info = WordInfo::default();
    let (mut word, mut word_cols) = (String::new(), Vec::new());
    let mut state: Option<bool> = None;
    let flush = |info: &mut WordInfo, word: &mut String, word_cols: &mut Vec<usize>, state: Option<bool>| {
        if !word.is_empty() {
            info.words.push(std::mem::take(word));
            info.word_cols.push(std::mem::take(word_cols));
            info.cjk.push(state.unwrap_or(false));
        }
    };
    for (i, &ch) in chars.iter().enumerate() {
        if ch.is_whitespace() {
            flush(&mut info, &mut word, &mut word_cols, state);
            continue;
        }
        let c_state = is_cjk(ch);
        if state.is_none() {
            state = Some(c_state);
        }
        if state != Some(c_state) || width[i] > 5 {
            flush(&mut info, &mut word, &mut word_cols, state);
            state = Some(c_state);
        }
        word.push(ch);
        word_cols.push(cols[i]);
    }
    flush(&mut info, &mut word, &mut word_cols, state);
    info
}

#[cfg(test)]
mod tests {
    use super::*;

    fn chars() -> Vec<String> {
        ["blank", "a", "b", "c", " "].iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn ctc_drops_repeats_and_blanks() {
        // steps: a a blank a b space c
        let picks = [1, 1, 0, 1, 2, 4, 3];
        let mut probs = vec![0.0f32; picks.len() * 5];
        for (t, &k) in picks.iter().enumerate() {
            probs[t * 5 + k] = 0.9;
        }
        let out = ctc_decode(&probs, picks.len(), 5, &chars(), 10.0);
        assert_eq!(out.text, "aab c");
        assert_eq!(out.words.words, vec!["aab".to_string(), "c".to_string()]);
        assert_eq!(out.words.word_cols, vec![vec![0, 3, 4], vec![6]]);
        assert!((out.score - 0.9).abs() < 1e-6);
    }
}
