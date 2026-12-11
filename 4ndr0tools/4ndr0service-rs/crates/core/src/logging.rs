//! Thread-safe dual-sink logger for `4ndr0service-rs`.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use chrono::Local;

pub use crate::ui::strip_ansi;
use crate::ui::{ANSI_CYAN, ANSI_DIM, ANSI_GREEN, ANSI_ORANGE, ANSI_RED, ANSI_RESET};

/// Rotation threshold matching `common.sh::_rotate_log_if_large` (512 KiB).
pub const LOG_ROTATE_BYTES: u64 = 524_288;

/// Maximum in-memory ring-buffer capacity for live TUI viewport streaming.
pub const RING_BUFFER_CAPACITY: usize = 4000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LogLevel {
    Info,
    Ok,
    Warn,
    Fail,
    Psi,
    Out,
    Err,
}

impl LogLevel {
    pub fn tag(self) -> &'static str {
        match self {
            Self::Info => "INFO",
            Self::Ok => "OK",
            Self::Warn => "WARN",
            Self::Fail => "FAIL",
            Self::Psi => "PSI",
            Self::Out => "OUT",
            Self::Err => "ERR",
        }
    }

    fn ansi_prefix(self) -> (&'static str, &'static str) {
        match self {
            Self::Info => (ANSI_CYAN, "[INFO]"),
            Self::Ok => (ANSI_GREEN, "[OK]  "),
            Self::Warn => (ANSI_ORANGE, "[WARN]"),
            Self::Fail => (ANSI_RED, "[FAIL]"),
            Self::Psi => (ANSI_RED, "[CORE]"),
            Self::Out => (ANSI_DIM, "  [OUT]"),
            Self::Err => (ANSI_ORANGE, "  [ERR]"),
        }
    }

    fn is_stderr(self) -> bool {
        matches!(self, Self::Warn | Self::Fail | Self::Err)
    }
}

/// Thread-safe dual-sink logger:
/// - Writes ANSI-colored lines to stdout/stderr (SIGPIPE-safe, suppressed when `quiet_console` is true for TUI mode).
/// - Appends ANSI-free lines to the configured log file (`O_APPEND`), rotating once to `.1` past 512 KiB.
/// - Captures recent log lines in a bounded ring buffer (up to 4,000 lines) for live TUI viewport streaming.
/// - Never fails a caller if the file sink is unavailable.
#[derive(Debug, Clone)]
pub struct SuiteLogger {
    log_file: PathBuf,
    quiet_console: bool,
    buffer: Arc<Mutex<Vec<String>>>,
}

impl SuiteLogger {
    pub fn new(log_file: PathBuf, quiet_console: bool) -> Self {
        Self {
            log_file,
            quiet_console,
            buffer: Arc::new(Mutex::new(Vec::new())),
        }
    }

    pub fn log_file(&self) -> &Path {
        &self.log_file
    }

    /// Rotate log file to `<log_file>.1` if larger than 512 KiB.
    pub fn rotate_if_large(&self) {
        if let Ok(meta) = fs::metadata(&self.log_file) {
            if meta.len() > LOG_ROTATE_BYTES {
                let mut rotated = self.log_file.as_os_str().to_os_string();
                rotated.push(".1");
                let _ = fs::rename(&self.log_file, PathBuf::from(rotated));
            }
        }
    }

    pub fn log(&self, level: LogLevel, msg: impl AsRef<str>) {
        let ts = Local::now().format("%H:%M:%S").to_string();
        let text = strip_ansi(msg.as_ref());
        let plain_line = format!("{ts} [{}] {text}", level.tag());

        if let Ok(mut guard) = self.buffer.lock() {
            guard.push(plain_line.clone());
            if guard.len() > RING_BUFFER_CAPACITY {
                let excess = guard.len() - RING_BUFFER_CAPACITY;
                guard.drain(0..excess);
            }
        }

        if !self.quiet_console {
            let (color, label) = level.ansi_prefix();
            if level.is_stderr() {
                let _ = writeln!(std::io::stderr(), "{color}{label}{ANSI_RESET} {ts} {text}");
            } else {
                let _ = writeln!(std::io::stdout(), "{color}{label}{ANSI_RESET} {ts} {text}");
            }
        }

        self.write_file_line(&plain_line);
    }

    pub fn info(&self, msg: impl AsRef<str>) {
        self.log(LogLevel::Info, msg);
    }

    pub fn ok(&self, msg: impl AsRef<str>) {
        self.log(LogLevel::Ok, msg);
    }

    pub fn warn(&self, msg: impl AsRef<str>) {
        self.log(LogLevel::Warn, msg);
    }

    pub fn fail(&self, msg: impl AsRef<str>) {
        self.log(LogLevel::Fail, msg);
    }

    pub fn psi(&self, msg: impl AsRef<str>) {
        self.log(LogLevel::Psi, msg);
    }

    pub fn stream_out(&self, msg: impl AsRef<str>) {
        self.log(LogLevel::Out, msg);
    }

    pub fn stream_err(&self, msg: impl AsRef<str>) {
        self.log(LogLevel::Err, msg);
    }

    /// Snapshot of recent ANSI-free lines (for TUI output viewport and unit tests).
    pub fn recent_lines(&self) -> Vec<String> {
        self.buffer.lock().map(|g| g.clone()).unwrap_or_default()
    }

    pub fn clear_buffer(&self) {
        if let Ok(mut g) = self.buffer.lock() {
            g.clear();
        }
    }

    fn write_file_line(&self, plain_line: &str) {
        let try_append = || -> std::io::Result<()> {
            let mut file = OpenOptions::new()
                .create(true)
                .append(true)
                .open(&self.log_file)?;
            writeln!(file, "{plain_line}")
        };

        if try_append().is_err() {
            if let Some(parent) = self.log_file.parent() {
                let _ = fs::create_dir_all(parent);
            }
            let _ = try_append();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn logger_strips_ansi_streams_child_lines_and_rotates_past_512k() {
        let td = tempdir().expect("tempdir");
        let log_path = td.path().join("cache").join("service.log");
        let logger = SuiteLogger::new(log_path.clone(), true);

        logger.info("hello info");
        logger.ok("hello ok");
        logger.warn("hello warn");
        logger.fail("hello fail");
        logger.stream_out("\x1b[32mcolored child stdout\x1b[0m");
        logger.stream_err("child stderr line");

        let body = fs::read_to_string(&log_path).expect("read log");
        assert!(body.contains("[INFO] hello info"));
        assert!(body.contains("[OK] hello ok"));
        assert!(body.contains("[WARN] hello warn"));
        assert!(body.contains("[FAIL] hello fail"));
        assert!(body.contains("[OUT] colored child stdout"));
        assert!(body.contains("[ERR] child stderr line"));
        assert!(!body.contains('\x1b'));

        fs::write(&log_path, vec![b'x'; (LOG_ROTATE_BYTES + 128) as usize]).expect("seed big log");
        logger.rotate_if_large();
        let rotated = td.path().join("cache").join("service.log.1");
        assert!(rotated.is_file());
        assert!(!log_path.exists());
    }
}
