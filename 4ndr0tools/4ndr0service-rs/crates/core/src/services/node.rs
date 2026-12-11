use std::fs;

use crate::context::SuiteContext;
use crate::error::Result;
use crate::exec::run_bounded;
use crate::services::nvm::{apply_nvm_env, optimize_nvm};

/// Packages owned by Corepack that must NOT be overwritten via `npm install -g` (D-12 fix).
pub fn is_corepack_managed(pkg: &str) -> bool {
    matches!(pkg.trim(), "yarn" | "pnpm")
}

/// Optimize the Node.js ecosystem (mirrors `service/optimize_node.sh`):
/// 1. Delegate to `optimize_nvm` prerequisite (D-04 fix)
/// 2. Prune stale Corepack and `_npx` caches
/// 3. Refresh Corepack (`npm install -g corepack@latest`) and enable shims (prevents Node 22.x keyid mismatch)
/// 4. Sync `config.npm_global_packages` while skipping Corepack-managed `yarn`/`pnpm` (D-12)
/// 5. Activate `yarn@stable` & `pnpm@latest` via Corepack (300s) and prune pnpm store only when pnpm activated cleanly
pub fn optimize_node(ctx: &SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting Node.js Optimization ===");

    // D-04 fix: NVM owns Node version alignment; Node delegates to it first.
    optimize_nvm(ctx)?;

    let corepack_cache = ctx.paths.xdg_cache_home.join("node").join("corepack");
    let npx_cache = ctx.paths.home.join(".npm").join("_npx");
    for dir in [&corepack_cache, &npx_cache] {
        if dir.is_dir() {
            if ctx.dry_run {
                ctx.logger
                    .info(format!("[DRY-RUN] Would prune cache dir {}", dir.display()));
            } else if let Err(err) = fs::remove_dir_all(dir) {
                ctx.logger
                    .warn(format!("Could not prune {}: {err}", dir.display()));
            }
        }
    }

    let mut spec = ctx.exec_spec();
    apply_nvm_env(&mut spec, &ctx.paths.nvm_dir);

    let nvm_preamble = r#"set -e; [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"; "#;

    // Refresh Corepack before enabling/preparing so older bundled keyrings (e.g. Node 22.11.0)
    // do not fail with `Cannot find matching keyid` on current npm registry signatures.
    ctx.logger
        .info("Refreshing Corepack runtime and enabling shims...");
    if let Err(err) = run_bounded(
        &ctx.logger,
        180,
        "npm install -g corepack@latest",
        "bash",
        &[
            "-c",
            &format!("{nvm_preamble}npm install -g corepack@latest"),
        ],
        &spec,
    ) {
        ctx.logger
            .warn(format!("corepack@latest refresh warning: {err}"));
    }

    if let Err(err) = run_bounded(
        &ctx.logger,
        120,
        "corepack enable",
        "bash",
        &["-c", &format!("{nvm_preamble}corepack enable")],
        &spec,
    ) {
        ctx.logger.warn(format!("corepack enable warning: {err}"));
    }

    if !ctx.config.npm_global_packages.is_empty() {
        ctx.logger.info("Synchronizing global NPM packages...");
        for pkg in &ctx.config.npm_global_packages {
            let trimmed = pkg.trim();
            if trimmed.is_empty() {
                continue;
            }
            if is_corepack_managed(trimmed) {
                ctx.logger.info(format!(
                    "Skipping '{trimmed}' in npm global sync (managed by Corepack)."
                ));
                continue;
            }
            ctx.logger.info(format!(
                "Installing/Updating npm global package: {trimmed}..."
            ));
            let cmd = format!("{nvm_preamble}npm install -g \"{trimmed}\"");
            if let Err(err) = run_bounded(
                &ctx.logger,
                300,
                &format!("npm install -g {trimmed}"),
                "bash",
                &["-c", &cmd],
                &spec,
            ) {
                ctx.logger
                    .warn(format!("Failed installing npm package {trimmed}: {err}"));
            }
        }
    }

    ctx.logger
        .info("Preparing yarn@stable and pnpm@latest via Corepack...");
    let mut pnpm_ready = ctx.dry_run;
    for target in ["yarn@stable", "pnpm@latest"] {
        let cmd = format!("{nvm_preamble}corepack prepare {target} --activate");
        match run_bounded(
            &ctx.logger,
            300,
            &format!("corepack prepare {target}"),
            "bash",
            &["-c", &cmd],
            &spec,
        ) {
            Ok(_) => {
                if target.starts_with("pnpm@") {
                    pnpm_ready = true;
                }
            }
            Err(err) => {
                ctx.logger
                    .warn(format!("corepack prepare {target} warning: {err}"));
            }
        }
    }

    if pnpm_ready {
        ctx.logger.info("Pruning pnpm store...");
        if let Err(err) = run_bounded(
            &ctx.logger,
            300,
            "pnpm store prune",
            "bash",
            &["-c", &format!("{nvm_preamble}pnpm store prune")],
            &spec,
        ) {
            ctx.logger.warn(format!("pnpm store prune warning: {err}"));
        }
    } else {
        ctx.logger
            .warn("Skipping pnpm store prune because Corepack pnpm activation did not complete.");
    }

    ctx.logger.ok("Node.js optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn corepack_filter_skips_yarn_and_pnpm_only() {
        assert!(is_corepack_managed("yarn"));
        assert!(is_corepack_managed("pnpm"));
        assert!(!is_corepack_managed("typescript"));
        assert!(!is_corepack_managed("eslint"));
    }

    #[test]
    fn optimize_node_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_node(&ctx).expect("dry-run node optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("NVM optimization complete."));
        assert!(joined.contains("npm install -g corepack@latest"));
        assert!(joined.contains("Node.js optimization complete."));
    }
}
