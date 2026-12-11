use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use std::process::Command;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::error::{Result, ServiceError};
use crate::paths::ensure_dir;

/// Typed representation of `~/.config/4ndr0service/config.json`.
/// Preserves every key defined in `common.sh::create_config_if_missing` plus
/// any additional user-supplied keys via `#[serde(flatten)]`.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct SuiteConfig {
    #[serde(default = "default_editor")]
    pub settings_editor: String,
    #[serde(default = "default_unknown")]
    pub python_version: String,
    #[serde(default = "default_required_env")]
    pub required_env: Vec<String>,
    #[serde(default = "default_directory_vars")]
    pub directory_vars: Vec<String>,
    #[serde(default = "default_tools")]
    pub tools: Vec<String>,
    #[serde(default = "default_python_tools")]
    pub python_tools: Vec<String>,
    #[serde(default = "default_cargo_tools")]
    pub cargo_tools: Vec<String>,
    #[serde(default = "default_electron_tools")]
    pub electron_tools: Vec<String>,
    #[serde(default = "default_go_tools")]
    pub go_tools: Vec<String>,
    #[serde(default = "default_node_version")]
    pub node_version: String,
    #[serde(default = "default_npm_global_packages")]
    pub npm_global_packages: Vec<String>,
    #[serde(default = "default_ruby_gems")]
    pub ruby_gems: Vec<String>,
    #[serde(default = "default_venv_pipx_packages")]
    pub venv_pipx_packages: Vec<String>,
    #[serde(default = "default_audit_keywords")]
    pub audit_keywords: Vec<String>,
    #[serde(default)]
    pub offensive_hives: Vec<String>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

fn default_editor() -> String {
    "vim".to_string()
}

fn default_unknown() -> String {
    "unknown".to_string()
}

fn default_required_env() -> Vec<String> {
    vec![
        "PYENV_ROOT".into(),
        "PIPX_HOME".into(),
        "PIPX_BIN_DIR".into(),
        "NVM_DIR".into(),
        "PSQL_HOME".into(),
        "MYSQL_HOME".into(),
    ]
}

fn default_directory_vars() -> Vec<String> {
    default_required_env()
}

fn default_tools() -> Vec<String> {
    vec![
        "python".into(),
        "pipx".into(),
        "pyenv".into(),
        "poetry".into(),
    ]
}

fn default_python_tools() -> Vec<String> {
    vec![
        "black".into(),
        "flake8".into(),
        "mypy".into(),
        "pytest".into(),
        "poetry".into(),
    ]
}

fn default_cargo_tools() -> Vec<String> {
    vec!["cargo-update".into(), "cargo-audit".into()]
}

fn default_electron_tools() -> Vec<String> {
    vec!["electron-builder".into()]
}

fn default_go_tools() -> Vec<String> {
    vec![
        "golang.org/x/tools/gopls@latest".into(),
        "github.com/golangci/golangci-lint/cmd/golangci-lint@latest".into(),
    ]
}

fn default_node_version() -> String {
    "lts/*".to_string()
}

fn default_npm_global_packages() -> Vec<String> {
    vec![
        "npm".into(),
        "yarn".into(),
        "pnpm".into(),
        "typescript".into(),
        "eslint".into(),
        "prettier".into(),
    ]
}

fn default_ruby_gems() -> Vec<String> {
    vec!["bundler".into(), "rake".into(), "rubocop".into()]
}

fn default_venv_pipx_packages() -> Vec<String> {
    vec![
        "black".into(),
        "flake8".into(),
        "mypy".into(),
        "pytest".into(),
    ]
}

fn default_audit_keywords() -> Vec<String> {
    vec![
        "config_watch".into(),
        "data_watch".into(),
        "cache_watch".into(),
    ]
}

impl Default for SuiteConfig {
    fn default() -> Self {
        Self {
            settings_editor: default_editor(),
            python_version: detect_python_version(),
            required_env: default_required_env(),
            directory_vars: default_directory_vars(),
            tools: default_tools(),
            python_tools: default_python_tools(),
            cargo_tools: default_cargo_tools(),
            electron_tools: default_electron_tools(),
            go_tools: default_go_tools(),
            node_version: default_node_version(),
            npm_global_packages: default_npm_global_packages(),
            ruby_gems: default_ruby_gems(),
            venv_pipx_packages: default_venv_pipx_packages(),
            audit_keywords: default_audit_keywords(),
            offensive_hives: Vec::new(),
            extra: BTreeMap::new(),
        }
    }
}

impl SuiteConfig {
    /// Load from disk, creating the default config atomically if missing.
    /// Fails closed on corrupt JSON (never silently overwrites damaged config).
    pub fn load_or_create(path: &Path) -> Result<(Self, bool)> {
        if !path.exists() {
            let cfg = Self::default();
            cfg.save_atomic(path)?;
            return Ok((cfg, true));
        }
        let raw = fs::read_to_string(path)
            .map_err(|e| ServiceError::io(path.display().to_string(), e))?;
        let parsed: Self = serde_json::from_str(&raw).map_err(|e| {
            ServiceError::Config(format!("Config file corrupt ({}): {e}", path.display()))
        })?;
        Ok((parsed, false))
    }

    /// Persist atomically via sibling temp file + rename.
    pub fn save_atomic(&self, path: &Path) -> Result<()> {
        if let Some(parent) = path.parent() {
            ensure_dir(parent)?;
        }
        let encoded = serde_json::to_string_pretty(self)
            .map_err(|e| ServiceError::Config(format!("Failed serializing config: {e}")))?;
        let tmp_name = format!(
            ".{}.{}.tmp",
            path.file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("config.json"),
            std::process::id()
        );
        let tmp_path = path.with_file_name(tmp_name);
        fs::write(&tmp_path, format!("{encoded}\n"))
            .map_err(|e| ServiceError::io(tmp_path.display().to_string(), e))?;
        fs::rename(&tmp_path, path).map_err(|e| {
            let _ = fs::remove_file(&tmp_path);
            ServiceError::io(path.display().to_string(), e)
        })?;
        Ok(())
    }

    /// Update a scalar string key by name (used by `settings` module).
    pub fn set_scalar(&mut self, key: &str, value: String) {
        match key {
            "settings_editor" => self.settings_editor = value,
            "python_version" => self.python_version = value,
            "node_version" => self.node_version = value,
            other => {
                self.extra.insert(other.to_string(), Value::String(value));
            }
        }
    }

    /// Remove a tool name from `python_tools` (idempotent; returns true if removed).
    pub fn remove_python_tool(&mut self, tool: &str) -> bool {
        let before = self.python_tools.len();
        self.python_tools.retain(|t| t != tool);
        self.python_tools.len() != before
    }
}

/// Detect active Python version: `pyenv global` -> `python3` -> `"unknown"`.
pub fn detect_python_version() -> String {
    if let Ok(out) = Command::new("pyenv").arg("global").output() {
        if out.status.success() {
            if let Some(first) = String::from_utf8_lossy(&out.stdout)
                .lines()
                .next()
                .map(str::trim)
            {
                if !first.is_empty() && first != "system" {
                    return first.to_string();
                }
            }
        }
    }

    if let Ok(out) = Command::new("python3")
        .args([
            "-c",
            "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')",
        ])
        .output()
    {
        if out.status.success() {
            let ver = String::from_utf8_lossy(&out.stdout).trim().to_string();
            if !ver.is_empty() {
                return ver;
            }
        }
    }

    "unknown".to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn config_creates_loads_updates_and_rejects_corrupt_json() {
        let td = tempdir().expect("tempdir");
        let cfg_path = td.path().join("4ndr0service").join("config.json");

        let (mut cfg, created) = SuiteConfig::load_or_create(&cfg_path).expect("create config");
        assert!(created);
        assert_eq!(cfg.settings_editor, "vim");
        assert!(cfg.python_tools.contains(&"pytest".to_string()));

        cfg.set_scalar("settings_editor", "nano".into());
        assert!(cfg.remove_python_tool("pytest"));
        cfg.save_atomic(&cfg_path).expect("save atomic");

        let (reloaded, created2) = SuiteConfig::load_or_create(&cfg_path).expect("reload config");
        assert!(!created2);
        assert_eq!(reloaded.settings_editor, "nano");
        assert!(!reloaded.python_tools.contains(&"pytest".to_string()));

        fs::write(&cfg_path, "{ invalid json").expect("corrupt config");
        let err = SuiteConfig::load_or_create(&cfg_path);
        assert!(err.is_err(), "corrupt JSON must fail closed");
    }
}
