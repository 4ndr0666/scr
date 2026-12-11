use std::fs;
use std::os::unix::fs::symlink;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use crate::config::SuiteConfig;
use crate::error::{Result, ServiceError};
use crate::exec::ExecSpec;
use crate::logging::SuiteLogger;
use crate::paths::{ensure_dir, SuitePaths};

/// Shared runtime context passed across all services, audits, Hive operations,
/// cleanup vectors, plugins, and TUI/CLI controllers.
#[derive(Debug, Clone)]
pub struct SuiteContext {
    pub paths: SuitePaths,
    pub logger: SuiteLogger,
    pub config: SuiteConfig,
    pub dry_run: bool,
    pub fix_mode: bool,
    pub report_mode: bool,
    pub extra_paths: Vec<PathBuf>,
    pub cancel_flag: Arc<AtomicBool>,
}

impl SuiteContext {
    /// Initialize the suite from live environment paths:
    /// 1. Ensure XDG directories exist (including `~/.config/4ndr0service`)
    /// 2. Rotate `service.log` if > 512 KiB
    /// 3. Prepend `XDG_BIN_HOME`, pyenv, cargo, and go bin dirs
    /// 4. Load or atomically create `~/.config/4ndr0service/config.json` (fail-closed on corrupt JSON)
    pub fn init(paths: SuitePaths, quiet_console: bool, dry_run: bool) -> Result<Self> {
        paths.ensure_xdg_dirs()?;
        if let Some(cfg_dir) = paths.config_file.parent() {
            ensure_dir(cfg_dir)?;
        }
        let logger = SuiteLogger::new(paths.log_file.clone(), quiet_console);
        logger.rotate_if_large();

        let (config, created) = SuiteConfig::load_or_create(&paths.config_file)?;
        if created {
            logger.ok(format!(
                "Created default config at {} (python_version: {})",
                paths.config_file.display(),
                config.python_version
            ));
        } else {
            logger.info(format!(
                "Loaded config from {} (python_version: {}, node_version: {})",
                paths.config_file.display(),
                config.python_version,
                config.node_version
            ));
        }

        let extra_paths = vec![
            paths.xdg_bin_home.clone(),
            paths.pyenv_root.join("shims"),
            paths.pyenv_root.join("bin"),
            paths.cargo_home.join("bin"),
            paths.go_path.join("bin"),
        ];

        logger.ok("4ndr0service-rs initialized.");

        Ok(Self {
            paths,
            logger,
            config,
            dry_run,
            fix_mode: false,
            report_mode: false,
            extra_paths,
            cancel_flag: Arc::new(AtomicBool::new(false)),
        })
    }

    pub fn is_cancelled(&self) -> bool {
        self.cancel_flag.load(Ordering::Relaxed)
    }

    pub fn request_cancel(&self) {
        self.cancel_flag.store(true, Ordering::Relaxed);
    }

    pub fn reset_cancel(&self) {
        self.cancel_flag.store(false, Ordering::Relaxed);
    }

    pub fn reload_config(&mut self) -> Result<()> {
        let (cfg, _) = SuiteConfig::load_or_create(&self.paths.config_file)?;
        self.config = cfg;
        Ok(())
    }

    pub fn save_config(&self) -> Result<()> {
        if self.dry_run {
            self.logger.info(format!(
                "[DRY-RUN] Would save config to {}",
                self.paths.config_file.display()
            ));
            return Ok(());
        }
        self.config.save_atomic(&self.paths.config_file)
    }

    pub fn exec_spec(&self) -> ExecSpec {
        ExecSpec {
            prepend_paths: self.extra_paths.clone(),
            dry_run: self.dry_run,
            cancel_flag: Some(Arc::clone(&self.cancel_flag)),
            stream_output: true,
            ..ExecSpec::default()
        }
    }

    /// Enforce Ghost Link Integrity (`${PYENV_ROOT}/env -> ${VENV_HOME}/venv`).
    /// D-13 fix: ensures target directory exists before creating the symlink so
    /// the bridge is never dangling.
    pub fn ensure_ghost_link(&self) -> Result<()> {
        let ghost_link = self.paths.ghost_link();
        let target = self.paths.main_hive_venv();

        if self.dry_run {
            if !ghost_link.is_symlink() {
                self.logger.warn(format!(
                    "[DRY-RUN] Ghost Link anomaly detected; would link {} -> {}",
                    ghost_link.display(),
                    target.display()
                ));
            } else {
                self.logger.info("Ghost Link stable.");
            }
            return Ok(());
        }

        ensure_dir(&target)?;
        if let Some(parent) = ghost_link.parent() {
            ensure_dir(parent)?;
        }

        let needs_link = match fs::symlink_metadata(&ghost_link) {
            Ok(meta) if meta.file_type().is_symlink() => fs::read_link(&ghost_link)
                .map(|p| p != target)
                .unwrap_or(true),
            Ok(_) => true,
            Err(_) => true,
        };

        if needs_link {
            self.logger
                .warn("Ghost Link anomaly detected. Restoring bridge...");
            if ghost_link.exists() || fs::symlink_metadata(&ghost_link).is_ok() {
                let _ = fs::remove_file(&ghost_link);
            }
            symlink(&target, &ghost_link).map_err(|e| {
                ServiceError::io(
                    format!("linking {} -> {}", ghost_link.display(), target.display()),
                    e,
                )
            })?;
            self.logger.ok(format!(
                "Ghost Link established: {} -> {}",
                ghost_link.display(),
                target.display()
            ));
        } else {
            self.logger.info("Ghost Link stable.");
        }

        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn context_init_and_ghost_link_are_idempotent() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, false).expect("init");
        assert!(ctx.paths.config_file.is_file());
        assert!(!ctx.is_cancelled());
        ctx.request_cancel();
        assert!(ctx.is_cancelled());
        ctx.reset_cancel();
        assert!(!ctx.is_cancelled());

        ctx.ensure_ghost_link().expect("first ghost link");
        let link_target = fs::read_link(ctx.paths.ghost_link()).expect("read_link");
        assert_eq!(link_target, ctx.paths.main_hive_venv());
        assert!(ctx.paths.main_hive_venv().is_dir());

        // Second call is idempotent
        ctx.ensure_ghost_link().expect("second ghost link");
    }
}
