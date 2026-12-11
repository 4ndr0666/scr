//! Shared XDG Base Directory resolution and POSIX EUID helpers for all 4ndr0tools Rust binaries.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

use crate::{LibError, Result};

/// Standard XDG Base Directories plus `$HOME` and `$XDG_BIN_HOME`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct XdgBaseDirs {
    pub home: PathBuf,
    pub real_user: String,
    pub config_home: PathBuf,
    pub data_home: PathBuf,
    pub state_home: PathBuf,
    pub cache_home: PathBuf,
    pub bin_home: PathBuf,
}

impl XdgBaseDirs {
    /// Discover XDG directories from the live environment.
    pub fn from_env() -> Result<Self> {
        let home = env::var_os("HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .ok_or_else(|| LibError::Config("HOME environment variable is unset".into()))?;

        let real_user = env::var("SUDO_USER")
            .ok()
            .filter(|s| !s.is_empty())
            .or_else(|| env::var("USER").ok().filter(|s| !s.is_empty()))
            .unwrap_or_else(|| format!("uid{}", current_euid()));

        let config_home = env_path("XDG_CONFIG_HOME").unwrap_or_else(|| home.join(".config"));
        let data_home =
            env_path("XDG_DATA_HOME").unwrap_or_else(|| home.join(".local").join("share"));
        let state_home =
            env_path("XDG_STATE_HOME").unwrap_or_else(|| home.join(".local").join("state"));
        let cache_home = env_path("XDG_CACHE_HOME").unwrap_or_else(|| home.join(".cache"));
        let bin_home = env_path("XDG_BIN_HOME").unwrap_or_else(|| home.join(".local").join("bin"));

        Ok(Self {
            home,
            real_user,
            config_home,
            data_home,
            state_home,
            cache_home,
            bin_home,
        })
    }

    /// Build an isolated XDG layout rooted inside `root` (for tests and sandboxes).
    pub fn from_sandbox(root: &Path) -> Self {
        Self {
            home: root.to_path_buf(),
            real_user: "sandbox".to_string(),
            config_home: root.join(".config"),
            data_home: root.join(".local").join("share"),
            state_home: root.join(".local").join("state"),
            cache_home: root.join(".cache"),
            bin_home: root.join(".local").join("bin"),
        }
    }

    /// Ensure all five base XDG directories exist.
    pub fn ensure_all(&self) -> Result<()> {
        for dir in [
            &self.config_home,
            &self.data_home,
            &self.state_home,
            &self.cache_home,
            &self.bin_home,
        ] {
            ensure_dir(dir)?;
        }
        Ok(())
    }

    /// App-specific config directory (`$XDG_CONFIG_HOME/<app>`).
    pub fn app_config_dir(&self, app: &str) -> PathBuf {
        self.config_home.join(app)
    }

    /// App-specific cache directory (`$XDG_CACHE_HOME/<app>`).
    pub fn app_cache_dir(&self, app: &str) -> PathBuf {
        self.cache_home.join(app)
    }
}

/// Create `dir` and all parent directories if missing.
pub fn ensure_dir(dir: &Path) -> Result<()> {
    if !dir.exists() {
        fs::create_dir_all(dir).map_err(|e| LibError::io(dir.display().to_string(), e))?;
    }
    Ok(())
}

/// Return the current effective UID via POSIX `geteuid(2)`.
pub fn current_euid() -> u32 {
    // SAFETY: `geteuid` is an always-safe POSIX syscall with no preconditions.
    unsafe { libc::geteuid() }
}

/// Read an environment variable as a non-empty `PathBuf`.
pub fn env_path(name: &str) -> Option<PathBuf> {
    env::var_os(name)
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn sandbox_xdg_dirs_are_created_cleanly() {
        let td = tempdir().expect("tempdir");
        let xdg = XdgBaseDirs::from_sandbox(td.path());
        xdg.ensure_all().expect("ensure_all");
        assert!(xdg.config_home.is_dir());
        assert!(xdg.data_home.is_dir());
        assert!(xdg.state_home.is_dir());
        assert!(xdg.cache_home.is_dir());
        assert!(xdg.bin_home.is_dir());
        assert_eq!(
            xdg.app_config_dir("4ndr0service"),
            td.path().join(".config").join("4ndr0service")
        );
    }
}
