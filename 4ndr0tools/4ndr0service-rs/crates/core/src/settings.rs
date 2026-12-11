use std::process::Command;

use crate::config::SuiteConfig;
use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::command_exists;
use crate::paths::ensure_dir;

const EDITOR_FALLBACKS: &[&str] = &["vim", "nano", "emacs", "micro", "lite-xl"];

/// Resolve the editor binary from `config.settings_editor` with the canonical fallback chain
/// (mirrors `settings_functions.sh`).
pub fn resolve_editor(preferred: &str, extra_paths: &[std::path::PathBuf]) -> Option<String> {
    let pref = preferred.trim();
    if !pref.is_empty() && command_exists(pref, extra_paths) {
        return Some(pref.to_string());
    }
    for candidate in EDITOR_FALLBACKS {
        if command_exists(candidate, extra_paths) {
            return Some((*candidate).to_string());
        }
    }
    None
}

/// Ensure `~/.config/4ndr0service/config.json` and all base XDG directories exist.
/// Idempotent: preserves existing valid configuration and reports its resolved path.
pub fn init_config(ctx: &mut SuiteContext) -> Result<()> {
    ctx.logger
        .info("=== Verifying / Initializing Configuration & XDG Directories ===");
    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would ensure XDG dirs and config at {}",
            ctx.paths.config_file.display()
        ));
        return Ok(());
    }

    ctx.paths.ensure_xdg_dirs()?;
    if let Some(parent) = ctx.paths.config_file.parent() {
        ensure_dir(parent)?;
    }
    let (cfg, created) = SuiteConfig::load_or_create(&ctx.paths.config_file)?;
    ctx.config = cfg;
    if created {
        ctx.logger.ok(format!(
            "Created default config at {}",
            ctx.paths.config_file.display()
        ));
    } else {
        ctx.logger.ok(format!(
            "Verified existing config at {}",
            ctx.paths.config_file.display()
        ));
    }
    Ok(())
}

/// Log the active configuration path and key values to `SuiteLogger` (surfaced in TUI viewport and CLI).
pub fn log_config_summary(ctx: &SuiteContext) -> Result<()> {
    ctx.logger
        .info("=== Active 4ndr0service-rs Configuration ===");
    ctx.logger.info(format!(
        "Config file   : {}",
        ctx.paths.config_file.display()
    ));
    ctx.logger
        .info(format!("Log file      : {}", ctx.paths.log_file.display()));
    ctx.logger.info(format!(
        "XDG_CONFIG    : {}",
        ctx.paths.xdg_config_home.display()
    ));
    ctx.logger.info(format!(
        "XDG_DATA      : {}",
        ctx.paths.xdg_data_home.display()
    ));
    ctx.logger.info(format!(
        "XDG_CACHE     : {}",
        ctx.paths.xdg_cache_home.display()
    ));
    ctx.logger
        .info(format!("Editor        : {}", ctx.config.settings_editor));
    ctx.logger
        .info(format!("Python version: {}", ctx.config.python_version));
    ctx.logger
        .info(format!("Node version  : {}", ctx.config.node_version));
    ctx.logger.info(format!(
        "Tools counts  : go={}, ruby={}, cargo={}, npm={}, python={}, venv_pipx={}",
        ctx.config.go_tools.len(),
        ctx.config.ruby_gems.len(),
        ctx.config.cargo_tools.len(),
        ctx.config.npm_global_packages.len(),
        ctx.config.python_tools.len(),
        ctx.config.venv_pipx_packages.len(),
    ));
    Ok(())
}

/// Reset `~/.config/4ndr0service/config.json` to freshly detected defaults atomically.
pub fn reset_config(ctx: &mut SuiteContext) -> Result<()> {
    ctx.logger
        .warn("=== Resetting config.json to Default Values ===");
    let fresh = SuiteConfig::default();
    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would reset {} to defaults (python_version: {})",
            ctx.paths.config_file.display(),
            fresh.python_version
        ));
        return Ok(());
    }
    fresh.save_atomic(&ctx.paths.config_file)?;
    ctx.config = fresh;
    ctx.logger.ok(format!(
        "Reset configuration at {} to defaults.",
        ctx.paths.config_file.display()
    ));
    Ok(())
}

/// Launch the configured editor on `config.json` and reload the config afterward.
pub fn open_config_in_editor(ctx: &mut SuiteContext) -> Result<()> {
    if ctx.dry_run {
        let editor = resolve_editor(&ctx.config.settings_editor, &ctx.extra_paths)
            .unwrap_or_else(|| ctx.config.settings_editor.clone());
        ctx.logger.info(format!(
            "[DRY-RUN] Would open {} with {editor}",
            ctx.paths.config_file.display()
        ));
        return Ok(());
    }

    let editor =
        resolve_editor(&ctx.config.settings_editor, &ctx.extra_paths).ok_or_else(|| {
            ServiceError::MissingDependency(
                "No supported editor (vim, nano, emacs, micro, lite-xl) found on PATH".into(),
            )
        })?;

    ctx.logger.info(format!(
        "Opening {} in {editor}...",
        ctx.paths.config_file.display()
    ));
    let status = Command::new(&editor)
        .arg(&ctx.paths.config_file)
        .status()
        .map_err(|e| ServiceError::io(format!("launching editor {editor}"), e))?;

    if !status.success() {
        return Err(ServiceError::CommandFailed {
            label: format!("editor {editor}"),
            exit_code: status.code().unwrap_or(1),
            detail: "editor exited non-zero".into(),
        });
    }

    ctx.reload_config()?;
    ctx.logger.ok("Configuration reloaded.");
    Ok(())
}

/// Atomically update a scalar configuration key (`settings_editor`, `python_version`, `node_version`,
/// or custom key) and persist `config.json`.
pub fn set_config_value(ctx: &mut SuiteContext, key: &str, value: &str) -> Result<()> {
    let k = key.trim();
    let v = value.trim();
    if k.is_empty() || v.is_empty() {
        return Err(ServiceError::Validation(
            "Both config key and value must be non-empty.".into(),
        ));
    }

    ctx.config.set_scalar(k, v.to_string());
    ctx.save_config()?;
    ctx.logger.ok(format!("Updated config key '{k}' = '{v}'."));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn config_init_show_set_and_reset_lifecycle() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, false).expect("init");

        init_config(&mut ctx).expect("init_config idempotent");
        set_config_value(&mut ctx, "node_version", "22.11.0").expect("set node_version");
        ctx.reload_config().expect("reload");
        assert_eq!(ctx.config.node_version, "22.11.0");

        log_config_summary(&ctx).expect("log_config_summary");
        assert!(ctx
            .logger
            .recent_lines()
            .iter()
            .any(|l| l.contains("22.11.0")));

        reset_config(&mut ctx).expect("reset_config");
        assert_eq!(ctx.config.node_version, "lts/*");
    }
}
