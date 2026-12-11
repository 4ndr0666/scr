use std::fs;
use std::path::Path;

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{run_bounded, ExecSpec};
use crate::paths::ensure_dir;

/// Environment variables that conflict with NVM (D-25 fix).
pub const NPM_CONFLICT_ENV_VARS: &[&str] = &[
    "PREFIX",
    "NPM_CONFIG_PREFIX",
    "npm_config_prefix",
    "NPM_CONFIG_GLOBALCONFIG",
    "npm_config_globalconfig",
];

/// Build the NVM install + prefix-safe activation shell snippet.
/// Note: `--delete-prefix` is an `nvm use` option, never an `nvm install` option.
pub fn nvm_install_command(node_ver: &str) -> String {
    format!(
        r#"set -e; [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"; nvm install "{node_ver}" && nvm use --delete-prefix --silent "{node_ver}""#
    )
}

/// Strip `prefix=...` and `globalconfig=...` lines from `~/.npmrc` (D-25 fix).
/// Returns the number of conflicting lines removed.
pub fn remove_npmrc_prefix_conflict(npmrc_path: &Path, dry_run: bool) -> Result<usize> {
    if !npmrc_path.is_file() {
        return Ok(0);
    }
    let raw = fs::read_to_string(npmrc_path)
        .map_err(|e| ServiceError::io(npmrc_path.display().to_string(), e))?;

    let mut kept = Vec::new();
    let mut removed = 0usize;
    for line in raw.lines() {
        let trimmed = line.trim_start();
        if trimmed.starts_with("prefix=") || trimmed.starts_with("globalconfig=") {
            removed += 1;
        } else {
            kept.push(line);
        }
    }

    if removed > 0 && !dry_run {
        let mut out = kept.join("\n");
        if !out.is_empty() {
            out.push('\n');
        }
        fs::write(npmrc_path, out)
            .map_err(|e| ServiceError::io(npmrc_path.display().to_string(), e))?;
    }

    Ok(removed)
}

/// Apply D-25 environment neutralization onto an `ExecSpec`.
pub fn apply_nvm_env(spec: &mut ExecSpec, nvm_dir: &Path) {
    for var in NPM_CONFLICT_ENV_VARS {
        spec.env_remove.push((*var).to_string());
    }
    spec.env_overrides
        .insert("NVM_DIR".into(), nvm_dir.to_string_lossy().into_owned());
}

/// Optimize NVM and align the configured `node_version` (mirrors `service/optimize_nvm.sh`):
/// 1. Neutralize `~/.npmrc` prefix/globalconfig lines and conflicting env vars (D-25)
/// 2. Install NVM from latest GitHub release tag if `$NVM_DIR/nvm.sh` is missing
/// 3. Run `nvm install <node_version>` + `nvm use --delete-prefix --silent <node_version>` (900s)
///    and `nvm alias default <node_version>` (60s)
pub fn optimize_nvm(ctx: &SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting NVM Optimization ===");

    let npmrc = ctx.paths.home.join(".npmrc");
    let stripped = remove_npmrc_prefix_conflict(&npmrc, ctx.dry_run)?;
    if stripped > 0 {
        ctx.logger.warn(format!(
            "Neutralized {stripped} conflicting prefix/globalconfig directive(s) in {}",
            npmrc.display()
        ));
    }

    if !ctx.dry_run {
        ensure_dir(&ctx.paths.nvm_dir)?;
    }

    let mut spec = ctx.exec_spec();
    apply_nvm_env(&mut spec, &ctx.paths.nvm_dir);

    let nvm_script = ctx.paths.nvm_dir.join("nvm.sh");
    if !nvm_script.is_file() {
        ctx.logger
            .warn("NVM not found. Fetching latest NVM release from GitHub...");
        run_bounded(
            &ctx.logger,
            300,
            "nvm bootstrap",
            "bash",
            &[
                "-c",
                r#"set -euo pipefail
TAG=$(curl -fsSL https://api.github.com/repos/nvm-sh/nvm/releases/latest | grep -m1 '"tag_name"' | sed -E 's/.*"([^"]+)".*/\1/')
TAG="${TAG:-v0.40.1}"
PROFILE=/dev/null curl -fsSL "https://raw.githubusercontent.com/nvm-sh/nvm/${TAG}/install.sh" | bash"#,
            ],
            &spec,
        )?;
    }

    let node_ver = ctx.config.node_version.trim();
    if node_ver.is_empty() {
        return Err(ServiceError::Validation(
            "config.node_version cannot be empty".into(),
        ));
    }

    ctx.logger
        .info(format!("Aligning Node.js version via NVM: {node_ver}..."));
    let install_cmd = nvm_install_command(node_ver);
    run_bounded(
        &ctx.logger,
        900,
        &format!("nvm install {node_ver}"),
        "bash",
        &["-c", &install_cmd],
        &spec,
    )?;

    let alias_cmd = format!(
        r#"set -e; [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"; nvm alias default "{node_ver}""#
    );
    run_bounded(
        &ctx.logger,
        60,
        &format!("nvm alias default {node_ver}"),
        "bash",
        &["-c", &alias_cmd],
        &spec,
    )?;

    ctx.logger.ok("NVM optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn nvm_install_command_applies_delete_prefix_only_to_nvm_use() {
        let cmd = nvm_install_command("22.11.0");
        assert!(cmd.contains(r#"nvm install "22.11.0""#));
        assert!(cmd.contains(r#"nvm use --delete-prefix --silent "22.11.0""#));
        assert!(!cmd.contains("nvm install --delete-prefix"));
    }

    #[test]
    fn remove_npmrc_prefix_conflict_strips_only_conflicting_keys() {
        let td = tempdir().expect("tempdir");
        let npmrc = td.path().join(".npmrc");
        fs::write(
            &npmrc,
            "registry=https://registry.npmjs.org/\nprefix=/usr/local\nglobalconfig=/etc/npmrc\nsave-exact=true\n",
        )
        .expect("write npmrc");

        let removed = remove_npmrc_prefix_conflict(&npmrc, false).expect("strip");
        assert_eq!(removed, 2);
        let after = fs::read_to_string(&npmrc).expect("read");
        assert!(after.contains("registry=https://registry.npmjs.org/"));
        assert!(after.contains("save-exact=true"));
        assert!(!after.contains("prefix="));
        assert!(!after.contains("globalconfig="));
    }

    #[test]
    fn optimize_nvm_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_nvm(&ctx).expect("dry-run nvm optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("NVM optimization complete."));
    }
}
