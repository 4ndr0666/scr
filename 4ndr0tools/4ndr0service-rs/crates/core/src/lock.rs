//! User-scoped advisory `flock(2)` mutex with ownership verification, bounded wait, and RAII release.

use std::fs::{File, OpenOptions};
use std::os::fd::AsRawFd;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

use crate::error::{Result, ServiceError};
use crate::paths::current_euid;

/// User-scoped advisory flock mutex with ownership verification, bounded wait, and RAII release.
#[derive(Debug)]
pub struct SuiteLock {
    _file: File,
    path: PathBuf,
}

impl SuiteLock {
    /// Acquire exclusive flock on `path`, polling up to `timeout` (default 10s).
    pub fn acquire(path: &Path, timeout: Duration) -> Result<Self> {
        let euid = current_euid();
        if path.exists() {
            if let Ok(meta) = std::fs::metadata(path) {
                if meta.uid() != euid && euid != 0 {
                    return Err(ServiceError::Lock(format!(
                        "Lockfile {} is owned by uid {} (current euid {}). Clear with 'sudo rm {}'",
                        path.display(),
                        meta.uid(),
                        euid,
                        path.display()
                    )));
                }
            }
        }

        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)
                .map_err(|e| ServiceError::io(parent.display().to_string(), e))?;
        }

        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .truncate(false)
            .open(path)
            .map_err(|e| ServiceError::io(path.display().to_string(), e))?;

        let fd = file.as_raw_fd();
        let deadline = Instant::now() + timeout;

        loop {
            // SAFETY: `fd` is a valid open file descriptor owned by `file`.
            let rc = unsafe { libc::flock(fd, libc::LOCK_EX | libc::LOCK_NB) };
            if rc == 0 {
                return Ok(Self {
                    _file: file,
                    path: path.to_path_buf(),
                });
            }
            let err = std::io::Error::last_os_error();
            let raw = err.raw_os_error().unwrap_or_default();
            if raw != libc::EWOULDBLOCK && raw != libc::EAGAIN && raw != libc::EINTR {
                return Err(ServiceError::Lock(format!(
                    "flock failed on {}: {err}",
                    path.display()
                )));
            }
            if Instant::now() >= deadline {
                return Err(ServiceError::Lock(format!(
                    "Could not acquire mutex lock {} after {}s (UID {euid})",
                    path.display(),
                    timeout.as_secs()
                )));
            }
            thread::sleep(Duration::from_millis(50));
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for SuiteLock {
    fn drop(&mut self) {
        let fd = self._file.as_raw_fd();
        // SAFETY: `fd` is still open until `_file` drops after `Drop::drop`.
        unsafe {
            libc::flock(fd, libc::LOCK_UN);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn flock_blocks_second_holder_until_dropped() {
        let td = tempdir().expect("tempdir");
        let lock_path = td.path().join("suite.lock");

        let guard1 = SuiteLock::acquire(&lock_path, Duration::from_secs(1)).expect("first lock");
        let second = SuiteLock::acquire(&lock_path, Duration::from_millis(120));
        assert!(second.is_err(), "second lock must time out while held");

        drop(guard1);
        let guard2 = SuiteLock::acquire(&lock_path, Duration::from_secs(1))
            .expect("lock after drop must succeed");
        assert_eq!(guard2.path(), lock_path.as_path());
    }
}
