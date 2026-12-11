//! Thin adapter over `ndr0libs::lock::SuiteLock` preserving `ServiceError` return types.

use std::path::Path;
use std::time::Duration;

use ndr0libs::LibError;

use crate::error::{Result, ServiceError};

/// User-scoped advisory flock mutex backed by `ndr0libs::lock::SuiteLock`.
#[derive(Debug)]
pub struct SuiteLock(ndr0libs::lock::SuiteLock);

impl SuiteLock {
    /// Acquire exclusive flock on `path`, polling up to `timeout` (default 10s).
    pub fn acquire(path: &Path, timeout: Duration) -> Result<Self> {
        ndr0libs::lock::SuiteLock::acquire(path, timeout)
            .map(Self)
            .map_err(|err| match err {
                LibError::Io { context, source } => ServiceError::Io { context, source },
                LibError::Lock(msg) => ServiceError::Lock(msg),
                LibError::Config(msg) => ServiceError::Config(msg),
            })
    }

    pub fn path(&self) -> &Path {
        self.0.path()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn core_suite_lock_delegates_to_ndr0libs() {
        let td = tempdir().expect("tempdir");
        let lock_path = td.path().join("suite.lock");
        let guard = SuiteLock::acquire(&lock_path, Duration::from_secs(1)).expect("acquire");
        assert_eq!(guard.path(), lock_path.as_path());
        assert!(SuiteLock::acquire(&lock_path, Duration::from_millis(80)).is_err());
    }
}
