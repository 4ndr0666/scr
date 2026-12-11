use std::process::Command;

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::command_exists;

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

/// Launch the configured editor on `config.json` and reload the config afterward.
pub fn open_config_in_editor(ctx: &mut SuiteContext) -> Result<()> {
    let editor =
        resolve_editor(&ctx.config.settings_editor, &ctx.extra_paths).ok_or_else(|| {
            ServiceError::MissingDependency(
                "No supported editor (vim, nano, emacs, micro, lite-xl) found on PATH".into(),
            )
        })?;

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would open {} with {editor}",
            ctx.paths.config_file.display()
        ));
        return Ok(());
    }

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
    fn set_config_value_persists_atomically() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, false).expect("init");

        set_config_value(&mut ctx, "node_version", "22.11.0").expect("set node_version");
        ctx.reload_config().expect("reload");
        assert_eq!(ctx.config.node_version, "22.11.0");
    }
}
