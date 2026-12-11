use std::fs;
use std::path::Path;
use std::time::{Duration, SystemTime};

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, run_bounded};
use crate::paths::ensure_dir;

/// Prune files matching an extension under `dir` whose mtime is older than `max_age_days`.
/// Mirrors the D-05 age-gated pruning contract (`registry/index/*.pack` >7d, `registry/cache/*.crate` >30d).
pub fn prune_files_older_than(dir: &Path, ext: &str, max_age_days: u64, dry_run: bool) -> usize {
    if !dir.is_dir() {
        return 0;
    }
    let cutoff = SystemTime::now()
        .checked_sub(Duration::from_secs(max_age_days.saturating_mul(86_400)))
        .unwrap_or(SystemTime::UNIX_EPOCH);
    prune_recursive(dir, ext, cutoff, dry_run)
}

fn prune_recursive(dir: &Path, ext: &str, cutoff: SystemTime, dry_run: bool) -> usize {
    let mut removed = 0usize;
    let Ok(entries) = fs::read_dir(dir) else {
        return 0;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            removed += prune_recursive(&path, ext, cutoff, dry_run);
        } else if path.is_file()
            && path.extension().and_then(|e| e.to_str()) == Some(ext)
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

/// Optimize the Rust / Cargo toolchain (mirrors `service/optimize_cargo.sh`):
/// 1. Enforce XDG `CARGO_HOME` and `RUSTUP_HOME`
/// 2. Bootstrap rustup if missing (600s), update `stable` (300s), set `default stable`
/// 3. Age-gated cache prune (`registry/index/*.pack` >7d, `registry/cache/*.crate` >30d)
/// 4. Sync `config.cargo_tools` and delta-update via `cargo install-update -a` if available
pub fn optimize_cargo(ctx: &SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting Cargo/Rust Optimization ===");

    if !ctx.dry_run {
        ensure_dir(&ctx.paths.cargo_home)?;
        ensure_dir(&ctx.paths.rustup_home)?;
    }

    let mut spec = ctx.exec_spec();
    spec.env_overrides.insert(
        "CARGO_HOME".into(),
        ctx.paths.cargo_home.to_string_lossy().into_owned(),
    );
    spec.env_overrides.insert(
        "RUSTUP_HOME".into(),
        ctx.paths.rustup_home.to_string_lossy().into_owned(),
    );

    if !command_exists("rustup", &spec.prepend_paths) {
        ctx.logger
            .warn("rustup not found. Bootstrapping Rust toolchain via rustup.rs...");
        run_bounded(
            &ctx.logger,
            600,
            "rustup bootstrap",
            "sh",
            &[
                "-c",
                "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --no-modify-path",
            ],
            &spec,
        )?;
    }

    if !ctx.dry_run && !command_exists("cargo", &spec.prepend_paths) {
        ctx.logger
            .fail("Cargo still unavailable after rustup check.");
        return Err(ServiceError::MissingDependency(
            "cargo binary not found in PATH".into(),
        ));
    }

    ctx.logger.info("Updating Rust stable toolchain...");
    if let Err(err) = run_bounded(
        &ctx.logger,
        300,
        "rustup update stable",
        "rustup",
        &["update", "stable"],
        &spec,
    ) {
        ctx.logger
            .warn(format!("rustup update stable warning: {err}"));
    }
    let _ = run_bounded(
        &ctx.logger,
        60,
        "rustup default stable",
        "rustup",
        &["default", "stable"],
        &spec,
    );

    // D-05 fix: age-gated pruning rather than wiping the entire registry cache.
    let packs_pruned = prune_files_older_than(
        &ctx.paths.cargo_home.join("registry").join("index"),
        "pack",
        7,
        ctx.dry_run,
    );
    let crates_pruned = prune_files_older_than(
        &ctx.paths.cargo_home.join("registry").join("cache"),
        "crate",
        30,
        ctx.dry_run,
    );
    ctx.logger.info(format!(
        "Age-gated Cargo registry prune: {packs_pruned} .pack (>7d), {crates_pruned} .crate (>30d)."
    ));

    if !ctx.config.cargo_tools.is_empty() {
        ctx.logger.info("Synchronizing Cargo tools...");
        let installed_list = if ctx.dry_run {
            String::new()
        } else {
            run_bounded(
                &ctx.logger,
                60,
                "cargo install --list",
                "cargo",
                &["install", "--list"],
                &spec,
            )
            .map(|o| o.stdout)
            .unwrap_or_default()
        };

        for tool in &ctx.config.cargo_tools {
            let trimmed = tool.trim();
            if trimmed.is_empty() {
                continue;
            }
            let already_installed = installed_list
                .lines()
                .any(|line| line.starts_with(&format!("{trimmed} ")));
            if !already_installed {
                ctx.logger
                    .info(format!("Installing Cargo tool: {trimmed}..."));
                if let Err(err) = run_bounded(
                    &ctx.logger,
                    600,
                    &format!("cargo install {trimmed}"),
                    "cargo",
                    &["install", trimmed],
                    &spec,
                ) {
                    ctx.logger
                        .warn(format!("Failed to install Cargo tool {trimmed}: {err}"));
                }
            }
        }

        if command_exists("cargo-install-update", &spec.prepend_paths) {
            ctx.logger
                .info("Running delta update via cargo install-update -a...");
            if let Err(err) = run_bounded(
                &ctx.logger,
                600,
                "cargo install-update -a",
                "cargo",
                &["install-update", "-a"],
                &spec,
            ) {
                ctx.logger
                    .warn(format!("cargo install-update reported an error: {err}"));
            }
        }
    }

    ctx.logger.ok("Cargo/Rust optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn prune_files_older_than_respects_extension_and_dry_run() {
        let td = tempdir().expect("tempdir");
        let idx = td.path().join("registry").join("index");
        fs::create_dir_all(&idx).expect("mkdir");
        let fresh_pack = idx.join("fresh.pack");
        fs::write(&fresh_pack, b"data").expect("write pack");

        // Fresh file must not be pruned with 7-day threshold
        assert_eq!(prune_files_older_than(&idx, "pack", 7, false), 0);
        assert!(fresh_pack.is_file());

        // With 0-day threshold, dry_run counts it without deleting
        let _ = prune_files_older_than(&idx, "pack", 0, true);
        assert!(fresh_pack.is_file());
    }

    #[test]
    fn optimize_cargo_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_cargo(&ctx).expect("dry-run cargo optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("Cargo/Rust optimization complete."));
    }
}
