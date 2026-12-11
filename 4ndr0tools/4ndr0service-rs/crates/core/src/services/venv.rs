use std::fs;
use std::path::Path;

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, fetch_pipx_inventory, run_bounded};
use crate::paths::ensure_dir;

/// Returns true if a Python version string looks like a pre-release (alpha/beta/rc/dev).
pub fn is_prerelease_python(ver: &str) -> bool {
    let lower = ver.to_ascii_lowercase();
    lower.contains('a') || lower.contains('b') || lower.contains("rc") || lower.contains("dev")
}

/// Remove named cache directories (e.g. `GPUCache`, `Code Cache`) up to `max_depth`.
pub fn scrub_named_dirs(root: &Path, target_name: &str, max_depth: usize, dry_run: bool) -> usize {
    if !root.is_dir() {
        return 0;
    }
    scrub_dir_recursive(root, target_name, 0, max_depth, dry_run)
}

fn scrub_dir_recursive(
    dir: &Path,
    target_name: &str,
    depth: usize,
    max_depth: usize,
    dry_run: bool,
) -> usize {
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
            if path.file_name().and_then(|n| n.to_str()) == Some(target_name) {
                if dry_run || fs::remove_dir_all(&path).is_ok() {
                    removed += 1;
                }
            } else if depth < max_depth {
                removed += scrub_dir_recursive(&path, target_name, depth + 1, max_depth, dry_run);
            }
        }
    }
    removed
}

/// Nuclear Amputation Protocol for a pipx package with corrupted/missing internal metadata:
/// `pipx install --force <pkg>` -> fallback `pipx uninstall <pkg>` -> `rm -rf $PIPX_HOME/venvs/<pkg>` -> reinstall.
fn nuclear_amputate_pipx(ctx: &SuiteContext, pkg: &str, spec: &crate::exec::ExecSpec) {
    ctx.logger.warn(format!(
        "Nuclear Amputation Protocol engaged for pipx package '{pkg}'..."
    ));
    if run_bounded(
        &ctx.logger,
        300,
        &format!("pipx install --force {pkg}"),
        "pipx",
        &["install", "--force", pkg],
        spec,
    )
    .is_ok()
    {
        return;
    }

    let _ = run_bounded(
        &ctx.logger,
        120,
        &format!("pipx uninstall {pkg}"),
        "pipx",
        &["uninstall", pkg],
        spec,
    );

    let corrupt_dir = ctx.paths.pipx_home.join("venvs").join(pkg);
    if !ctx.dry_run && corrupt_dir.is_dir() {
        let _ = fs::remove_dir_all(&corrupt_dir);
    }

    if let Err(err) = run_bounded(
        &ctx.logger,
        600,
        &format!("pipx reinstall {pkg}"),
        "pipx",
        &["install", pkg],
        spec,
    ) {
        ctx.logger.warn(format!(
            "Reinstall after amputation failed for {pkg}: {err}"
        ));
    }
}

/// Optimize virtual environments & pipx (mirrors `service/optimize_venv.sh`):
/// 1. Pre-release Python fallback check against installed `pyenv` stable versions
/// 2. Main Hive venv init & `pip install --upgrade pip`, `pyenv rehash`
/// 3. Nuclear Amputation Protocol for any pipx venv missing `pipx_metadata.json`
/// 4. Sync `config.venv_pipx_packages` via exact `pipx list --short`
/// 5. Scrub `GPUCache` (maxdepth 3 in `XDG_CONFIG_HOME`), `Code Cache` (maxdepth 3 in `XDG_CACHE_HOME`), and `pip cache purge`
pub fn optimize_venv(ctx: &SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting Venv & Pipx Optimization ===");

    if !ctx.dry_run {
        ensure_dir(&ctx.paths.venv_home)?;
        ensure_dir(&ctx.paths.pipx_home)?;
    }

    let mut spec = ctx.exec_spec();
    spec.env_overrides.insert(
        "PIPX_HOME".into(),
        ctx.paths.pipx_home.to_string_lossy().into_owned(),
    );
    spec.env_overrides.insert(
        "PIPX_BIN_DIR".into(),
        ctx.paths.pipx_bin_dir.to_string_lossy().into_owned(),
    );

    if is_prerelease_python(&ctx.config.python_version) {
        ctx.logger.warn(format!(
            "Configured python_version '{}' is a pre-release; checking pyenv for stable fallback...",
            ctx.config.python_version
        ));
        if !ctx.dry_run && command_exists("pyenv", &spec.prepend_paths) {
            if let Ok(out) = run_bounded(
                &ctx.logger,
                30,
                "pyenv versions --bare",
                "pyenv",
                &["versions", "--bare"],
                &spec,
            ) {
                if let Some(stable) = out
                    .stdout
                    .lines()
                    .map(str::trim)
                    .rfind(|v| !v.is_empty() && !is_prerelease_python(v))
                {
                    ctx.logger.info(format!(
                        "Highest installed stable Pyenv version available: {stable}"
                    ));
                }
            }
        }
    }

    let main_venv = ctx.paths.main_hive_venv();
    if !main_venv.join("bin").join("pip").is_file() {
        let _ = run_bounded(
            &ctx.logger,
            300,
            "python3 -m venv main hive",
            "python3",
            &["-m", "venv", &main_venv.to_string_lossy()],
            &spec,
        );
    }

    let main_pip = main_venv.join("bin").join("pip");
    if ctx.dry_run || main_pip.is_file() {
        let pip_str = main_pip.to_string_lossy().into_owned();
        let _ = run_bounded(
            &ctx.logger,
            300,
            "main hive pip upgrade",
            &pip_str,
            &["install", "--upgrade", "pip"],
            &spec,
        );
    }

    if command_exists("pyenv", &spec.prepend_paths) {
        let _ = run_bounded(&ctx.logger, 60, "pyenv rehash", "pyenv", &["rehash"], &spec);
    }

    // Nuclear Amputation scan for pipx venvs missing internal pipx_metadata.json
    let pipx_venvs = ctx.paths.pipx_home.join("venvs");
    if pipx_venvs.is_dir() {
        if let Ok(entries) = fs::read_dir(&pipx_venvs) {
            for entry in entries.flatten() {
                if ctx.is_cancelled() {
                    return Err(ServiceError::Cancelled("optimize_venv".into()));
                }
                let p = entry.path();
                if p.is_dir() && !p.join("pipx_metadata.json").is_file() {
                    if let Some(pkg_name) = p.file_name().and_then(|n| n.to_str()) {
                        nuclear_amputate_pipx(ctx, pkg_name, &spec);
                    }
                }
            }
        }
    }

    // Sync config.venv_pipx_packages via single pipx list --short query
    if !ctx.config.venv_pipx_packages.is_empty() {
        let pipx_inventory = if ctx.dry_run {
            None
        } else {
            fetch_pipx_inventory(&ctx.logger, &spec)
        };
        for pkg in &ctx.config.venv_pipx_packages {
            if ctx.is_cancelled() {
                return Err(ServiceError::Cancelled("optimize_venv".into()));
            }
            let trimmed = pkg.trim();
            if trimmed.is_empty() {
                continue;
            }
            if ctx.dry_run {
                ctx.logger.info(format!(
                    "[DRY-RUN] Would verify/install venv pipx package: {trimmed}"
                ));
                continue;
            }
            match &pipx_inventory {
                Some(inv) if inv.contains(trimmed) => {
                    ctx.logger
                        .info(format!("venv pipx package '{trimmed}' already installed."));
                }
                Some(_) => {
                    let _ = run_bounded(
                        &ctx.logger,
                        600,
                        &format!("pipx install {trimmed}"),
                        "pipx",
                        &["install", trimmed],
                        &spec,
                    );
                }
                None => {
                    ctx.logger.warn(format!(
                        "Skipping venv pipx package '{trimmed}': pipx inventory unavailable."
                    ));
                }
            }
        }
    }

    // Scrub GPUCache (maxdepth 3 in XDG_CONFIG_HOME) & Code Cache (maxdepth 3 in XDG_CACHE_HOME)
    let gpu_scrubbed = scrub_named_dirs(&ctx.paths.xdg_config_home, "GPUCache", 3, ctx.dry_run);
    let code_scrubbed = scrub_named_dirs(&ctx.paths.xdg_cache_home, "Code Cache", 3, ctx.dry_run);
    ctx.logger.info(format!(
        "Scrubbed {gpu_scrubbed} GPUCache and {code_scrubbed} Code Cache directory(ies)."
    ));

    if ctx.dry_run || command_exists("pip", &spec.prepend_paths) {
        let _ = run_bounded(
            &ctx.logger,
            120,
            "pip cache purge",
            "pip",
            &["cache", "purge"],
            &spec,
        );
    }

    ctx.logger.ok("Venv & Pipx optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn prerelease_detector_and_named_dir_scrub_work() {
        assert!(is_prerelease_python("3.14.0a2"));
        assert!(is_prerelease_python("3.13.0rc1"));
        assert!(!is_prerelease_python("3.12.7"));

        let td = tempdir().expect("tempdir");
        let gpu = td.path().join("app").join("GPUCache");
        fs::create_dir_all(&gpu).expect("mkdir");
        fs::write(gpu.join("index"), b"cache").expect("write");

        let count = scrub_named_dirs(td.path(), "GPUCache", 3, false);
        assert_eq!(count, 1);
        assert!(!gpu.exists());
    }

    #[test]
    fn optimize_venv_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_venv(&ctx).expect("dry-run venv optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("Venv & Pipx optimization complete."));
    }
}
