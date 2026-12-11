//! `ndr0libs` — Shared Rust foundation library for the `4ndr0tools` suite.
//!
//! Lives alongside `4ndr0libs-bash` inside `4ndr0tools/4ndr0libs/` and provides:
//! - [`ui`]: Verbatim 4ndr0666os terminal palette, box frames, log formatters, and ANSI stripping.
//! - [`xdg`]: Standard XDG Base Directory discovery, sandbox injection, and POSIX EUID helpers.
//! - [`lock`]: Per-EUID RAII `flock(2)` mutex with ownership verification and bounded wait.
//! - [`logging`]: Thread-safe dual-sink logger with 4,000-line live ring buffer and 512 KiB rotation.

pub mod lock;
pub mod logging;
pub mod ui;
pub mod xdg;

use thiserror::Error;

/// Unified error type for `ndr0libs` primitives.
#[derive(Debug, Error)]
pub enum LibError {
    #[error("I/O error at {context}: {source}")]
    Io {
        context: String,
        #[source]
        source: std::io::Error,
    },

    #[error("Configuration error: {0}")]
    Config(String),

    #[error("Lock error: {0}")]
    Lock(String),
}

impl LibError {
    pub fn io(context: impl Into<String>, source: std::io::Error) -> Self {
        Self::Io {
            context: context.into(),
            source,
        }
    }
}

pub type Result<T> = std::result::Result<T, LibError>;
