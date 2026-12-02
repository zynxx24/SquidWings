//! Video clips through ffmpeg pipes (sqengine.c's video_frame), with two changes:
//!
//! * a thread per open clip reads the next frames while the engine draws, so decoding and drawing
//!   overlap (the C engine read a frame only when it needed it, leaving the decoder idle meanwhile);
//! * a clip whose layer has ended is closed at once (the C engine kept every decoder it had started,
//!   with its frame buffer, until the export ended).
//!
//! The command is the shell line renderer.py wrote, run the way popen ran it.

use std::io::Read;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::sync::mpsc::{Receiver, SyncSender, TryRecvError, sync_channel};

/// Frames read ahead per clip, beyond the one being shown and the one being filled.
const AHEAD: usize = 1;

struct Decoder {
    child: Child,
    frames: Receiver<Vec<u8>>,
    spare: SyncSender<Vec<u8>>,
}

impl Drop for Decoder {
    fn drop(&mut self) {
        // Dropping the receiver ends the reader thread at its next send; it then drops the pipe,
        // so ffmpeg stops on a broken pipe even where the shell did not hand over to it.
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

pub struct Video {
    pub id: String,
    pub w: usize,
    pub h: usize,
    pub t0: f64,
    cmd: String,
    /// In a mutex only so the scene can be shared with the drawing threads (they never touch it).
    decoder: Mutex<Option<Decoder>>,
    next: i64,
    pub have: i64,
    ended: bool,
    pub buf: Vec<u8>,
}

/// The command line as popen ran it: through the system shell.
pub fn shell(cmd: &str) -> Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let mut c = Command::new("cmd");
        c.raw_arg("/c").raw_arg(cmd);
        c
    }
    #[cfg(not(windows))]
    {
        let mut c = Command::new("/bin/sh");
        c.arg("-c").arg(format!("exec {cmd}"));
        c
    }
}

impl Video {
    pub fn new(id: &str, w: usize, h: usize, t0: f64, cmd: String) -> Video {
        Video {
            id: id.to_string(),
            w,
            h,
            t0,
            cmd,
            decoder: Mutex::new(None),
            next: 0,
            have: -1,
            ended: false,
            buf: Vec::new(),
        }
    }

    pub fn bytes(&self) -> usize {
        self.w * self.h * 4
    }

    /// The frame index the timeline time t asks for.
    pub fn wanted(&self, t: f64, fps: f64) -> i64 {
        (((t - self.t0) * fps + 1e-6).floor() as i64).max(0)
    }

    fn start(&mut self) -> bool {
        let bytes = self.bytes();
        let spawned = shell(&self.cmd).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::inherit()).spawn();
        let mut child = match spawned {
            Ok(child) => child,
            Err(_) => {
                eprintln!("sqengine: cannot start decoder for {}", self.id);
                self.ended = true;
                return false;
            }
        };
        let Some(mut out) = child.stdout.take() else {
            self.ended = true;
            return false;
        };
        let (tx, frames) = sync_channel::<Vec<u8>>(AHEAD);
        let (spare, spares) = sync_channel::<Vec<u8>>(AHEAD + 2);
        std::thread::spawn(move || {
            loop {
                let mut buf = match spares.try_recv() {
                    Ok(buf) => buf,
                    Err(TryRecvError::Empty) => vec![0u8; bytes],
                    Err(TryRecvError::Disconnected) => return,
                };
                if out.read_exact(&mut buf).is_err() || tx.send(buf).is_err() {
                    return;
                }
            }
        });
        *self.dec() = Some(Decoder { child, frames, spare });
        self.next = 0;
        true
    }

    /// video_frame: make `buf` the frame for time t. False when there is none (yet).
    pub fn frame(&mut self, t: f64, fps: f64) -> bool {
        let want = self.wanted(t, fps);
        if want == self.have {
            return true;
        }
        if self.ended && want > self.have {
            return self.have >= 0;
        }
        if self.dec().is_none() && (self.cmd.is_empty() || self.ended || !self.start()) {
            return false;
        }
        if want < self.next - 1 && self.have >= 0 {
            return true;
        }
        while self.next <= want {
            let got = match self.dec().as_ref() {
                Some(dec) => dec.frames.recv().map(|frame| (frame, dec.spare.clone())),
                None => break,
            };
            match got {
                Ok((frame, spare)) => {
                    let old = std::mem::replace(&mut self.buf, frame);
                    if !old.is_empty() {
                        let _ = spare.try_send(old);
                    }
                    self.have = self.next;
                    self.next += 1;
                }
                Err(_) => {
                    self.ended = true;
                    *self.dec() = None;
                }
            }
        }
        self.have >= 0
    }

    /// The clip will not be shown again: stop its decoder and give its memory back.
    pub fn close(&mut self) {
        if self.dec().is_some() || !self.buf.is_empty() {
            *self.dec() = None;
            self.buf = Vec::new();
            self.ended = true;
            self.have = -1;
        }
    }

    #[cfg(test)]
    pub fn is_open(&mut self) -> bool {
        self.dec().is_some()
    }

    fn dec(&mut self) -> &mut Option<Decoder> {
        self.decoder.get_mut().unwrap_or_else(std::sync::PoisonError::into_inner)
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn frames_come_in_order_and_the_last_one_stays() {
        // Three 1x1 frames from printf: 1,2,3 as the red byte.
        let cmd = r"printf '\001\000\000\377\002\000\000\377\003\000\000\377'".to_string();
        let mut v = Video::new("v0", 1, 1, 0.0, cmd);
        assert!(v.frame(0.0, 1.0));
        assert_eq!(v.buf[0], 1);
        assert!(v.frame(2.0, 1.0));
        assert_eq!(v.buf[0], 3);
        assert!(v.frame(5.0, 1.0));
        assert_eq!(v.buf[0], 3);
        v.close();
        assert!(!v.is_open() && v.buf.is_empty());
        let mut none = Video::new("v1", 1, 1, 0.0, "exit 1".into());
        assert!(!none.frame(0.0, 1.0));
    }
}
