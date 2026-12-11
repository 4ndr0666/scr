use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, install_sys_pkg, run_bounded};
use crate::paths::ensure_dir;

/// Optimize the Go toolchain and global tools (mirrors `service/optimize_go.sh`):
/// 1. Ensure `go` is installed (via pacman if absent)
/// 2. Enforce XDG `GOPATH` and `GOMODCACHE`
/// 3. Install/sync every configured tool in `config.go_tools` (600s bound each)
/// 4. Run `go clean -cache` (300s bound)
pub fn optimize_go(ctx: &SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting Go Optimization ===");

    if !command_exists("go", &ctx.extra_paths) {
        ctx.logger
            .warn("Go not found. Attempting installation via Pacman...");
        install_sys_pkg(&ctx.logger, "go", ctx.dry_run)?;
    }

    if !ctx.dry_run && !command_exists("go", &ctx.extra_paths) {
        ctx.logger.fail("Go installation failed or not in PATH.");
        return Err(ServiceError::MissingDependency(
            "go binary not found in PATH".into(),
        ));
    }

    if !ctx.dry_run {
        ensure_dir(&ctx.paths.go_path)?;
        ensure_dir(&ctx.paths.go_mod_cache)?;
    }

    let mut spec = ctx.exec_spec();
    spec.env_overrides.insert(
        "GOPATH".into(),
        ctx.paths.go_path.to_string_lossy().into_owned(),
    );
    spec.env_overrides.insert(
        "GOMODCACHE".into(),
        ctx.paths.go_mod_cache.to_string_lossy().into_owned(),
    );

    if !ctx.config.go_tools.is_empty() {
        ctx.logger.info("Synchronizing Go tools...");
        for tool in &ctx.config.go_tools {
            let trimmed = tool.trim();
            if trimmed.is_empty() {
                continue;
            }
            ctx.logger.info(format!("Installing/Updating {trimmed}..."));
            let label = format!("go install {trimmed}");
            if let Err(err) =
                run_bounded(&ctx.logger, 600, &label, "go", &["install", trimmed], &spec)
            {
                ctx.logger
                    .warn(format!("Failed to install Go tool {trimmed}: {err}"));
            }
        }
    }

    ctx.logger.info("Pruning Go build cache...");
    if let Err(err) = run_bounded(
        &ctx.logger,
        300,
        "go clean -cache",
        "go",
        &["clean", "-cache"],
        &spec,
    ) {
        ctx.logger
            .warn(format!("Go cache clean reported an error: {err}"));
    }

    ctx.logger.ok("Go optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn optimize_go_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_go(&ctx).expect("dry-run go optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("Go optimization complete."));
    }
}
