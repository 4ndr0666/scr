use std::fs;
use std::path::Path;
use std::time::{Duration, SystemTime};

use crate::context::SuiteContext;
use crate::error::Result;
use crate::exec::run_bounded;
use crate::paths::ensure_dir;
use crate::services::nvm::apply_nvm_env;

/// Build the NVM-first global npm install command for Electron packages.
/// Always sources `$NVM_DIR/nvm.sh` when present so user-writable NVM prefixes are
/// preferred over root-owned `/usr/lib/node_modules` (prevents `EACCES`).
pub fn electron_npm_install_command(pkg: &str) -> String {
    format!(r#"set -e; [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"; npm install -g "{pkg}""#)
}

/// Scrub files older than `max_age_days` inside `dir` (used for `ELECTRON_CACHE`).
pub fn scrub_old_files(dir: &Path, max_age_days: u64, dry_run: bool) -> usize {
    if !dir.is_dir() {
        return 0;
    }
    let cutoff = SystemTime::now()
        .checked_sub(Duration::from_secs(max_age_days.saturating_mul(86_400)))
        .unwrap_or(SystemTime::UNIX_EPOCH);
    scrub_recursive(dir, cutoff, dry_run)
}

fn scrub_recursive(dir: &Path, cutoff: SystemTime, dry_run: bool) -> usize {
    let mut removed = 0usize;
    let Ok(entries) = fs::read_dir(dir) else {
        return 0;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() && !path.is_symlink() {
            removed += scrub_recursive(&path, cutoff, dry_run);
        } else if path.is_file()
            && fs::metadata(&path)
                .and_then(|m| m.modified())
                .map(|mtime| mtime < cutoff)
                .unwrap_or(false)
            && (dry_run || fs::remove_file(&path).is_ok())
        {
            removed += 1;
        }
    }
    removed
}

/// Optimize Electron runtime & cache (mirrors `service/optimize_electron.sh`):
/// 1. Set `ELECTRON_CACHE` and `ELECTRON_OZONE_PLATFORM_HINT=wayland-egl`
/// 2. Deploy `electron` + `config.electron_tools` globally via NVM-sourced `npm`
/// 3. Check `kernel.unprivileged_userns_clone` (sandbox health advisory)
/// 4. Scrub `ELECTRON_CACHE` files older than 7 days
pub fn optimize_electron(ctx: &SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting Electron Optimization ===");

    if !ctx.dry_run {
        ensure_dir(&ctx.paths.electron_cache)?;
    }

    let mut spec = ctx.exec_spec();
    apply_nvm_env(&mut spec, &ctx.paths.nvm_dir);
    spec.env_overrides.insert(
        "ELECTRON_CACHE".into(),
        ctx.paths.electron_cache.to_string_lossy().into_owned(),
    );
    spec.env_overrides
        .insert("ELECTRON_OZONE_PLATFORM_HINT".into(), "wayland-egl".into());

    let mut packages: Vec<String> = vec!["electron".into()];
    for tool in &ctx.config.electron_tools {
        let t = tool.trim();
        if !t.is_empty() && !packages.iter().any(|p| p == t) {
            packages.push(t.to_string());
        }
    }

    for pkg in &packages {
        ctx.logger
            .info(format!("Deploying Electron package globally: {pkg}..."));
        let cmd = electron_npm_install_command(pkg);
        if let Err(err) = run_bounded(
            &ctx.logger,
            600,
            &format!("npm install -g {pkg}"),
            "bash",
            &["-c", &cmd],
            &spec,
        ) {
            ctx.logger
                .warn(format!("Electron package {pkg} install warning: {err}"));
        }
    }

    // Kernel userns clone check (non-fatal advisory)
    let userns_path = Path::new("/proc/sys/kernel/unprivileged_userns_clone");
    if let Ok(val) = fs::read_to_string(userns_path) {
        if val.trim() != "1" {
            ctx.logger.warn(
                "kernel.unprivileged_userns_clone != 1; Electron SUID/userns sandbox may require --no-sandbox or sysctl adjustment.",
            );
        } else {
            ctx.logger
                .ok("kernel.unprivileged_userns_clone=1 (Electron sandbox ready).");
        }
    }

    let scrubbed = scrub_old_files(&ctx.paths.electron_cache, 7, ctx.dry_run);
    ctx.logger.info(format!(
        "Scrubbed {scrubbed} Electron cache file(s) older than 7 days."
    ));

    ctx.logger.ok("Electron optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn electron_npm_install_command_always_sources_nvm_first() {
        let cmd = electron_npm_install_command("electron-builder");
        assert!(cmd.contains(r#"[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh""#));
        assert!(cmd.ends_with(r#"npm install -g "electron-builder""#));
    }

    #[test]
    fn optimize_electron_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_electron(&ctx).expect("dry-run electron optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("Electron optimization complete."));
    }
}
