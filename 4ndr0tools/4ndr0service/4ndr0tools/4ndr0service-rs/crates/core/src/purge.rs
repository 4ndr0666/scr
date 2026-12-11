use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::process::{Command, Stdio};

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, run_bounded};
use crate::hive::purge_hive_anomalies;

/// Remove broken symlinks directly inside `bin_dir` (maxdepth 1).
pub fn prune_broken_symlinks(bin_dir: &Path, dry_run: bool) -> usize {
    if !bin_dir.is_dir() {
        return 0;
    }
    let mut removed = 0usize;
    let Ok(entries) = fs::read_dir(bin_dir) else {
        return 0;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if let Ok(meta) = fs::symlink_metadata(&path) {
            if meta.file_type().is_symlink()
                && !path.exists()
                && (dry_run || fs::remove_file(&path).is_ok())
            {
                removed += 1;
            }
        }
    }
    removed
}

/// Recursively remove `__pycache__` directories under `root` up to `max_depth`.
pub fn liquidate_pycache(root: &Path, max_depth: usize, dry_run: bool) -> usize {
    if !root.is_dir() {
        return 0;
    }
    pycache_recursive(root, 0, max_depth, dry_run)
}

fn pycache_recursive(dir: &Path, depth: usize, max_depth: usize, dry_run: bool) -> usize {
    if depth > max_depth {
        return 0;
    }
    let mut removed = 0usize;
    let Ok(entries) = fs::read_dir(dir) else {
        return 0;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() && !path.is_symlink() {
            if path.file_name().and_then(|n| n.to_str()) == Some("__pycache__") {
                if dry_run || fs::remove_dir_all(&path).is_ok() {
                    removed += 1;
                }
            } else if depth < max_depth {
                removed += pycache_recursive(&path, depth + 1, max_depth, dry_run);
            }
        }
    }
    removed
}

/// Make all files/dirs under `root` user-writable before deletion (mirrors `prunesys` Cargo chmod u+w).
fn make_writable_recursive(root: &Path) {
    if let Ok(meta) = fs::symlink_metadata(root) {
        if !meta.file_type().is_symlink() {
            let mode = meta.permissions().mode() | 0o200;
            let _ = fs::set_permissions(root, fs::Permissions::from_mode(mode));
        }
        if meta.is_dir() {
            if let Ok(entries) = fs::read_dir(root) {
                for entry in entries.flatten() {
                    make_writable_recursive(&entry.path());
                }
            }
        }
    }
}

/// Deep Clean / Purge Matrix (mirrors `purge_matrix.sh`):
/// Requires explicit `force == true` (or `ctx.dry_run`) to prevent accidental destructive execution.
/// 1. Liquidate `--site-packages` and `.venv` anomalies under `VENV_HOME`
/// 2. Delete broken symlinks in `BIN_DIR` (maxdepth 1)
/// 3. Detect dead `/usr/lib/python3.*` != active system python and rebuild AUR orphans via `paru`/`yay`
/// 4. Liquidate `__pycache__` under `XDG_CONFIG_HOME` & `XDG_DATA_HOME`
pub fn run_purge_matrix(ctx: &SuiteContext, force: bool) -> Result<()> {
    if !force && !ctx.dry_run {
        return Err(ServiceError::Validation(
            "purge_matrix is destructive and requires --force (or --dry-run to preview).".into(),
        ));
    }

    ctx.logger
        .info("=== Starting Deep Clean (Purge Matrix) ===");

    let anomalies = purge_hive_anomalies(&ctx.paths.venv_home, ctx.dry_run);
    ctx.logger.info(format!(
        "Hive anomalies liquidated in {}: {anomalies}",
        ctx.paths.venv_home.display()
    ));

    let broken = prune_broken_symlinks(&ctx.paths.bin_dir, ctx.dry_run);
    ctx.logger.info(format!(
        "Broken symlinks pruned in {}: {broken}",
        ctx.paths.bin_dir.display()
    ));

    // Scan /usr/lib/python3.* for orphaned packages from older system Python minor versions
    if !ctx.dry_run && Path::new("/usr/lib").is_dir() && command_exists("pacman", &ctx.extra_paths)
    {
        let active_minor = Command::new("python3")
            .args([
                "-c",
                "import sys; print(f'python{sys.version_info.major}.{sys.version_info.minor}')",
            ])
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .output()
            .ok()
            .filter(|o| o.status.success())
            .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
            .unwrap_or_default();

        if !active_minor.is_empty() {
            if let Ok(entries) = fs::read_dir("/usr/lib") {
                for entry in entries.flatten() {
                    let name = entry.file_name().to_string_lossy().into_owned();
                    if name.starts_with("python3.") && name != active_minor {
                        let dead_dir = entry.path();
                        ctx.logger.warn(format!(
                            "Detected legacy Python directory {} (active: {active_minor}). Checking pacman ownership...",
                            dead_dir.display()
                        ));
                        let spec = ctx.exec_spec();
                        if let Ok(out) = run_bounded(
                            &ctx.logger,
                            60,
                            &format!("pacman -Qoq {}", dead_dir.display()),
                            "pacman",
                            &["-Qoq", &dead_dir.to_string_lossy()],
                            &spec,
                        ) {
                            let pkgs: Vec<&str> = out
                                .stdout
                                .lines()
                                .map(str::trim)
                                .filter(|s| !s.is_empty())
                                .collect();
                            if !pkgs.is_empty() {
                                let aur_helper = if command_exists("paru", &ctx.extra_paths) {
                                    Some("paru")
                                } else if command_exists("yay", &ctx.extra_paths) {
                                    Some("yay")
                                } else {
                                    None
                                };
                                if let Some(helper) = aur_helper {
                                    let mut args =
                                        vec!["-S", "--rebuild", "--noconfirm", "--needed"];
                                    args.extend(pkgs.iter().copied());
                                    if let Err(err) = run_bounded(
                                        &ctx.logger,
                                        900,
                                        &format!("{helper} rebuild legacy python orphans"),
                                        helper,
                                        &args,
                                        &spec,
                                    ) {
                                        ctx.logger.warn(format!("AUR rebuild warning: {err}"));
                                    }
                                } else {
                                    ctx.logger.warn(format!(
                                        "Orphaned packages found ({}) but neither paru nor yay is installed.",
                                        pkgs.join(", ")
                                    ));
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    let pycache_cfg = liquidate_pycache(&ctx.paths.xdg_config_home, 6, ctx.dry_run);
    let pycache_data = liquidate_pycache(&ctx.paths.xdg_data_home, 6, ctx.dry_run);
    ctx.logger.info(format!(
        "Liquidated __pycache__ directories: {} (config), {} (data).",
        pycache_cfg, pycache_data
    ));

    ctx.logger.ok("Purge Matrix complete.");
    Ok(())
}

/// Unified 6-ecosystem non-destructive cache prune (mirrors `prunesys`):
/// 1. Node / Yarn / NPM
/// 2. Cargo (chmod u+w + registry/cache, registry/src, git/checkouts)
/// 3. Ruby / Bundler
/// 4. Go (`go clean -cache -modcache`, `GOPATH/pkg/mod`, `go-build`)
/// 5. Docker / Podman (`system prune -f`, `builder prune -f`)
/// 6. Python (`pip cache purge`, `poetry cache clear`, `~/.cache/pip`, bounded `__pycache__`)
pub fn run_prunesys(ctx: &SuiteContext) -> Result<()> {
    ctx.logger
        .info("=== Starting Unified System Cache Prune (prunesys) ===");
    let spec = ctx.exec_spec();

    // 1. Node / Yarn / NPM
    if command_exists("npm", &spec.prepend_paths) {
        let _ = run_bounded(
            &ctx.logger,
            180,
            "npm cache clean --force",
            "npm",
            &["cache", "clean", "--force"],
            &spec,
        );
    }
    if command_exists("yarn", &spec.prepend_paths) {
        let _ = run_bounded(
            &ctx.logger,
            180,
            "yarn cache clean",
            "yarn",
            &["cache", "clean"],
            &spec,
        );
    }

    // 2. Cargo caches (chmod u+w before removing read-only crate sources)
    for sub in ["registry/cache", "registry/src", "git/checkouts"] {
        let target = ctx.paths.cargo_home.join(sub);
        if target.is_dir() {
            if ctx.dry_run {
                ctx.logger.info(format!(
                    "[DRY-RUN] Would prune Cargo cache {}",
                    target.display()
                ));
            } else {
                make_writable_recursive(&target);
                let _ = fs::remove_dir_all(&target);
            }
        }
    }

    // 3. Ruby / Bundler
    if command_exists("gem", &spec.prepend_paths) {
        let _ = run_bounded(&ctx.logger, 180, "gem cleanup", "gem", &["cleanup"], &spec);
    }
    if command_exists("bundle", &spec.prepend_paths) {
        let _ = run_bounded(
            &ctx.logger,
            180,
            "bundle clean --force",
            "bundle",
            &["clean", "--force"],
            &spec,
        );
    }

    // 4. Go caches
    if command_exists("go", &spec.prepend_paths) {
        let _ = run_bounded(
            &ctx.logger,
            180,
            "go clean -cache -modcache",
            "go",
            &["clean", "-cache", "-modcache"],
            &spec,
        );
    }
    let go_build_cache = ctx.paths.xdg_cache_home.join("go-build");
    if go_build_cache.is_dir() {
        if ctx.dry_run {
            ctx.logger.info(format!(
                "[DRY-RUN] Would prune {}",
                go_build_cache.display()
            ));
        } else {
            let _ = fs::remove_dir_all(&go_build_cache);
        }
    }

    // 5. Docker / Podman
    for container_cli in ["docker", "podman"] {
        if command_exists(container_cli, &spec.prepend_paths) {
            let _ = run_bounded(
                &ctx.logger,
                180,
                &format!("{container_cli} system prune -f"),
                container_cli,
                &["system", "prune", "-f"],
                &spec,
            );
            let _ = run_bounded(
                &ctx.logger,
                180,
                &format!("{container_cli} builder prune -f"),
                container_cli,
                &["builder", "prune", "-f"],
                &spec,
            );
        }
    }

    // 6. Python caches
    for pip_bin in ["pip", "pip3"] {
        if command_exists(pip_bin, &spec.prepend_paths) {
            let _ = run_bounded(
                &ctx.logger,
                120,
                &format!("{pip_bin} cache purge"),
                pip_bin,
                &["cache", "purge"],
                &spec,
            );
            break;
        }
    }
    let pip_cache = ctx.paths.xdg_cache_home.join("pip");
    if pip_cache.is_dir() {
        if ctx.dry_run {
            ctx.logger
                .info(format!("[DRY-RUN] Would prune {}", pip_cache.display()));
        } else {
            let _ = fs::remove_dir_all(&pip_cache);
        }
    }
    let pyc_count = liquidate_pycache(&ctx.paths.xdg_cache_home, 4, ctx.dry_run);
    ctx.logger.info(format!(
        "Pruned {pyc_count} __pycache__ directory(ies) under {}.",
        ctx.paths.xdg_cache_home.display()
    ));

    ctx.logger
        .ok("Unified system cache prune (prunesys) complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use std::os::unix::fs::symlink;
    use tempfile::tempdir;

    #[test]
    fn purge_matrix_requires_force_and_cleans_broken_links_and_pycache() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, false).expect("init");

        // Without force, live purge_matrix must refuse
        assert!(run_purge_matrix(&ctx, false).is_err());

        // Seed broken symlink + valid symlink + __pycache__
        let broken = ctx.paths.bin_dir.join("dead_link");
        symlink("/nonexistent/target/bin", &broken).expect("broken link");

        let real_bin = td.path().join("real_bin");
        fs::write(&real_bin, b"ok").expect("real_bin");
        let valid = ctx.paths.bin_dir.join("live_link");
        symlink(&real_bin, &valid).expect("valid link");

        let pycache = ctx.paths.xdg_data_home.join("pkg").join("__pycache__");
        fs::create_dir_all(&pycache).expect("pycache");

        run_purge_matrix(&ctx, true).expect("forced purge_matrix");
        assert!(fs::symlink_metadata(&broken).is_err());
        assert!(valid.exists());
        assert!(!pycache.exists());
    }

    #[test]
    fn prunesys_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        run_prunesys(&ctx).expect("dry-run prunesys");
        assert!(ctx
            .logger
            .recent_lines()
            .join("\n")
            .contains("prunesys) complete."));
    }
}
