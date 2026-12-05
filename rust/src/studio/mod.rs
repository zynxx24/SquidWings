//! The Studio's render engine in Rust (`squidwings studio ...`), ported from
//! addons/studio/engine/sqengine.c with the same scene file, options, progress lines and pixels:
//!
//!   studio video SCENE [--threads N] [--mem MB]      raw RGBA frames on stdout, for ffmpeg to encode
//!   studio still SCENE OUT.png --times a,b,c [--scale S] [--cols C] [--threads N] [--mem MB]
//!   studio audio SCENE                               mixes the audio clips into the WAV the scene names
//!   studio blocks FILE / studio patch FILE EDITS     the no-code editor's view of a code video project
//!   studio info                                      version and CPU count
//!
//! Lighter than the C engine on the same work: per-layer passes cover the layer's box, unchanged
//! frames are not drawn twice, video clips decode ahead on their own threads and close when their
//! layer ends, and frames are converted and written while the next one is drawn.

// The drawing functions keep sqengine.c's parameter lists, so the port reads side by side with it.
#![allow(clippy::too_many_arguments)]

mod anim;
mod blocks;
mod frame;
mod geom;
mod num;
mod raster;
mod scene;
mod text;
mod ttf;
mod video;
mod yuv;

use std::io::{Read, Write};
use std::process::ExitCode;
use std::sync::Arc;
use std::sync::mpsc::sync_channel;

use scene::Scene;

pub const VERSION: &str = "2.0.0";

/// An error that ends the run with the code sqengine.c used.
pub struct Fail(pub u8, pub String);

fn fail<T>(code: u8, msg: impl Into<String>) -> Result<T, Fail> {
    Err(Fail(code, msg.into()))
}

#[derive(Default)]
struct Opts {
    pix: yuv::Pix,
    threads: usize,
    mem_mb: f64,
    scale: f64,
    cols: usize,
    times: Option<String>,
    out: Option<String>,
}

fn cpu_count() -> usize {
    std::thread::available_parallelism().map_or(1, |n| n.get())
}

fn parse_opts(args: &[String]) -> Opts {
    let mut o = Opts { scale: 1.0, ..Opts::default() };
    let mut i = 0;
    while i < args.len() {
        let next = args.get(i + 1);
        match (args[i].as_str(), next) {
            ("--threads", Some(v)) => {
                o.threads = num::atoi(v).max(0) as usize;
                i += 1;
            }
            ("--mem", Some(v)) => {
                o.mem_mb = num::atof(v);
                i += 1;
            }
            ("--scale", Some(v)) => {
                o.scale = num::atof(v);
                i += 1;
            }
            ("--cols", Some(v)) => {
                o.cols = num::atoi(v).max(0) as usize;
                i += 1;
            }
            ("--times", Some(v)) => {
                o.times = Some(v.clone());
                i += 1;
            }
            ("--pix", Some(v)) => {
                o.pix = yuv::Pix::parse(v).unwrap_or_default();
                i += 1;
            }
            (a, _) if o.out.is_none() && !a.starts_with('-') => o.out = Some(a.to_string()),
            _ => {}
        }
        i += 1;
    }
    if o.threads == 0 {
        o.threads = cpu_count();
    }
    o.threads = o.threads.min(256);
    o
}

/// `squidwings studio ...`: the exit code and message sqengine.c gave.
pub fn main(args: &[String]) -> ExitCode {
    match run(args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(Fail(code, msg)) => {
            eprintln!("sqengine: {msg}");
            ExitCode::from(code)
        }
    }
}

fn run(args: &[String]) -> Result<(), Fail> {
    let Some(mode) = args.first().map(String::as_str) else {
        eprintln!(
            "usage: squidwings studio video|still|audio SCENE [OUT.png] [--threads N] [--mem MB] [--times a,b] [--scale S] [--cols C] [--pix rgba|yuv420p|nv12]\n\
             \x20      squidwings studio blocks FILE.html|css|json|tsx  editable blocks, one JSON object a line\n\
             \x20      squidwings studio patch FILE EDITS               apply start/len/old/new edits\n\
             \x20      squidwings studio info"
        );
        return fail(2, "missing mode");
    };
    match mode {
        "info" => {
            println!("sqengine {VERSION} cpus={} engine=rust", cpu_count());
            Ok(())
        }
        "blocks" => match args.get(1) {
            Some(file) => blocks::blocks(file),
            None => fail(2, "blocks FILE"),
        },
        "patch" => match (args.get(1), args.get(2)) {
            (Some(file), Some(edits)) => blocks::patch(file, edits),
            _ => fail(2, "patch FILE EDITS"),
        },
        "video" | "still" | "audio" => {
            let Some(path) = args.get(1) else { return fail(2, "missing scene file") };
            let mut sc = Scene::load(path).map_err(|e| Fail(2, e))?;
            let o = parse_opts(&args[2..]);
            match mode {
                "video" => video(&mut sc, &o),
                "still" => still(&mut sc, &o),
                _ => audio(&sc),
            }
        }
        other => fail(2, format!("unknown mode {other}")),
    }
}

/// Close the clips no later moment will show (every time still to come is past the layer's end).
fn close_finished(sc: &mut Scene, next_t: f64) {
    for i in 0..sc.layers.len() {
        if let Some(v) = sc.layers[i].video
            && next_t >= sc.layers[i].end
        {
            sc.videos[v].close();
        }
    }
}

fn video(sc: &mut Scene, o: &Opts) -> Result<(), Fail> {
    let w = if sc.out_w > 0 { sc.out_w } else { sc.w } as usize;
    let h = if sc.out_h > 0 { sc.out_h } else { sc.h } as usize;
    let bytes = w * h * 4;
    let pix = o.pix;
    if pix != yuv::Pix::Rgba && (w % 2 == 1 || h % 2 == 1) {
        return fail(2, format!("--pix {pix:?} needs an even size, not {w}x{h}"));
    }
    // the frame being written while the next is drawn, and the one being drawn
    let mut engine = frame::setup(sc, w, h, o.threads, o.mem_mb, 2.0 * bytes as f64).map_err(|e| Fail(3, e))?;
    let frames = ((sc.duration * sc.fps).round() as i64).max(1);
    let (tx, rx) = sync_channel::<Arc<Vec<u8>>>(1);
    // Three stages side by side: the engine draws a frame, a thread makes the YUV of the one before, and
    // another writes the one before that, with the written buffers coming back to be filled again.
    let (ready, to_write) = sync_channel::<Arc<Vec<u8>>>(2);
    let (spent, reuse) = std::sync::mpsc::channel::<Vec<u8>>();
    let converter = std::thread::spawn(move || {
        for frame in rx {
            let out = if pix == yuv::Pix::Rgba {
                frame
            } else {
                let mut buffer = reuse.try_recv().unwrap_or_else(|_| vec![0u8; pix.bytes(w, h)]);
                yuv::convert(&frame, w, h, pix, &mut buffer);
                drop(frame);
                Arc::new(buffer)
            };
            if ready.send(out).is_err() {
                return;
            }
        }
    });
    let writer = std::thread::spawn(move || -> std::io::Result<()> {
        let stdout = std::io::stdout();
        let mut out = stdout.lock();
        for frame in to_write {
            out.write_all(&frame)?;
            if let Ok(buffer) = Arc::try_unwrap(frame) {
                let _ = spent.send(buffer);
            }
        }
        out.flush()
    });
    let mut cur: Arc<Vec<u8>> = Arc::new(vec![0u8; bytes]);
    let mut result = Ok(());
    for f in 0..frames {
        let t = f as f64 / sc.fps;
        if engine.render(sc, t) {
            if Arc::get_mut(&mut cur).is_none() {
                cur = Arc::new(vec![0u8; bytes]);
            }
            engine.to_rgba8(Arc::get_mut(&mut cur).expect("a buffer of our own"));
        }
        close_finished(sc, (f + 1) as f64 / sc.fps);
        if tx.send(Arc::clone(&cur)).is_err() {
            result = fail(4, format!("the encoder stopped reading (frame {f})"));
            break;
        }
        eprintln!("frame {} {frames}", f + 1);
    }
    drop(tx);
    let _ = converter.join();
    match writer.join() {
        Ok(Ok(())) => result,
        _ => result.and(fail(4, "the encoder stopped reading")),
    }
}

fn still(sc: &mut Scene, o: &Opts) -> Result<(), Fail> {
    let Some(out) = &o.out else { return fail(2, "still needs an output .png path") };
    let mut times: Vec<f64> = o
        .times
        .as_deref()
        .map_or(Vec::new(), |s| s.split(',').filter(|t| !t.is_empty()).take(256).map(num::atof).collect());
    if times.is_empty() {
        times.push(0.0);
    }
    let nt = times.len();
    let w = (f64::from(sc.w) * o.scale).round().max(1.0) as usize;
    let h = (f64::from(sc.h) * o.scale).round().max(1.0) as usize;
    let cols = if o.cols > 0 { o.cols } else { nt.min(4) };
    let rows = nt.div_ceil(cols);
    let gap = if nt > 1 { 8 } else { 0 };
    let (sw, shh) = (cols * w + (cols - 1) * gap, rows * h + (rows - 1) * gap);
    let mut engine = frame::setup(sc, w, h, o.threads, o.mem_mb, (sw * shh * 4) as f64).map_err(|e| Fail(3, e))?;
    let mut sheet = vec![0u8; sw * shh * 4];
    for p in sheet.chunks_exact_mut(4) {
        p.copy_from_slice(&[24, 24, 24, 255]);
    }
    let mut one = vec![0u8; w * h * 4];
    for (i, &t) in times.iter().enumerate() {
        if engine.render(sc, t) {
            engine.to_rgba8(&mut one);
        }
        let later = times[i + 1..].iter().copied().fold(f64::INFINITY, f64::min);
        close_finished(sc, later);
        let (ox, oy) = ((i % cols) * (w + gap), (i / cols) * (h + gap));
        for y in 0..h {
            let at = ((oy + y) * sw + ox) * 4;
            sheet[at..at + w * 4].copy_from_slice(&one[y * w * 4..(y + 1) * w * 4]);
        }
    }
    image::save_buffer(out, &sheet, sw as u32, shh as u32, image::ExtendedColorType::Rgba8)
        .map_err(|_| Fail(4, format!("cannot write {out}")))?;
    eprintln!("sqengine: wrote {out} ({sw}x{shh}, {nt} frame{})", if nt == 1 { "" } else { "s" });
    Ok(())
}

/// Read until `buf` is full or the stream ends; the bytes read.
fn read_full(r: &mut impl Read, buf: &mut [u8]) -> usize {
    let mut got = 0;
    while got < buf.len() {
        match r.read(&mut buf[got..]) {
            Ok(0) | Err(_) => break,
            Ok(n) => got += n,
        }
    }
    got
}

fn audio(sc: &Scene) -> Result<(), Fail> {
    let Some(out) = &sc.audio_out else { return fail(2, "scene has no audio line") };
    let rate = if sc.audio_rate > 0 { sc.audio_rate } else { 48000 };
    let total = ((sc.duration * f64::from(rate)).ceil() as i64).max(1) as usize;
    let mut mix = vec![0.0f32; total * 2];
    const CHUNK: usize = 4096;
    let mut bytes = vec![0u8; CHUNK * 8];
    for (c, cl) in sc.clips.iter().enumerate() {
        let spawned =
            video::shell(&cl.cmd).stdin(std::process::Stdio::null()).stdout(std::process::Stdio::piped()).spawn();
        let mut child = match spawned {
            Ok(child) => child,
            Err(_) => {
                eprintln!("sqengine: cannot start audio decoder {c}");
                continue;
            }
        };
        let mut pipe = child.stdout.take().expect("piped stdout");
        let clip_end = (cl.start + cl.length).min(sc.duration);
        let mut pos = (cl.start * f64::from(rate)).round() as i64;
        let end = (clip_end * f64::from(rate)).round() as i64;
        let keys = if cl.keys.keys.is_empty() { None } else { Some(&cl.keys) };
        loop {
            let got = read_full(&mut pipe, &mut bytes) / 8;
            if got == 0 {
                break;
            }
            let mut i = 0;
            while i < got && pos < end {
                if pos >= 0 {
                    let t = pos as f64 / f64::from(rate);
                    let local = t - cl.start;
                    let mut v = f64::from(match keys {
                        Some(k) => k.num(t, cl.volume as f32),
                        None => cl.volume as f32,
                    });
                    if cl.fade_in > 0.0 && local < cl.fade_in {
                        v *= local / cl.fade_in;
                    }
                    if cl.fade_out > 0.0 && clip_end - t < cl.fade_out {
                        v *= ((clip_end - t) / cl.fade_out).max(0.0);
                    }
                    if v < 0.0 {
                        v = 0.0;
                    }
                    let sample = |k: usize| f32::from_le_bytes(bytes[k * 4..k * 4 + 4].try_into().expect("4 bytes"));
                    let p = pos as usize * 2;
                    if p + 1 < mix.len() {
                        mix[p] += (f64::from(sample(i * 2)) * v) as f32;
                        mix[p + 1] += (f64::from(sample(i * 2 + 1)) * v) as f32;
                    }
                }
                i += 1;
                pos += 1;
            }
            if pos >= end {
                break;
            }
        }
        drop(pipe);
        let _ = child.wait();
        eprintln!("audio {} {}", c + 1, sc.clips.len());
    }
    let data = total * 2 * 2;
    let mut wav = Vec::with_capacity(44 + data);
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&((36 + data) as u32).to_le_bytes());
    wav.extend_from_slice(b"WAVEfmt ");
    wav.extend_from_slice(&16u32.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes());
    wav.extend_from_slice(&2u16.to_le_bytes());
    wav.extend_from_slice(&(rate as u32).to_le_bytes());
    wav.extend_from_slice(&(rate as u32 * 4).to_le_bytes());
    wav.extend_from_slice(&4u16.to_le_bytes());
    wav.extend_from_slice(&16u16.to_le_bytes());
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&(data as u32).to_le_bytes());
    for &m in &mix {
        let v = raster::clampf(m, -1.0, 1.0);
        let s = (if v < 0.0 { v * 32768.0 } else { v * 32767.0 }).round_ties_even() as i16;
        wav.extend_from_slice(&s.to_le_bytes());
    }
    std::fs::write(out, wav).map_err(|_| Fail(4, format!("cannot write {out}")))
}
