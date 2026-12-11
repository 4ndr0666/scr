use thiserror::Error;

/// Unified error type across all `ndr0service-core` operations.
#[derive(Debug, Error)]
pub enum ServiceError {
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

    #[error("Command '{label}' timed out after {timeout_secs}s (exit {exit_code})")]
    Timeout {
        label: String,
        timeout_secs: u64,
        exit_code: i32,
    },

    #[error("Command '{label}' failed with exit code {exit_code}: {detail}")]
    CommandFailed {
        label: String,
        exit_code: i32,
        detail: String,
    },

    #[error("Operation cancelled: {0}")]
    Cancelled(String),

    #[error("Dependency missing: {0}")]
    MissingDependency(String),

    #[error("Validation error: {0}")]
    Validation(String),

    #[error("Operation failed: {0}")]
    Operation(String),
}

impl ServiceError {
    pub fn io(context: impl Into<String>, source: std::io::Error) -> Self {
        Self::Io {
            context: context.into(),
            source,
        }
    }

    pub fn exit_code(&self) -> i32 {
        match self {
            Self::Timeout { exit_code, .. } => *exit_code,
            Self::CommandFailed { exit_code, .. } => *exit_code,
            Self::Cancelled(_) => 130,
            Self::Validation(_) => 2,
            _ => 1,
        }
    }
}

pub type Result<T> = std::result::Result<T, ServiceError>;
