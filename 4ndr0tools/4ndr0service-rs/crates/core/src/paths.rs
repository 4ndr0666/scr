use std::env;
use std::fs;
use std::path::{Path, PathBuf};

use crate::error::{Result, ServiceError};

/// Single source of truth for all XDG and suite-derived paths.
/// Self-contained and 100% injectable for sandboxed tests.
#[derive(Debug, Clone)]
pub struct SuitePaths {
    pub home: PathBuf,
    pub real_user: String,
    pub xdg_config_home: PathBuf,
    pub xdg_data_home: PathBuf,
    pub xdg_state_home: PathBuf,
    pub xdg_cache_home: PathBuf,
    pub xdg_bin_home: PathBuf,
    pub pyenv_root: PathBuf,
    pub venv_home: PathBuf,
    pub bin_dir: PathBuf,
    pub pipx_home: PathBuf,
    pub pipx_bin_dir: PathBuf,
    pub nvm_dir: PathBuf,
    pub psql_home: PathBuf,
    pub mysql_home: PathBuf,
    pub cargo_home: PathBuf,
    pub rustup_home: PathBuf,
    pub go_path: PathBuf,
    pub go_mod_cache: PathBuf,
    pub gem_home: PathBuf,
    pub electron_cache: PathBuf,
    pub config_file: PathBuf,
    pub log_file: PathBuf,
    pub scr_root: PathBuf,
}

impl SuitePaths {
    /// Discover paths from the live process environment with XDG defaults.
    pub fn from_env() -> Result<Self> {
        let home = env::var_os("HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .ok_or_else(|| ServiceError::Config("HOME environment variable is unset".into()))?;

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

        let pyenv_root = env_path("PYENV_ROOT").unwrap_or_else(|| data_home.join("pyenv"));
        let venv_home = env_path("VENV_HOME").unwrap_or_else(|| data_home.join("virtualenv"));
        let bin_dir = env_path("BIN_DIR").unwrap_or_else(|| bin_home.clone());
        let pipx_home = env_path("PIPX_HOME").unwrap_or_else(|| data_home.join("pipx"));
        let pipx_bin_dir = env_path("PIPX_BIN_DIR").unwrap_or_else(|| bin_home.clone());
        let nvm_dir = env_path("NVM_DIR").unwrap_or_else(|| data_home.join("nvm"));
        let psql_home = env_path("PSQL_HOME").unwrap_or_else(|| data_home.join("psql"));
        let mysql_home = env_path("MYSQL_HOME").unwrap_or_else(|| data_home.join("mysql"));

        let cargo_home = data_home.join("cargo");
        let rustup_home = data_home.join("rustup");
        let go_path = data_home.join("go");
        let go_mod_cache = cache_home.join("go").join("mod");
        let gem_home = data_home.join("gem");
        let electron_cache = cache_home.join("electron");

        let config_file = config_home.join("4ndr0service").join("config.json");
        let log_file = cache_home.join("4ndr0service").join("service.log");
        let scr_root =
            env_path("SCR_ROOT").unwrap_or_else(|| PathBuf::from("/home/git/clone/4ndr0666/scr"));

        Ok(Self {
            home,
            real_user,
            xdg_config_home: config_home,
            xdg_data_home: data_home,
            xdg_state_home: state_home,
            xdg_cache_home: cache_home,
            xdg_bin_home: bin_home,
            pyenv_root,
            venv_home,
            bin_dir,
            pipx_home,
            pipx_bin_dir,
            nvm_dir,
            psql_home,
            mysql_home,
            cargo_home,
            rustup_home,
            go_path,
            go_mod_cache,
            gem_home,
            electron_cache,
            config_file,
            log_file,
            scr_root,
        })
    }

    /// Build a fully isolated `SuitePaths` rooted inside a sandbox base directory (for tests).
    pub fn from_sandbox(root: &Path) -> Self {
        let config_home = root.join(".config");
        let data_home = root.join(".local").join("share");
        let state_home = root.join(".local").join("state");
        let cache_home = root.join(".cache");
        let bin_home = root.join(".local").join("bin");

        let pyenv_root = data_home.join("pyenv");
        let venv_home = data_home.join("virtualenv");
        let bin_dir = bin_home.clone();
        let pipx_home = data_home.join("pipx");
        let pipx_bin_dir = bin_home.clone();
        let nvm_dir = data_home.join("nvm");
        let psql_home = data_home.join("psql");
        let mysql_home = data_home.join("mysql");
        let cargo_home = data_home.join("cargo");
        let rustup_home = data_home.join("rustup");
        let go_path = data_home.join("go");
        let go_mod_cache = cache_home.join("go").join("mod");
        let gem_home = data_home.join("gem");
        let electron_cache = cache_home.join("electron");
        let config_file = config_home.join("4ndr0service").join("config.json");
        let log_file = cache_home.join("4ndr0service").join("service.log");
        let scr_root = root.join("scr");

        Self {
            home: root.to_path_buf(),
            real_user: "sandbox".to_string(),
            xdg_config_home: config_home,
            xdg_data_home: data_home,
            xdg_state_home: state_home,
            xdg_cache_home: cache_home,
            xdg_bin_home: bin_home,
            pyenv_root,
            venv_home,
            bin_dir,
            pipx_home,
            pipx_bin_dir,
            nvm_dir,
            psql_home,
            mysql_home,
            cargo_home,
            rustup_home,
            go_path,
            go_mod_cache,
            gem_home,
            electron_cache,
            config_file,
            log_file,
            scr_root,
        }
    }

    pub fn ghost_link(&self) -> PathBuf {
        self.pyenv_root.join("env")
    }

    pub fn main_hive_venv(&self) -> PathBuf {
        self.venv_home.join("venv")
    }

    pub fn scr_dirty_flag(&self) -> PathBuf {
        self.xdg_cache_home.join(".scr_dirty")
    }

    pub fn alias_manifest(&self) -> PathBuf {
        self.xdg_cache_home
            .join("4ndr0service")
            .join("tool_aliases.zsh")
    }

    pub fn systemd_user_dir(&self) -> PathBuf {
        self.xdg_config_home.join("systemd").join("user")
    }

    pub fn lock_file_path(&self) -> PathBuf {
        PathBuf::from(format!("/tmp/4ndr0service_{}.lock", current_euid()))
    }

    /// Resolve a well-known environment variable name (used by `verify_environment` audit).
    pub fn resolve_var(&self, var_name: &str) -> Option<PathBuf> {
        match var_name {
            "PYENV_ROOT" => Some(self.pyenv_root.clone()),
            "VENV_HOME" => Some(self.venv_home.clone()),
            "BIN_DIR" => Some(self.bin_dir.clone()),
            "PIPX_HOME" => Some(self.pipx_home.clone()),
            "PIPX_BIN_DIR" => Some(self.pipx_bin_dir.clone()),
            "NVM_DIR" => Some(self.nvm_dir.clone()),
            "PSQL_HOME" => Some(self.psql_home.clone()),
            "MYSQL_HOME" => Some(self.mysql_home.clone()),
            "XDG_CONFIG_HOME" => Some(self.xdg_config_home.clone()),
            "XDG_DATA_HOME" => Some(self.xdg_data_home.clone()),
            "XDG_STATE_HOME" => Some(self.xdg_state_home.clone()),
            "XDG_CACHE_HOME" => Some(self.xdg_cache_home.clone()),
            "XDG_BIN_HOME" => Some(self.xdg_bin_home.clone()),
            _ => env_path(var_name),
        }
    }

    /// Ensure all base XDG directories and the log/config parent directories exist.
    pub fn ensure_xdg_dirs(&self) -> Result<()> {
        for dir in [
            &self.xdg_config_home,
            &self.xdg_data_home,
            &self.xdg_state_home,
            &self.xdg_cache_home,
            &self.xdg_bin_home,
        ] {
            ensure_dir(dir)?;
        }
        if let Some(parent) = self.config_file.parent() {
            ensure_dir(parent)?;
        }
        if let Some(parent) = self.log_file.parent() {
            ensure_dir(parent)?;
        }
        Ok(())
    }

    /// Mark `.scr_dirty` in `XDG_CACHE_HOME` so Zsh alias indexer knows to refresh.
    pub fn mark_scr_dirty(&self) -> Result<()> {
        let flag = self.scr_dirty_flag();
        if let Some(parent) = flag.parent() {
            ensure_dir(parent)?;
        }
        fs::write(&flag, b"").map_err(|e| ServiceError::io(flag.display().to_string(), e))?;
        Ok(())
    }
}

/// Create `dir` and all parent directories if missing.
pub fn ensure_dir(dir: &Path) -> Result<()> {
    if !dir.exists() {
        fs::create_dir_all(dir).map_err(|e| ServiceError::io(dir.display().to_string(), e))?;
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
    fn sandbox_paths_are_isolated_and_creatable() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        paths.ensure_xdg_dirs().expect("ensure_xdg_dirs");
        assert!(paths.xdg_config_home.is_dir());
        assert!(paths.xdg_data_home.is_dir());
        assert!(paths.xdg_cache_home.is_dir());
        assert!(paths.config_file.parent().expect("config parent").is_dir());
        assert!(paths.log_file.parent().expect("log parent").is_dir());
        assert_eq!(
            paths.resolve_var("PYENV_ROOT"),
            Some(paths.pyenv_root.clone())
        );
        paths.mark_scr_dirty().expect("mark_scr_dirty");
        assert!(paths.scr_dirty_flag().is_file());
    }
}
