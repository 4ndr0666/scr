//! Re-exports the shared thread-safe dual-sink logger from `ndr0libs`.

pub use ndr0libs::logging::{LogLevel, SuiteLogger, LOG_ROTATE_BYTES, RING_BUFFER_CAPACITY};
pub use ndr0libs::ui::strip_ansi;
