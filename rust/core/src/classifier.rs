//! Port of brain/classifier/keyword_rules.py, pattern_matcher.py, confidence_scorer.py, continuation.py and the
//! rule-based part of intent_classifier.py: which kind of task a message asks for, how hard it looks, and
//! whether it is only a "lanjut". The regular expressions run on pyre.rs (Python's own engine, ported), text is
//! lowered with Python's `str.lower` rules (pytext::lower) and scores are rounded with Python's `round`, so every
//! answer is the old Python one. The model fallback for uncertain messages stays with the model client.

use crate::pyre::{IGNORECASE, Regex};
use crate::pytext;
use std::sync::OnceLock;
use unicode_normalization::UnicodeNormalization;

/// `TaskType` values, in the order the Python enum lists them.
pub const CODE: &str = "code";
pub const MATH: &str = "math";
pub const ACTIVITY: &str = "activity";
pub const SCHOOL_TASK: &str = "school_task";
pub const GENERATE_IMG: &str = "generate_img";
pub const REASON: &str = "reason";
pub const MULTIMODAL: &str = "multimodal";

/// KEYWORD_RULES, in the dict's order: (task, [(keyword, weight)]).
const KEYWORD_RULES: [(&str, &[(&str, f64)]); 7] = [
    (
        CODE,
        &[
            ("buatkan kode", 0.95),
            ("buat kode", 0.95),
            ("tulis kode", 0.95),
            ("coding", 0.9),
            ("program", 0.5),
            ("script", 0.85),
            ("fungsi", 0.7),
            ("class", 0.4),
            ("debug", 0.9),
            ("fix bug", 0.9),
            ("refactor", 0.85),
            ("implementasi", 0.8),
            ("api", 0.5),
            ("database", 0.6),
            ("frontend", 0.7),
            ("backend", 0.7),
            ("kode", 0.8),
            ("python", 0.8),
            ("javascript", 0.8),
            ("typescript", 0.8),
            ("bug", 0.8),
            ("stack trace", 0.9),
            ("pytest", 0.9),
            ("commit", 0.7),
            ("repository", 0.6),
            ("write code", 0.95),
            ("create function", 0.9),
            ("implement", 0.8),
            ("code review", 0.85),
            ("algorithm", 0.8),
            ("syntax", 0.7),
            ("compile", 0.75),
            ("deploy", 0.6),
        ],
    ),
    (
        MATH,
        &[
            ("hitung", 0.9),
            ("kalkulasi", 0.9),
            ("rumus", 0.85),
            ("persamaan", 0.85),
            ("matematika", 0.95),
            ("aljabar", 0.9),
            ("geometri", 0.9),
            ("statistik", 0.85),
            ("probabilitas", 0.85),
            ("integral", 0.9),
            ("turunan", 0.9),
            ("limit", 0.35),
            ("matriks", 0.85),
            ("vektor", 0.8),
            ("calculate", 0.9),
            ("equation", 0.85),
            ("formula", 0.85),
            ("derivative", 0.9),
            ("integral", 0.9),
            ("solve for x", 0.95),
            ("trigonometry", 0.9),
        ],
    ),
    (
        SCHOOL_TASK,
        &[
            ("soal", 0.85),
            ("ujian", 0.9),
            ("pelajaran", 0.8),
            ("tugas sekolah", 0.95),
            ("pr ", 0.7),
            ("kerjakan", 0.6),
            ("jawab soal", 0.9),
            ("materi", 0.6),
            ("bab ", 0.5),
            ("latihan", 0.7),
            ("kuis", 0.8),
            ("ulangan", 0.85),
            ("homework", 0.9),
            ("exam", 0.85),
            ("quiz", 0.8),
            ("assignment", 0.85),
            ("school", 0.6),
            ("lesson", 0.6),
            ("textbook", 0.7),
        ],
    ),
    (
        GENERATE_IMG,
        &[
            ("gambar", 0.8),
            ("buat gambar", 0.95),
            ("generate gambar", 0.95),
            ("ilustrasi", 0.85),
            ("logo", 0.7),
            ("foto", 0.6),
            ("generate image", 0.95),
            ("create image", 0.95),
            ("draw", 0.8),
            ("illustration", 0.85),
            ("picture", 0.7),
        ],
    ),
    (
        REASON,
        &[
            ("pikirkan", 0.8),
            ("analisis", 0.8),
            ("analisa", 0.8),
            ("evaluasi", 0.75),
            ("pertimbangkan", 0.7),
            ("bandingkan", 0.7),
            ("pro dan kontra", 0.85),
            ("mengapa", 0.5),
            ("kenapa", 0.5),
            ("argumentasi", 0.85),
            ("analyze", 0.8),
            ("evaluate", 0.75),
            ("compare", 0.7),
            ("pros and cons", 0.85),
            ("reasoning", 0.9),
            ("think about", 0.7),
            ("argue", 0.7),
        ],
    ),
    (
        MULTIMODAL,
        &[
            ("lihat gambar ini", 0.95),
            ("analisis gambar", 0.9),
            ("dengarkan", 0.9),
            ("video ini", 0.9),
            ("audio ini", 0.9),
            ("transkripsi", 0.85),
            ("look at this image", 0.95),
            ("analyze this image", 0.9),
            ("transcribe", 0.85),
            ("this video", 0.8),
            ("this audio", 0.8),
            ("what do you see", 0.85),
        ],
    ),
    (
        ACTIVITY,
        &[
            ("jelaskan", 0.5),
            ("ceritakan", 0.5),
            ("bantuan", 0.4),
            ("tolong", 0.3),
            ("bagaimana", 0.3),
            ("apa itu", 0.4),
            ("ringkasan", 0.5),
            ("terjemahkan", 0.6),
            ("resume", 0.5),
            ("explain", 0.5),
            ("help", 0.3),
            ("how to", 0.4),
            ("what is", 0.4),
            ("summarize", 0.6),
            ("translate", 0.6),
        ],
    ),
];

const PREFIXES: &str = "me|mem|men|meng|meny|di|ter|ber|pe|pem|pen|peng|peny";
const SUFFIXES: &str = "nya|kan|an|i|lah|ku|mu|s";
const MIN_AFFIX_LENGTH: usize = 5;

/// pattern_matcher.PATTERNS: (pattern, task, confidence), searched with IGNORECASE.
const PATTERNS: [(&str, &str, f64); 23] = [
    (
        r#"\b(?:buat|buatkan|bikin|bikinin|tulis|tuliskan|generate|create|write)\s+(?:(?:an?|the|sebuah|satu)\s+)?(?:\w+\s+)?(?:kode|code|program|script|fungsi|function|class)\b"#,
        CODE,
        0.95,
    ),
    (r#"(?:debug|fix|perbaiki)\s+(?:bug|error|kode|code)"#, CODE, 0.9),
    (r#"(?:refactor|optimize|optimasi)\s+(?:kode|code)"#, CODE, 0.85),
    ("```\\w+\\n", CODE, 0.8),
    (
        r#"(?:^|[\s`'"(/])[\w./-]+\.(?:py|js|ts|tsx|jsx|go|rs|java|cpp|html|css|sh|sql|json|ya?ml|toml|md)\b"#,
        CODE,
        0.75,
    ),
    (r#"\b(?:buat|buatkan|tulis|ubah|edit|hapus|baca)\s+(?:file|berkas)\b"#, CODE, 0.8),
    (r#"\b(?:jalankan|run)\s+(?:test|tests|tes|pytest|script|kode)\b"#, CODE, 0.85),
    (r#"\bgit\s+\w+|\bpull request\b"#, CODE, 0.85),
    (r#"(?:hitung|calculate|solve)\s+.+(?:=|persamaan|equation)"#, MATH, 0.9),
    (r#"\d\s*[\+\*\^]\s*\d|\d\s+[\-\/]\s+\d"#, MATH, 0.7),
    (r#"\b(?:integral|turunan|derivative)\b|∫|∑|∏|\blim(?:it)?\s*[\(_]|\blimit\s+\w+\s*(?:->|→|mendekati)"#, MATH, 0.9),
    (r#"\b(?:sin|cos|tan|log|ln)\s*\("#, MATH, 0.85),
    (r#"(?:jawab|kerjakan|selesaikan)\s+(?:soal|pertanyaan|tugas)"#, SCHOOL_TASK, 0.9),
    (r#"(?:soal\s+(?:nomor|no)?\s*\d+)"#, SCHOOL_TASK, 0.85),
    (r#"(?:ujian|ulangan|kuis|quiz)\s+(?:tentang|about|materi)"#, SCHOOL_TASK, 0.85),
    (
        r#"(?:buat|buatkan|bikin|generate|create|make|draw)\s+(?:(?:an?|sebuah)\s+)?(?:gambar|image|foto|picture|ilustrasi|illustration)"#,
        GENERATE_IMG,
        0.95,
    ),
    (
        r#"(?:desain|design|buat|buatkan|bikin|create|make)\s+(?:(?:an?|sebuah)\s+)?(?:logo|banner|poster|icon|ikon)"#,
        GENERATE_IMG,
        0.85,
    ),
    (r#"(?:lihat|analisis|analyze)\s+(?:gambar|image|foto|picture)\s+(?:ini|this)"#, MULTIMODAL, 0.9),
    (r#"(?:dengar|listen|transkripsi|transcribe)\s+(?:audio|suara|rekaman)"#, MULTIMODAL, 0.9),
    (r#"(?:tonton|watch)\s+(?:video|rekaman)\s+(?:ini|this)"#, MULTIMODAL, 0.9),
    (r#"(?:analisis|analyze|evaluasi|evaluate)\s+(?:mendalam|deep|detail)"#, REASON, 0.85),
    (r#"(?:bandingkan|compare)\s+.+(?:dan|and|dengan|with)"#, REASON, 0.75),
    (r#"(?:pro\s+(?:dan|and)\s+kontra|pros?\s+(?:dan|and)\s+cons?)"#, REASON, 0.9),
];

const MULTI_STEP: &str = r"\b(?:dan juga|serta|kemudian|lalu|also|then|and also)\b";
const COMPLEX: &str =
    r"\b(?:complex|kompleks|advanced|lanjutan|optimi[sz]e|optimasi|architecture|arsitektur|deep dive|mendalam)\b";
const MADE_IN_CODE: &str = r"(?<![a-z0-9])(?:landing\s*page|website|web|webapp|halaman|page|ui|ux|dashboard|css|html|svg|frontend|komponen|component|aplikasi|app|slide|slides|pptx|powerpoint|presentasi|figma|wireframe|mockup|template)(?![a-z0-9])";
const EXISTING_IMAGE: &str = r"(?<![a-z0-9])(?:(?:gambar|foto|image|picture|screenshot|logo)(?:nya)?\s+(?:ini|itu|tersebut|this|that|saya|aku|ku)|di\s+(?:pdf|dokumen|file)|dari\s+(?:gambar|foto)|baca|read|edit|ubah|crop|resize|kompres|compress|hapus\s+background|remove\s+background|perbaiki|analisis|jelaskan)(?![a-z0-9])";

const CONTINUATION_ALIASES: [&str; 19] = [
    "continue",
    "continew",
    "cont",
    "go on",
    "keep going",
    "next",
    "lanjut",
    "lanjutkan",
    "terusin",
    "sambung",
    "terus",
    "teruskan",
    "gas",
    "ok lanjut",
    "oke lanjut",
    "okey lanjut",
    "okay lanjut",
    "silakan lanjut",
    "silakan lanjutkan",
];
const TRAILING_FILLERS: [&str; 16] = [
    "aja", "aj", "dong", "deh", "sih", "ya", "yah", "kah", "please", "pls", "now", "sekarang", "kak", "bro", "bang",
    "min",
];
const MAX_FILLER_STRIP: usize = 3;
pub const CONTINUATION_HINT: &str = "(Lanjutkan langkah berikutnya sesuai rencana dan konteks sebelumnya. Jangan mengulang pekerjaan yang sudah selesai.)";

/// What the classifier decided (the Python `ClassificationResult`).
#[derive(Clone, Debug, PartialEq)]
pub struct Classification {
    pub task: &'static str,
    pub confidence: f64,
    /// Task value and score, in the order the Python dict held them.
    pub all_scores: Vec<(&'static str, f64)>,
    pub matched_rules: Vec<String>,
}

struct Compiled {
    keywords: Vec<(&'static str, f64, Regex)>,
    patterns: Vec<(&'static str, f64, Regex)>,
    multi_step: Regex,
    complex: Regex,
    made_in_code: Regex,
    existing_image: Regex,
    not_word: Regex,
}

/// `re.escape` (Python 3.7+): only the characters with a meaning in a pattern, and white space.
fn re_escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len() * 2);
    for c in text.chars() {
        if "()[]{}?*+-|^$\\.&~# \t\n\r\x0b\x0c".contains(c) {
            out.push('\\');
        }
        out.push(c);
    }
    out
}

fn compiled() -> &'static Compiled {
    static ALL: OnceLock<Compiled> = OnceLock::new();
    ALL.get_or_init(|| {
        let re = |p: &str, f: u32| Regex::new(p, f).expect("classifier pattern");
        let mut keywords = Vec::new();
        for (task, rules) in KEYWORD_RULES {
            for &(keyword, weight) in rules {
                let mut body = re_escape(&pytext::lower(keyword));
                if keyword.chars().count() >= MIN_AFFIX_LENGTH && !keyword.contains(' ') {
                    body = format!("(?:{PREFIXES})?{body}(?:{SUFFIXES})?");
                }
                keywords.push((task, weight, re(&format!("(?<![a-z0-9_]){body}(?![a-z0-9_])"), 0)));
            }
        }
        Compiled {
            keywords,
            patterns: PATTERNS.iter().map(|&(p, task, conf)| (task, conf, re(p, IGNORECASE))).collect(),
            multi_step: re(MULTI_STEP, IGNORECASE),
            complex: re(COMPLEX, IGNORECASE),
            made_in_code: re(MADE_IN_CODE, 0),
            existing_image: re(EXISTING_IMAGE, 0),
            not_word: re(r"[^\w\s]", 0),
        }
    })
}

fn found(re: &Regex, chars: &[char]) -> bool {
    re.search_at(chars, 0).is_some()
}

/// `get_keyword_matches`: (task, weight) for every keyword found as a whole word in the lowered text.
pub fn keyword_matches(text: &str) -> Vec<(&'static str, f64)> {
    let lowered: Vec<char> = pytext::lower(text).chars().collect();
    compiled().keywords.iter().filter(|k| found(&k.2, &lowered)).map(|k| (k.0, k.1)).collect()
}

/// `get_pattern_matches`: (task, confidence) for every pattern found.
pub fn pattern_matches(text: &str) -> Vec<(&'static str, f64)> {
    let chars: Vec<char> = text.chars().collect();
    compiled().patterns.iter().filter(|p| found(&p.2, &chars)).map(|p| (p.0, p.1)).collect()
}

/// Python's `round(x, 3)` on a strength `1 - 2**-score`.
fn strength(score: f64) -> f64 {
    1.0 - 2.0f64.powf(-score)
}

/// `ConfidenceScorer.score`.
pub fn score(keywords: &[(&'static str, f64)], patterns: &[(&'static str, f64)]) -> Classification {
    let mut scores: Vec<(&'static str, f64)> = Vec::new();
    let mut rules = Vec::new();
    let mut add = |task: &'static str, value: f64| match scores.iter_mut().find(|s| s.0 == task) {
        Some(s) => s.1 += value,
        None => scores.push((task, 0.0 + value)),
    };
    for &(task, weight) in keywords {
        add(task, weight);
        rules.push(format!("keyword:{task}={weight:.2}"));
    }
    for &(task, conf) in patterns {
        add(task, conf * 1.5);
        rules.push(format!("pattern:{task}={conf:.2}"));
    }
    if scores.is_empty() {
        return Classification {
            task: ACTIVITY,
            confidence: 0.3,
            all_scores: vec![(ACTIVITY, 0.3)],
            matched_rules: vec!["fallback:no_matches".into()],
        };
    }
    let mut best = scores[0];
    for s in &scores[1..] {
        if s.1 > best.1 {
            best = *s;
        }
    }
    let competing = scores
        .iter()
        .filter(|s| s.0 != best.0)
        .map(|s| s.1)
        .fold(None, |m: Option<f64>, v| Some(m.map_or(v, |m| if v > m { v } else { m })));
    let competing = competing.unwrap_or(0.0);
    let s = strength(best.1);
    let confidence = if competing > 0.0 {
        let margin = ((best.1 - competing) / best.1).max(0.0);
        s * (0.65 + 0.35 * margin)
    } else {
        s
    };
    Classification {
        task: best.0,
        confidence: pytext::round(confidence.clamp(0.0, 1.0), 3),
        all_scores: scores.iter().map(|&(t, v)| (t, pytext::round(strength(v).min(1.0), 3))).collect(),
        matched_rules: rules,
    }
}

/// `not_a_new_picture`: an "image" request that is really UI work or about a picture that already exists.
pub fn not_a_new_picture(text: &str) -> bool {
    let lowered: Vec<char> = pytext::lower(text).chars().collect();
    let c = compiled();
    found(&c.made_in_code, &lowered) || found(&c.existing_image, &lowered)
}

/// `_second_choice`: the best other task, or ACTIVITY when there is none.
pub fn second_choice(result: &Classification) -> Classification {
    let mut best: Option<(&'static str, f64)> = None;
    for &(task, value) in &result.all_scores {
        if task != GENERATE_IMG && value > 0.0 && best.is_none_or(|b| value > b.1) {
            best = Some((task, value));
        }
    }
    let (task, confidence) = best.unwrap_or((ACTIVITY, result.confidence));
    let mut rules = result.matched_rules.clone();
    rules.push(format!("guard:not_a_new_picture->{task}"));
    Classification {
        task,
        confidence: pytext::round(confidence, 3),
        all_scores: result.all_scores.clone(),
        matched_rules: rules,
    }
}

/// `IntentClassifier.classify` (the rule-based pass).
pub fn classify(text: &str) -> Classification {
    if pytext::strip(text).is_empty() {
        return Classification {
            task: ACTIVITY,
            confidence: 0.0,
            all_scores: Vec::new(),
            matched_rules: vec!["empty_input".into()],
        };
    }
    let result = score(&keyword_matches(text), &pattern_matches(text));
    if result.task == GENERATE_IMG && not_a_new_picture(text) { second_choice(&result) } else { result }
}

/// `estimate_difficulty`: "easy", "medium" or "hard".
pub fn estimate_difficulty(text: &str) -> &'static str {
    let words = pytext::split(text).count();
    let chars: Vec<char> = text.chars().collect();
    let c = compiled();
    let multiple = found(&c.multi_step, &chars);
    let complex = found(&c.complex, &chars);
    if complex || words > 100 || (multiple && words > 30) {
        "hard"
    } else if multiple || words > 30 || text.contains("```") {
        "medium"
    } else {
        "easy"
    }
}

/// `normalize_input`: NFKC, lowered, punctuation as spaces, white space collapsed.
pub fn normalize_input(text: &str) -> String {
    let folded = pytext::lower(&text.nfkc().collect::<String>());
    let spaced = compiled().not_word.sub(" ", &folded, 0).unwrap_or(folded);
    pytext::split(&spaced).collect::<Vec<_>>().join(" ")
}

/// `is_continuation_input`: the whole message is only a request to go on.
pub fn is_continuation(text: &str) -> bool {
    let normal = normalize_input(text);
    let mut words: Vec<&str> = normal.split(' ').filter(|w| !w.is_empty()).collect();
    if words.is_empty() || words.len() > 6 {
        return false;
    }
    for _ in 0..MAX_FILLER_STRIP {
        match words.last() {
            Some(w) if TRAILING_FILLERS.contains(w) => {
                words.pop();
            }
            _ => break,
        }
    }
    CONTINUATION_ALIASES.contains(&words.join(" ").as_str())
}
