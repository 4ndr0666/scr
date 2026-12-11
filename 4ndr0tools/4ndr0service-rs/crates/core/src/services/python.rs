use std::fs;
use std::path::Path;

use crate::config::detect_python_version;
use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, fetch_pipx_inventory, install_sys_pkg, run_bounded};
use crate::hive::clean_pip_ghosts;
use crate::paths::ensure_dir;

/// Check whether a pipx wrapper script's shebang points to a missing interpreter.
pub fn has_broken_shebang(script_path: &Path) -> bool {
    let Ok(raw) = fs::read_to_string(script_path) else {
        return false;
    };
    let Some(first_line) = raw.lines().next() else {
        return false;
    };
    if let Some(rest) = first_line.strip_prefix("#!") {
        let interp = rest.split_whitespace().next().unwrap_or("");
        if interp.starts_with('/') && !Path::new(interp).exists() {
            return true;
        }
    }
    false
}

/// Optimize the Python toolchain (mirrors `service/optimize_python.sh`):
/// 1. Ensure `pyenv` is present (install if absent)
/// 2. Enforce Ghost Link (`${PYENV_ROOT}/env -> ${VENV_HOME}/venv`, D-06/D-13)
/// 3. Detect/enforce configured `python_version` (`pyenv install -s` 3600s, `pyenv global`, `pyenv rehash`) + persist to `config.json`
/// 4. Run Ghost Exorcism (`clean_pip_ghosts`)
/// 5. Initialize Main Hive venv (`python3 -m venv` 300s)
/// 6. Ensure PEP-668 `pipx` is installed and repair broken pipx shebangs
/// 7. Exact `pipx list --short` sync for `config.python_tools` (D-23 fix)
pub fn optimize_python(ctx: &mut SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting Python Optimization ===");

    if !ctx.dry_run {
        ensure_dir(&ctx.paths.pyenv_root)?;
        ensure_dir(&ctx.paths.venv_home)?;
        ensure_dir(&ctx.paths.pipx_home)?;
        ensure_dir(&ctx.paths.pipx_bin_dir)?;
    }

    let mut spec = ctx.exec_spec();
    spec.env_overrides.insert(
        "PYENV_ROOT".into(),
        ctx.paths.pyenv_root.to_string_lossy().into_owned(),
    );
    spec.env_overrides.insert(
        "PIPX_HOME".into(),
        ctx.paths.pipx_home.to_string_lossy().into_owned(),
    );
    spec.env_overrides.insert(
        "PIPX_BIN_DIR".into(),
        ctx.paths.pipx_bin_dir.to_string_lossy().into_owned(),
    );

    if !command_exists("pyenv", &spec.prepend_paths) {
        ctx.logger
            .warn("pyenv not found. Attempting installation via Pacman...");
        if let Err(err) = install_sys_pkg(&ctx.logger, "pyenv", ctx.dry_run) {
            ctx.logger.warn(format!(
                "Pacman pyenv install unavailable ({err}); trying pyenv.run..."
            ));
            let _ = run_bounded(
                &ctx.logger,
                300,
                "pyenv.run installer",
                "bash",
                &["-c", "curl -fsSL https://pyenv.run | bash"],
                &spec,
            );
        }
    }

    // Enforce Ghost Link before any venv/pipx operations (D-06/D-13)
    ctx.ensure_ghost_link()?;

    // Persist detected python_version if config currently records "unknown"
    if ctx.config.python_version.trim().is_empty() || ctx.config.python_version == "unknown" {
        let detected = detect_python_version();
        if detected != "unknown" {
            ctx.logger.info(format!(
                "Detected active Python version {detected}; persisting to config.json."
            ));
            ctx.config.python_version = detected;
            let _ = ctx.save_config();
        }
    }

    let target_ver = ctx.config.python_version.trim().to_string();
    if !target_ver.is_empty()
        && target_ver != "unknown"
        && command_exists("pyenv", &spec.prepend_paths)
    {
        ctx.logger
            .info(format!("Aligning Pyenv Python version: {target_ver}..."));
        if let Err(err) = run_bounded(
            &ctx.logger,
            3600,
            &format!("pyenv install -s {target_ver}"),
            "pyenv",
            &["install", "-s", &target_ver],
            &spec,
        ) {
            if matches!(err, ServiceError::Cancelled(_)) {
                return Err(err);
            }
            ctx.logger
                .warn(format!("pyenv install -s {target_ver} warning: {err}"));
        } else {
            let _ = run_bounded(
                &ctx.logger,
                60,
                &format!("pyenv global {target_ver}"),
                "pyenv",
                &["global", &target_ver],
                &spec,
            );
            let _ = run_bounded(&ctx.logger, 60, "pyenv rehash", "pyenv", &["rehash"], &spec);
        }
    }

    // Ghost Exorcism
    clean_pip_ghosts(ctx)?;

    // Initialize Main Hive venv
    let main_venv = ctx.paths.main_hive_venv();
    if !main_venv.join("bin").join("python").is_file() {
        ctx.logger.info(format!(
            "Initializing Main Hive venv at {}...",
            main_venv.display()
        ));
        if let Err(err) = run_bounded(
            &ctx.logger,
            300,
            "python3 -m venv main hive",
            "python3",
            &["-m", "venv", &main_venv.to_string_lossy()],
            &spec,
        ) {
            if matches!(err, ServiceError::Cancelled(_)) {
                return Err(err);
            }
            ctx.logger
                .warn(format!("Main Hive venv initialization warning: {err}"));
        }
    }

    // PEP-668 pipx bootstrap & bad-interpreter repair
    let pipx_bin = ctx.paths.pipx_bin_dir.join("pipx");
    if pipx_bin.is_file() && has_broken_shebang(&pipx_bin) {
        ctx.logger
            .warn("Detected broken pipx shebang; reinstalling python-pipx via Pacman...");
        let _ = install_sys_pkg(&ctx.logger, "python-pipx", ctx.dry_run);
    } else if !command_exists("pipx", &spec.prepend_paths) {
        ctx.logger
            .warn("pipx not found. Installing python-pipx via Pacman...");
        let _ = install_sys_pkg(&ctx.logger, "python-pipx", ctx.dry_run);
    }

    // Exact pipx list --short sync queried once per run (D-23 fix)
    if !ctx.config.python_tools.is_empty() {
        ctx.logger
            .info("Synchronizing Python CLI tools via pipx...");
        let pipx_inventory = if ctx.dry_run {
            None
        } else {
            fetch_pipx_inventory(&ctx.logger, &spec)
        };
        for tool in &ctx.config.python_tools {
            if ctx.is_cancelled() {
                return Err(ServiceError::Cancelled("optimize_python".into()));
            }
            let trimmed = tool.trim();
            if trimmed.is_empty() {
                continue;
            }
            if ctx.dry_run {
                ctx.logger.info(format!(
                    "[DRY-RUN] Would verify/install pipx tool: {trimmed}"
                ));
                continue;
            }
            match &pipx_inventory {
                Some(inv) if inv.contains(trimmed) => {
                    ctx.logger
                        .info(format!("pipx tool '{trimmed}' already installed."));
                }
                Some(_) => {
                    ctx.logger
                        .info(format!("Installing pipx tool: {trimmed}..."));
                    if let Err(err) = run_bounded(
                        &ctx.logger,
                        600,
                        &format!("pipx install {trimmed}"),
                        "pipx",
                        &["install", trimmed],
                        &spec,
                    ) {
                        if matches!(err, ServiceError::Cancelled(_)) {
                            return Err(err);
                        }
                        ctx.logger
                            .warn(format!("Failed installing pipx tool {trimmed}: {err}"));
                    }
                }
                None => {
                    ctx.logger.warn(format!(
                        "Skipping '{trimmed}' because pipx inventory query failed."
                    ));
                }
            }
        }
    }

    ctx.logger.ok("Python optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn broken_shebang_detector_flags_missing_interpreter() {
        let td = tempdir().expect("tempdir");
        let bad = td.path().join("bad_pipx");
        fs::write(&bad, "#!/nonexistent/python3.99\nprint('hi')\n").expect("write");
        assert!(has_broken_shebang(&bad));

        let good = td.path().join("good_pipx");
        fs::write(&good, "#!/bin/sh\necho hi\n").expect("write");
        assert!(!has_broken_shebang(&good));
    }

    #[test]
    fn optimize_python_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_python(&mut ctx).expect("dry-run python optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("Python optimization complete."));
    }
}
