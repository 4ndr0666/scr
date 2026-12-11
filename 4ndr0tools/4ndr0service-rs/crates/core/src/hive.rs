use std::fs;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, run_bounded};
use crate::paths::ensure_dir;

/// Summary of registered vs untracked Python Hive tools.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HiveInventory {
    pub registered_present: Vec<String>,
    pub registered_orphaned: Vec<String>,
    pub untracked_live: Vec<String>,
}

/// Ghost artifact filename matcher mirroring `ascension.sh::clean_pip_ghosts`:
/// `~irtual*`, `-irtual*`, `*virtualenvondemand*`, `*virtualenv-tools3*`.
pub fn is_pip_ghost_name(name: &str) -> bool {
    name.starts_with("~irtual")
        || name.starts_with("-irtual")
        || name.contains("virtualenvondemand")
        || name.contains("virtualenv-tools3")
}

/// Scan a directory (recursively up to depth 4) for pip ghost artifacts and remove them.
fn sweep_ghosts_in_dir(root: &Path, depth: usize, max_depth: usize, dry_run: bool) -> usize {
    if !root.is_dir() || depth > max_depth {
        return 0;
    }
    let mut removed = 0usize;
    let Ok(entries) = fs::read_dir(root) else {
        return 0;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let name = entry.file_name();
        let name_str = name.to_string_lossy();
        if is_pip_ghost_name(&name_str) {
            if dry_run {
                removed += 1;
            } else {
                let res = if path.is_dir() && !path.is_symlink() {
                    fs::remove_dir_all(&path)
                } else {
                    fs::remove_file(&path)
                };
                if res.is_ok() {
                    removed += 1;
                }
            }
        } else if path.is_dir() && !path.is_symlink() && depth < max_depth {
            removed += sweep_ghosts_in_dir(&path, depth + 1, max_depth, dry_run);
        }
    }
    removed
}

/// Exorcise corrupted pip/virtualenv ghost artifacts (mirrors `ascension.sh::clean_pip_ghosts`).
pub fn clean_pip_ghosts(ctx: &SuiteContext) -> Result<usize> {
    ctx.logger
        .info("Scanning Python Hive and Pyenv site-packages for pip ghost artifacts...");

    let targets = [
        ctx.paths.venv_home.clone(),
        ctx.paths.pyenv_root.join("versions"),
        ctx.paths.pipx_home.join("venvs"),
    ];

    let mut total = 0usize;
    for dir in &targets {
        total += sweep_ghosts_in_dir(dir, 0, 4, ctx.dry_run);
    }

    if total > 0 {
        ctx.logger.warn(format!(
            "Exorcised {total} pip ghost artifact(s). Purging pip cache..."
        ));
        let spec = ctx.exec_spec();
        if command_exists("pip", &spec.prepend_paths) {
            let _ = run_bounded(
                &ctx.logger,
                120,
                "pip cache purge",
                "pip",
                &["cache", "purge"],
                &spec,
            );
        }
    } else {
        ctx.logger.ok("No pip ghost artifacts detected.");
    }

    Ok(total)
}

/// Remove `--site-packages` and `.venv` structural anomalies under `VENV_HOME` (mirrors `ascension.sh::run_sync`).
pub fn purge_hive_anomalies(venv_home: &Path, dry_run: bool) -> usize {
    if !venv_home.is_dir() {
        return 0;
    }
    let mut removed = 0usize;
    for anomaly in ["--site-packages", ".venv"] {
        let p = venv_home.join(anomaly);
        if p.exists() || fs::symlink_metadata(&p).is_ok() {
            if dry_run {
                removed += 1;
            } else {
                let res = if p.is_dir() && !p.is_symlink() {
                    fs::remove_dir_all(&p)
                } else {
                    fs::remove_file(&p)
                };
                if res.is_ok() {
                    removed += 1;
                }
            }
        }
    }
    removed
}

/// Synchronize the Python Hive: liquidate anomalies, enforce Ghost Link, run Ghost Exorcism.
pub fn run_sync(ctx: &SuiteContext) -> Result<()> {
    ctx.logger
        .info("=== Starting Python Hive Synchronization (Ascension) ===");

    let anomalies = purge_hive_anomalies(&ctx.paths.venv_home, ctx.dry_run);
    if anomalies > 0 {
        ctx.logger.warn(format!(
            "Liquidated {anomalies} structural anomaly(ies) in {}.",
            ctx.paths.venv_home.display()
        ));
    }

    ctx.ensure_ghost_link()?;
    clean_pip_ghosts(ctx)?;

    ctx.logger.ok("Python Hive synchronization complete.");
    Ok(())
}

/// Inject an isolated Python tool into `VENV_HOME/<pkg>` and symlink its binary into `BIN_DIR`.
/// Mirrors `ascension.sh::install_resilient_tool`.
pub fn install_resilient_tool(ctx: &mut SuiteContext, package: &str) -> Result<PathBuf> {
    let pkg = package.trim();
    if pkg.is_empty() || pkg.contains('/') || pkg.contains("..") {
        return Err(ServiceError::Validation(format!(
            "Invalid Hive package name: '{package}'"
        )));
    }

    ctx.logger
        .info(format!("Injecting isolated Hive tool: {pkg}..."));
    let target_venv = ctx.paths.venv_home.join(pkg);
    let venv_pip = target_venv.join("bin").join("pip");
    let venv_bin = target_venv.join("bin").join(pkg);
    let ghost_bin = ctx.paths.bin_dir.join(pkg);

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would create venv {}, install {}, and bridge {}",
            target_venv.display(),
            pkg,
            ghost_bin.display()
        ));
        return Ok(ghost_bin);
    }

    ensure_dir(&ctx.paths.venv_home)?;
    ensure_dir(&ctx.paths.bin_dir)?;

    let spec = ctx.exec_spec();
    if !venv_pip.is_file() {
        run_bounded(
            &ctx.logger,
            300,
            &format!("python3 -m venv {pkg}"),
            "python3",
            &["-m", "venv", &target_venv.to_string_lossy()],
            &spec,
        )?;
    }

    let pip_str = venv_pip.to_string_lossy().into_owned();
    let _ = run_bounded(
        &ctx.logger,
        300,
        &format!("upgrade pip in {pkg}"),
        &pip_str,
        &["install", "--upgrade", "pip"],
        &spec,
    );

    run_bounded(
        &ctx.logger,
        600,
        &format!("pip install {pkg}"),
        &pip_str,
        &["install", "--upgrade", pkg],
        &spec,
    )?;

    if venv_bin.is_file() {
        if ghost_bin.exists() || fs::symlink_metadata(&ghost_bin).is_ok() {
            let _ = fs::remove_file(&ghost_bin);
        }
        symlink(&venv_bin, &ghost_bin).map_err(|e| {
            ServiceError::io(
                format!("linking {} -> {}", ghost_bin.display(), venv_bin.display()),
                e,
            )
        })?;
        ctx.logger.ok(format!(
            "Bridged Hive binary: {} -> {}",
            ghost_bin.display(),
            venv_bin.display()
        ));
    } else {
        ctx.logger.warn(format!(
            "Package '{pkg}' installed into Hive venv, but no executable matched {}.",
            venv_bin.display()
        ));
    }

    if !ctx.config.python_tools.iter().any(|t| t == pkg) {
        ctx.config.python_tools.push(pkg.to_string());
        ctx.save_config()?;
    }

    Ok(ghost_bin)
}

/// Remove an isolated Python tool from `VENV_HOME/<pkg>`, unlink `BIN_DIR/<pkg>` ONLY if it
/// points inside `target_venv` or is dangling, and prune it from `config.json`.
/// Mirrors `ascension.sh::remove_hive_tool`.
pub fn remove_hive_tool(ctx: &mut SuiteContext, package: &str) -> Result<()> {
    let pkg = package.trim();
    if pkg.is_empty() || pkg.contains('/') || pkg.contains("..") {
        return Err(ServiceError::Validation(format!(
            "Invalid Hive package name: '{package}'"
        )));
    }

    ctx.logger
        .info(format!("Ejecting isolated Hive tool: {pkg}..."));
    let target_venv = ctx.paths.venv_home.join(pkg);
    let ghost_bin = ctx.paths.bin_dir.join(pkg);

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would remove {}, check {}, and prune '{}' from config.json",
            target_venv.display(),
            ghost_bin.display(),
            pkg
        ));
        return Ok(());
    }

    if target_venv.is_dir() {
        fs::remove_dir_all(&target_venv)
            .map_err(|e| ServiceError::io(target_venv.display().to_string(), e))?;
        ctx.logger
            .ok(format!("Removed Hive venv: {}", target_venv.display()));
    } else {
        ctx.logger.warn(format!(
            "Hive venv not present at {}",
            target_venv.display()
        ));
    }

    if let Ok(meta) = fs::symlink_metadata(&ghost_bin) {
        if meta.file_type().is_symlink() {
            let should_unlink = match fs::read_link(&ghost_bin) {
                Ok(dest) => dest.starts_with(&target_venv) || !ghost_bin.exists(),
                Err(_) => true,
            };
            if should_unlink {
                let _ = fs::remove_file(&ghost_bin);
                ctx.logger.ok(format!(
                    "Unlinked owned Ghost Link: {}",
                    ghost_bin.display()
                ));
            } else {
                ctx.logger.warn(format!(
                    "Preserved {} (points outside {}).",
                    ghost_bin.display(),
                    target_venv.display()
                ));
            }
        }
    }

    if ctx.config.remove_python_tool(pkg) {
        ctx.save_config()?;
        ctx.logger
            .ok(format!("Pruned '{pkg}' from config.json python_tools."));
    }

    Ok(())
}

/// Adopt an untracked live venv under `VENV_HOME/<pkg>` into `config.json::python_tools`
/// and bridge its executable into `BIN_DIR/<pkg>` if present and unlinked.
pub fn adopt_hive_tool(ctx: &mut SuiteContext, package: &str) -> Result<()> {
    let pkg = package.trim();
    if pkg.is_empty() || pkg.contains('/') || pkg.contains("..") {
        return Err(ServiceError::Validation(format!(
            "Invalid Hive package name: '{package}'"
        )));
    }

    let target_venv = ctx.paths.venv_home.join(pkg);
    let venv_bin = target_venv.join("bin").join(pkg);
    let ghost_bin = ctx.paths.bin_dir.join(pkg);

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would adopt '{}' from {} into config.json and check Ghost Link {}",
            pkg,
            target_venv.display(),
            ghost_bin.display()
        ));
        return Ok(());
    }

    if !target_venv.is_dir() {
        return Err(ServiceError::Validation(format!(
            "Cannot adopt '{pkg}': live venv directory not found at {}",
            target_venv.display()
        )));
    }

    if !ctx.config.python_tools.iter().any(|t| t == pkg) {
        ctx.config.python_tools.push(pkg.to_string());
        ctx.config.python_tools.sort();
        ctx.config.python_tools.dedup();
        ctx.save_config()?;
        ctx.logger
            .ok(format!("Adopted '{pkg}' into config.json python_tools."));
    } else {
        ctx.logger
            .info(format!("'{pkg}' is already registered in config.json."));
    }

    if venv_bin.is_file() && fs::symlink_metadata(&ghost_bin).is_err() {
        ensure_dir(&ctx.paths.bin_dir)?;
        symlink(&venv_bin, &ghost_bin).map_err(|e| {
            ServiceError::io(
                format!("linking {} -> {}", ghost_bin.display(), venv_bin.display()),
                e,
            )
        })?;
        ctx.logger.ok(format!(
            "Bridged adopted Ghost Link: {} -> {}",
            ghost_bin.display(),
            venv_bin.display()
        ));
    }

    Ok(())
}

/// Prune an orphaned `config.json::python_tools` entry whose venv directory no longer exists.
pub fn prune_orphaned_hive_tool(ctx: &mut SuiteContext, package: &str) -> Result<()> {
    let pkg = package.trim();
    if pkg.is_empty() || pkg.contains('/') || pkg.contains("..") {
        return Err(ServiceError::Validation(format!(
            "Invalid Hive package name: '{package}'"
        )));
    }

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would prune orphaned entry '{}' from config.json python_tools",
            pkg
        ));
        return Ok(());
    }

    if ctx.config.remove_python_tool(pkg) {
        ctx.save_config()?;
        ctx.logger.ok(format!(
            "Pruned orphaned '{pkg}' from config.json python_tools."
        ));
    } else {
        ctx.logger.info(format!(
            "'{pkg}' was not present in config.json python_tools."
        ));
    }
    Ok(())
}

/// Pure read-only scan of `config.json::python_tools` against live directories under `VENV_HOME`.
/// Safe to call from TUI panels without emitting log noise.
pub fn scan_hive_inventory(ctx: &SuiteContext) -> HiveInventory {
    let mut registered_present = Vec::new();
    let mut registered_orphaned = Vec::new();

    for tool in &ctx.config.python_tools {
        let dir = ctx.paths.venv_home.join(tool);
        if dir.is_dir() {
            registered_present.push(tool.clone());
        } else {
            registered_orphaned.push(tool.clone());
        }
    }
    registered_present.sort();
    registered_orphaned.sort();

    let mut untracked_live = Vec::new();
    if let Ok(entries) = fs::read_dir(&ctx.paths.venv_home) {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() && !path.is_symlink() {
                if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
                    if name != "venv"
                        && !name.starts_with('.')
                        && !ctx.config.python_tools.iter().any(|t| t == name)
                    {
                        untracked_live.push(name.to_string());
                    }
                }
            }
        }
    }
    untracked_live.sort();

    HiveInventory {
        registered_present,
        registered_orphaned,
        untracked_live,
    }
}

/// Inspect `config.json::python_tools` against live directories under `VENV_HOME`
/// and log every present, orphaned, and untracked app name with Ghost Link status.
/// Mirrors `ascension.sh::list_hive_tools`.
pub fn list_hive_tools(ctx: &SuiteContext) -> HiveInventory {
    let inv = scan_hive_inventory(ctx);

    ctx.logger.info(format!(
        "Hive Inventory ({}): {} present, {} orphaned, {} untracked live venv(s).",
        ctx.paths.venv_home.display(),
        inv.registered_present.len(),
        inv.registered_orphaned.len(),
        inv.untracked_live.len()
    ));

    if inv.registered_present.is_empty() {
        ctx.logger.info("  Present (registered & live): (none)");
    } else {
        ctx.logger
            .ok(format!("  Present ({}):", inv.registered_present.len()));
        for tool in &inv.registered_present {
            let venv_dir = ctx.paths.venv_home.join(tool);
            let ghost_bin = ctx.paths.bin_dir.join(tool);
            let link_state = match fs::symlink_metadata(&ghost_bin) {
                Ok(m) if m.file_type().is_symlink() && ghost_bin.exists() => "linked",
                Ok(_) if ghost_bin.exists() => "bin-present",
                Ok(_) => "broken-link",
                Err(_) => "unlinked",
            };
            ctx.logger.info(format!(
                "    • {tool} [{link_state}] ({})",
                venv_dir.display()
            ));
        }
    }

    if inv.registered_orphaned.is_empty() {
        ctx.logger
            .info("  Orphaned (in config.json, missing venv): (none)");
    } else {
        ctx.logger
            .warn(format!("  Orphaned ({}):", inv.registered_orphaned.len()));
        for tool in &inv.registered_orphaned {
            ctx.logger.warn(format!(
                "    • {tool} (registered in config.json; venv missing)"
            ));
        }
    }

    if inv.untracked_live.is_empty() {
        ctx.logger
            .info("  Untracked live venvs (not in config.json): (none)");
    } else {
        ctx.logger.info(format!(
            "  Untracked live venvs ({}):",
            inv.untracked_live.len()
        ));
        for tool in &inv.untracked_live {
            let venv_dir = ctx.paths.venv_home.join(tool);
            ctx.logger
                .info(format!("    • {tool} ({})", venv_dir.display()));
        }
    }

    inv
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn hive_sync_ghosts_inventory_and_safe_eject() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, false).expect("init");

        // Seed anomaly + pip ghost
        fs::create_dir_all(ctx.paths.venv_home.join("--site-packages")).expect("anomaly");
        fs::create_dir_all(ctx.paths.venv_home.join("~irtualenv_broken")).expect("ghost");

        run_sync(&ctx).expect("run_sync");
        assert!(!ctx.paths.venv_home.join("--site-packages").exists());
        assert!(!ctx.paths.venv_home.join("~irtualenv_broken").exists());
        assert!(ctx.paths.ghost_link().is_symlink());

        // Seed a fake tool venv + owned symlink + an unrelated foreign symlink
        let black_venv = ctx.paths.venv_home.join("black");
        fs::create_dir_all(black_venv.join("bin")).expect("black venv");
        let black_bin = black_venv.join("bin").join("black");
        fs::write(&black_bin, b"#!/bin/sh\n").expect("write black");
        symlink(&black_bin, ctx.paths.bin_dir.join("black")).expect("link black");

        // Seed untracked venv
        fs::create_dir_all(ctx.paths.venv_home.join("customtool")).expect("untracked");

        let inv = list_hive_tools(&ctx);
        assert!(inv.registered_present.contains(&"black".to_string()));
        assert!(inv.untracked_live.contains(&"customtool".to_string()));
        let logged = ctx.logger.recent_lines().join("\n");
        assert!(
            logged.contains("black [linked]"),
            "missing present tool name in logs: {logged}"
        );
        assert!(
            logged.contains("flake8 (registered in config.json"),
            "missing orphaned tool name in logs: {logged}"
        );
        assert!(
            logged.contains("customtool ("),
            "missing untracked tool name in logs: {logged}"
        );

        // Eject black and confirm symlink + venv + config entry are all cleaned
        remove_hive_tool(&mut ctx, "black").expect("eject black");
        assert!(!black_venv.exists());
        assert!(fs::symlink_metadata(ctx.paths.bin_dir.join("black")).is_err());
        assert!(!ctx.config.python_tools.contains(&"black".to_string()));

        // Adopt untracked 'customtool' and verify registration + Ghost Link creation
        let custom_bin = ctx
            .paths
            .venv_home
            .join("customtool")
            .join("bin")
            .join("customtool");
        fs::create_dir_all(custom_bin.parent().expect("parent")).expect("mkdir bin");
        fs::write(&custom_bin, b"#!/bin/sh\n").expect("write custom bin");
        adopt_hive_tool(&mut ctx, "customtool").expect("adopt customtool");
        assert!(ctx.config.python_tools.contains(&"customtool".to_string()));
        assert!(ctx.paths.bin_dir.join("customtool").is_symlink());

        // Prune orphaned 'flake8' from config.json
        prune_orphaned_hive_tool(&mut ctx, "flake8").expect("prune flake8");
        assert!(!ctx.config.python_tools.contains(&"flake8".to_string()));
    }
}
