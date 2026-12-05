//! Port of brain/utils/web_terminal.py's shell and its text: the Terminal panel's shell per chat, which the
//! user types into in the web page (or inside Telegram) and the agent types into with `terminal_run`.
//!
//! * [`Shell`] starts the shell on a pty (`portable-pty`: openpty with its own session and controlling
//!   terminal on Unix, ConPTY on Windows), so one implementation serves every system and Windows no longer
//!   needs pywinpty. Reading blocks, so the caller reads from a thread of its own.
//! * [`Output`] keeps the last [`BUFFER_BYTES`] of what the shell printed, counts every byte ever read (offsets
//!   survive the trimming) and finds the invisible marker the prompt prints after each command
//!   (`ESC ] 777 ; sw-done ; <exit code> BEL`), also when a read splits it.
//! * [`clean`], [`waiting_for_password`] and [`forbidden`] answer exactly as the Python did (the patterns run on
//!   `pyre`, Python's own `re`; tests/eval_data/web_terminal_golden.json.gz).
//! * [`Shell::sudo_asking`] tells whether the program waiting at the terminal is the real sudo: on Linux, a
//!   process named sudo in the foreground process group with effective user id 0. No program the user or the
//!   agent starts can have that without sudo itself, so a fake "[sudo] password for" line never gets the saved
//!   password.

use crate::pyre;
use crate::pytext;
use portable_pty::{Child, CommandBuilder, MasterPty, PtySize, native_pty_system};
use regex::Regex;
use std::io::{ErrorKind, Read, Write};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};

/// How much of the shell's output is kept for the panel and the agent.
pub const BUFFER_BYTES: usize = 256 * 1024;
/// The marker's longest tail kept between reads: `ESC]777;sw-done;` plus a code fits in it.
const CARRY: usize = 32;

/// bash's rc file: the user's own, then the marker after every command.
pub const RC: &str = "[ -f ~/.bashrc ] && . ~/.bashrc\n\
__sw_done() { printf '\\033]777;sw-done;%s\\007' \"$1\"; }\n\
PROMPT_COMMAND=\"__sw_done \\$?${PROMPT_COMMAND:+; $PROMPT_COMMAND}\"\n";

/// PowerShell's version of [`RC`]: the same invisible marker after every command.
pub const RC_PS: &str = "if (Test-Path $PROFILE) { . $PROFILE }\n\
function global:prompt {\n  $ok = $?\n  \
$code = if ($global:LASTEXITCODE) { $global:LASTEXITCODE } elseif ($ok) { 0 } else { 1 }\n  \
$global:LASTEXITCODE = 0\n  \
[Console]::Write([char]27 + \"]777;sw-done;$code\" + [char]7)\n  \
\"PS $($executionContext.SessionState.Path.CurrentLocation)> \"\n}\n";

/// Commands the agent may not type, and why (the first that matches wins).
const FORBIDDEN: [(&str, &str); 7] = [
    (
        r"\brm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(-[a-zA-Z]*\s+)*(/|/\*|~|~/|\$HOME)(\s|$)",
        "deleting / or the home folder",
    ),
    (r"\bmkfs(\.\w+)?\b", "formatting a disk"),
    (r"\bdd\b[^|;&]*\bof=/dev/(sd|nvme|hd|vd|mmcblk)", "writing straight onto a disk"),
    (r":\(\)\s*\{\s*:\|:&\s*\};:", "a fork bomb"),
    (r"(^|[;&|]\s*)(sudo\s+)?(shutdown|reboot|poweroff|halt)\b", "turning the machine off"),
    (r">\s*/dev/(sd|nvme|hd|vd)[a-z0-9]*\b", "writing straight onto a disk"),
    (r"\bchmod\s+(-[a-zA-Z]*\s+)*-?R?\s*[0-7]*777\s+/(\s|$)", "opening every file on the system"),
];

const PASSWORD: &str = r"(\[sudo\] password for [^:]*:|[Pp]assword( for [^:]*)?:|[Kk]ata sandi[^:]*:)\s*$";

fn ansi() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    // OSC (title, the marker), CSI (colours, cursor moves), and the two-character escapes. The alternation is
    // tried in order, as in Python, and none of it depends on what `\s` or `\b` mean.
    RE.get_or_init(|| {
        Regex::new(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]").expect("ansi pattern")
    })
}

fn password() -> &'static pyre::Regex {
    static RE: OnceLock<pyre::Regex> = OnceLock::new();
    RE.get_or_init(|| pyre::Regex::new(PASSWORD, 0).expect("password pattern"))
}

fn forbidden_rules() -> &'static [(pyre::Regex, &'static str)] {
    static RULES: OnceLock<Vec<(pyre::Regex, &'static str)>> = OnceLock::new();
    RULES.get_or_init(|| {
        FORBIDDEN
            .iter()
            .map(|(pattern, why)| (pyre::Regex::new(pattern, 0).expect("forbidden pattern"), *why))
            .collect()
    })
}

/// Terminal bytes as plain text: no colours, no cursor moves, no carriage-return redraws (a progress bar
/// rewrites its line with `\r`; only its last version stays).
pub fn clean(raw: &[u8]) -> String {
    let text = String::from_utf8_lossy(raw);
    let text = ansi().replace_all(&text, "").replace("\r\n", "\n");
    text.split('\n').map(|line| line.rsplit('\r').next().unwrap_or_default()).collect::<Vec<_>>().join("\n")
}

/// Whether the last line of terminal text is a password prompt (the last 200 characters, trailing space
/// dropped, as Python's `text.rstrip()[-200:]`).
pub fn waiting_for_password(text: &str) -> bool {
    let tail = pytext::rstrip(text);
    let count = tail.chars().count();
    let tail = match tail.char_indices().nth(count.saturating_sub(200)) {
        Some((at, _)) if count > 200 => &tail[at..],
        _ => tail,
    };
    password().is_match(tail)
}

/// Why the agent may not run `command`, or "" when it may.
pub fn forbidden(command: &str) -> &'static str {
    forbidden_rules().iter().find(|(rule, _)| rule.is_match(command)).map_or("", |(_, why)| why)
}

/// What the shell printed: the last [`BUFFER_BYTES`], every byte counted, and the prompt's marker found.
#[derive(Default)]
pub struct Output {
    buffer: Vec<u8>,
    total: u64,
    carry: Vec<u8>,
}

impl Output {
    pub fn new() -> Self {
        Self::default()
    }

    /// Take one read. Returns the exit code's digits of the last marker that ends in this read (one ending in
    /// an earlier read was reported then), or None when the shell has not come back to its prompt.
    pub fn feed(&mut self, data: &[u8]) -> Option<String> {
        self.buffer.extend_from_slice(data);
        self.total += data.len() as u64;
        if self.buffer.len() > BUFFER_BYTES {
            self.buffer.drain(..self.buffer.len() - BUFFER_BYTES);
        }
        let mut window = std::mem::take(&mut self.carry);
        let carried = window.len();
        window.extend_from_slice(data);
        let found = last_marker(&window, carried);
        self.carry = window[window.len().saturating_sub(CARRY)..].to_vec();
        found
    }

    /// Bytes ever read.
    pub fn total(&self) -> u64 {
        self.total
    }

    /// What is kept now (the screen a newly opened panel shows).
    pub fn screen(&self) -> &[u8] {
        &self.buffer
    }

    /// What came after `offset` (counted in bytes ever read), as far as it is still kept.
    pub fn since(&self, offset: i128) -> &[u8] {
        let start = (self.buffer.len() as i128 - (self.total as i128 - offset)).max(0) as usize;
        self.buffer.get(start..).unwrap_or_default()
    }
}

/// The digits of the last `ESC]777;sw-done;<digits>BEL` in `window` that ends after byte `after`, scanning
/// left to right without overlaps as Python's `finditer` does.
fn last_marker(window: &[u8], after: usize) -> Option<String> {
    const HEAD: &[u8] = b"\x1b]777;sw-done;";
    let mut found = None;
    let mut at = 0;
    while let Some(offset) = memchr::memmem::find(&window[at..], HEAD) {
        let digits_start = at + offset + HEAD.len();
        let digits_end = digits_start + window[digits_start..].iter().take_while(|b| b.is_ascii_digit()).count();
        if digits_end > digits_start && window.get(digits_end) == Some(&0x07) {
            if digits_end + 1 > after {
                found = Some(String::from_utf8_lossy(&window[digits_start..digits_end]).into_owned());
            }
            at = digits_end + 1;
        } else {
            at += offset + 1;
        }
    }
    found
}

/// Where the shell's output is read from. On Unix a copy of the pty's descriptor, waited on with `poll`, so
/// [`Shell::close`] ends a read even while a background job (`nohup server &`) still holds the terminal open;
/// on Windows ConPTY's pipe, which ends when the pseudo console is closed.
#[cfg(unix)]
type Reader = std::fs::File;
#[cfg(not(unix))]
type Reader = Mutex<Box<dyn Read + Send>>;

/// How long one wait for output lasts before the closed flag is looked at again.
#[cfg(unix)]
const POLL_MS: i32 = 200;

/// A shell on a pty. Every method takes `&self`, so a thread can wait in [`Shell::read`] while others write.
pub struct Shell {
    master: Mutex<Option<Box<dyn MasterPty + Send>>>,
    reader: Reader,
    writer: Mutex<Option<Box<dyn Write + Send>>>,
    child: Mutex<Option<Box<dyn Child + Send + Sync>>>,
    closed: AtomicBool,
    pid: u32,
}

fn io_error(err: impl std::fmt::Display) -> std::io::Error {
    std::io::Error::other(err.to_string())
}

fn size(rows: u16, cols: u16) -> PtySize {
    PtySize { rows: rows.max(5), cols: cols.max(20), pixel_width: 0, pixel_height: 0 }
}

impl Shell {
    /// Start `argv` in `cwd` with exactly `env`, on a pty of `rows` x `cols`.
    pub fn spawn(
        argv: &[String],
        cwd: &Path,
        env: &[(String, String)],
        rows: u16,
        cols: u16,
    ) -> std::io::Result<Shell> {
        let program = argv.first().ok_or_else(|| io_error("no program to start"))?;
        let pair = native_pty_system().openpty(size(rows, cols)).map_err(io_error)?;
        let mut command = CommandBuilder::new(program);
        command.args(&argv[1..]);
        command.cwd(cwd);
        command.env_clear();
        for (key, value) in env {
            command.env(key, value);
        }
        let child = pair.slave.spawn_command(command).map_err(io_error)?;
        drop(pair.slave); // the shell holds the only other end: reading ends when it exits
        #[cfg(unix)]
        let reader = {
            let fd = pair.master.as_raw_fd().ok_or_else(|| io_error("the pty has no descriptor"))?;
            // SAFETY: `fd` stays open while `pair.master` lives; it is only borrowed to be duplicated.
            std::fs::File::from(unsafe { std::os::fd::BorrowedFd::borrow_raw(fd) }.try_clone_to_owned()?)
        };
        #[cfg(not(unix))]
        let reader = Mutex::new(pair.master.try_clone_reader().map_err(io_error)?);
        let writer = pair.master.take_writer().map_err(io_error)?;
        let pid = child.process_id().unwrap_or(0);
        Ok(Shell {
            master: Mutex::new(Some(pair.master)),
            reader,
            writer: Mutex::new(Some(writer)),
            child: Mutex::new(Some(child)),
            closed: AtomicBool::new(false),
            pid,
        })
    }

    pub fn pid(&self) -> u32 {
        self.pid
    }

    /// The next output, waiting for it; empty once the shell has gone or [`Shell::close`] was called.
    pub fn read(&self, limit: usize) -> Vec<u8> {
        let mut buffer = vec![0u8; limit.clamp(1, 1 << 20)];
        let count = self.next(&mut buffer).unwrap_or(0);
        buffer.truncate(count);
        buffer
    }

    #[cfg(unix)]
    fn next(&self, buffer: &mut [u8]) -> Option<usize> {
        use std::os::fd::AsRawFd;
        loop {
            if self.closed.load(Ordering::Acquire) {
                return None;
            }
            let mut wanted = libc::pollfd { fd: self.reader.as_raw_fd(), events: libc::POLLIN, revents: 0 };
            // SAFETY: one valid pollfd that lives in this frame for the whole call.
            let ready = unsafe { libc::poll(&mut wanted, 1, POLL_MS) };
            if ready < 0 {
                if std::io::Error::last_os_error().kind() == ErrorKind::Interrupted {
                    continue;
                }
                return None;
            }
            if ready == 0 {
                continue;
            }
            match (&self.reader).read(buffer) {
                Ok(0) => return None,
                Ok(count) => return Some(count),
                Err(err) if matches!(err.kind(), ErrorKind::Interrupted | ErrorKind::WouldBlock) => continue,
                Err(_) => return None, // EIO on Linux: every holder of the other end has closed it
            }
        }
    }

    #[cfg(not(unix))]
    fn next(&self, buffer: &mut [u8]) -> Option<usize> {
        let mut reader = self.reader.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if self.closed.load(Ordering::Acquire) {
                return None;
            }
            match reader.read(buffer) {
                Ok(0) => return None,
                Ok(count) => return Some(count),
                Err(err) if err.kind() == ErrorKind::Interrupted => continue,
                Err(_) => return None,
            }
        }
    }

    pub fn write(&self, data: &[u8]) -> std::io::Result<()> {
        let mut writer = self.writer.lock().unwrap_or_else(|e| e.into_inner());
        let writer = writer.as_mut().ok_or_else(|| io_error("the terminal is closed"))?;
        writer.write_all(data)?;
        writer.flush()
    }

    pub fn resize(&self, rows: u16, cols: u16) -> std::io::Result<()> {
        let master = self.master.lock().unwrap_or_else(|e| e.into_inner());
        master.as_ref().map_or(Ok(()), |m| m.resize(size(rows, cols)).map_err(io_error))
    }

    /// The shell has not exited.
    pub fn alive(&self) -> bool {
        let mut child = self.child.lock().unwrap_or_else(|e| e.into_inner());
        child.as_mut().is_some_and(|c| matches!(c.try_wait(), Ok(None)))
    }

    /// Close the pty and stop the shell without waiting: a thread stops it (SIGHUP, then a kill) and collects
    /// its exit, so it never lingers as a zombie. The caller stops the shell's own children first
    /// (platform_compat.kill_tree).
    pub fn close(&self) {
        self.closed.store(true, Ordering::Release);
        self.writer.lock().unwrap_or_else(|e| e.into_inner()).take();
        self.master.lock().unwrap_or_else(|e| e.into_inner()).take();
        let child = self.child.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(mut child) = child {
            std::thread::spawn(move || {
                if matches!(child.try_wait(), Ok(None)) {
                    let _ = child.kill();
                }
                let _ = child.wait();
            });
        }
    }

    /// Whether the program reading the terminal now is the real sudo. None where it cannot be told (no /proc).
    pub fn sudo_asking(&self) -> Option<bool> {
        #[cfg(target_os = "linux")]
        {
            let master = self.master.lock().unwrap_or_else(|e| e.into_inner());
            let group = master.as_ref()?.process_group_leader()?;
            Some(group > 0 && real_sudo_in_group(Path::new("/proc"), group as u32))
        }
        #[cfg(not(target_os = "linux"))]
        {
            None
        }
    }
}

/// A process of foreground group `group` whose name is `sudo` and whose effective user id is 0, read from
/// `proc` (a /proc folder). The name alone could be faked; root's effective id cannot, without sudo itself.
pub fn real_sudo_in_group(proc: &Path, group: u32) -> bool {
    let Ok(entries) = std::fs::read_dir(proc) else {
        return false;
    };
    entries.flatten().any(|entry| {
        let name = entry.file_name();
        let Some(pid) = name.to_str().filter(|n| n.bytes().all(|b| b.is_ascii_digit())) else {
            return false;
        };
        let folder = proc.join(pid);
        let Ok(stat) = std::fs::read_to_string(folder.join("stat")) else {
            return false;
        };
        // "<pid> (<comm>) <state> <ppid> <pgrp> ...": the name may hold spaces and parentheses, so read
        // from the last ')'.
        let Some(close) = stat.rfind(')') else {
            return false;
        };
        let comm = stat.find('(').map_or("", |open| &stat[open + 1..close]);
        let pgrp = stat[close + 1..].split_whitespace().nth(2).and_then(|v| v.parse::<u32>().ok());
        if comm != "sudo" || pgrp != Some(group) {
            return false;
        }
        std::fs::read_to_string(folder.join("status")).is_ok_and(|status| {
            status
                .lines()
                .find_map(|line| line.strip_prefix("Uid:"))
                .and_then(|ids| ids.split_whitespace().nth(1))
                .is_some_and(|effective| effective == "0")
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clean_drops_colours_and_redraws() {
        assert_eq!(clean(b"\x1b[32mok\x1b[0m\r\n10%\r50%\r100%\n\x1b]0;title\x07x"), "ok\n100%\nx");
        assert_eq!(clean(b"\xff a \xe2\x9c"), "\u{fffd} a \u{fffd}");
    }

    #[test]
    fn password_prompts_are_seen_at_the_end_only() {
        assert!(waiting_for_password("[sudo] password for budi: "));
        assert!(waiting_for_password("Kata sandi untuk budi:"));
        assert!(!waiting_for_password("Password: typed"));
        assert!(waiting_for_password(&format!("{}Password:", "x".repeat(500))));
    }

    #[test]
    fn forbidden_names_the_reason() {
        assert_eq!(forbidden("sudo rm -rf /"), "deleting / or the home folder");
        assert_eq!(forbidden("echo hi; poweroff"), "turning the machine off");
        assert_eq!(forbidden("rm -rf ./build"), "");
    }

    #[test]
    fn the_marker_is_found_across_reads_and_once() {
        let mut out = Output::new();
        assert_eq!(out.feed(b"hello\x1b]777;sw-do"), None);
        assert_eq!(out.feed(b"ne;3\x07$ "), Some("3".into()));
        assert_eq!(out.feed(b"more"), None, "a marker that ended in an earlier read is not reported again");
        assert_eq!(out.total(), 27);
        assert_eq!(out.since(23), b"more");
        assert_eq!(out.since(99), b"");
    }

    #[test]
    fn the_buffer_keeps_the_newest_bytes() {
        let mut out = Output::new();
        out.feed(&vec![b'a'; BUFFER_BYTES]);
        out.feed(b"tail");
        assert_eq!(out.screen().len(), BUFFER_BYTES);
        assert!(out.screen().ends_with(b"atail"));
        assert_eq!(out.since(0).len(), BUFFER_BYTES, "what was trimmed away is gone");
    }

    #[test]
    fn only_a_root_sudo_in_the_group_counts() {
        let root = std::env::temp_dir().join(format!("sw-proc-{}", std::process::id()));
        let make = |pid: &str, comm: &str, pgrp: u32, euid: u32| {
            let folder = root.join(pid);
            std::fs::create_dir_all(&folder).unwrap();
            std::fs::write(folder.join("stat"), format!("{pid} ({comm}) S 1 {pgrp} {pgrp} 34816 0")).unwrap();
            std::fs::write(folder.join("status"), format!("Name:\t{comm}\nUid:\t1000\t{euid}\t{euid}\t{euid}\n"))
                .unwrap();
        };
        make("100", "bash", 100, 1000);
        make("200", "sudo", 300, 1000); // a fake: named sudo, but no root
        make("201", "sudo", 400, 0); // the real one, in another group
        make("202", "s (u) do", 300, 0);
        assert!(!real_sudo_in_group(&root, 300));
        assert!(real_sudo_in_group(&root, 400));
        make("203", "sudo", 300, 0);
        assert!(real_sudo_in_group(&root, 300));
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_shell_runs_and_marks_its_prompt() {
        let env = vec![("PATH".to_string(), std::env::var("PATH").unwrap_or_default()), ("TERM".into(), "dumb".into())];
        let argv =
            ["sh".to_string(), "-c".into(), "printf 'hi\\033]777;sw-done;0\\007'; read line; echo got $line".into()];
        let shell = Shell::spawn(&argv, &std::env::temp_dir(), &env, 24, 80).unwrap();
        let mut out = Output::new();
        let mut code = None;
        while code.is_none() {
            let chunk = shell.read(4096);
            assert!(!chunk.is_empty(), "the shell ended before its marker");
            code = out.feed(&chunk);
        }
        assert_eq!(code.as_deref(), Some("0"));
        shell.write(b"abc\r").unwrap();
        let mut seen = Vec::new();
        loop {
            let chunk = shell.read(4096);
            if chunk.is_empty() {
                break;
            }
            seen.extend_from_slice(&chunk);
        }
        assert!(String::from_utf8_lossy(&seen).contains("got abc"));
        assert!(!shell.sudo_asking().unwrap_or(false));
        shell.close();
        assert!(!shell.alive());
    }

    #[cfg(unix)]
    #[test]
    fn close_ends_a_read_while_a_background_job_holds_the_terminal() {
        use std::sync::Arc;
        use std::time::{Duration, Instant};
        let env = vec![("PATH".to_string(), std::env::var("PATH").unwrap_or_default())];
        let argv = ["sh".to_string(), "-c".into(), "(trap '' HUP; sleep 4) & echo ready; wait".into()];
        let shell = Arc::new(Shell::spawn(&argv, &std::env::temp_dir(), &env, 24, 80).unwrap());
        let mut seen = Vec::new();
        while !String::from_utf8_lossy(&seen).contains("ready") {
            seen.extend(shell.read(4096));
        }
        let reading = Arc::clone(&shell);
        let reader = std::thread::spawn(move || while !reading.read(4096).is_empty() {});
        std::thread::sleep(Duration::from_millis(100));
        let asked = Instant::now();
        shell.close();
        reader.join().unwrap();
        assert!(asked.elapsed() < Duration::from_secs(2), "the read ended {:?} after close", asked.elapsed());
    }
}
