use std::fs;
use std::path::Path;

use crate::context::SuiteContext;
use crate::error::Result;
use crate::exec::{command_exists, install_sys_pkg};

/// Surgically remove `.ninja_log` and `.ninja_deps` up to `max_depth` under `root`.
pub fn purge_ninja_caches(root: &Path, max_depth: usize, dry_run: bool) -> usize {
    if !root.is_dir() {
        return 0;
    }
    purge_recursive(root, 0, max_depth, dry_run)
}

fn purge_recursive(dir: &Path, depth: usize, max_depth: usize, dry_run: bool) -> usize {
    if depth > max_depth {
        return 0;
    }
    let mut removed = 0usize;
    let Ok(entries) = fs::read_dir(dir) else {
        return 0;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() && depth < max_depth {
            removed += purge_recursive(&path, depth + 1, max_depth, dry_run);
        } else if path.is_file() {
            if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
                if (name == ".ninja_log" || name == ".ninja_deps")
                    && (dry_run || fs::remove_file(&path).is_ok())
                {
                    removed += 1;
                }
            }
        }
    }
    removed
}

/// Optimize Meson & Ninja build tools (mirrors `service/optimize_meson.sh`):
/// 1. Ensure `meson` and `ninja` are installed via Pacman
/// 2. Purge `.ninja_log` and `.ninja_deps` up to maxdepth 3 in `XDG_CACHE_HOME`
pub fn optimize_meson(ctx: &SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting Meson/Ninja Optimization ===");

    for tool in ["meson", "ninja"] {
        if !command_exists(tool, &ctx.extra_paths) {
            ctx.logger.warn(format!(
                "{tool} not found. Attempting installation via Pacman..."
            ));
            install_sys_pkg(&ctx.logger, tool, ctx.dry_run)?;
        }
    }

    let purged = purge_ninja_caches(&ctx.paths.xdg_cache_home, 3, ctx.dry_run);
    ctx.logger.info(format!(
        "Purged {purged} stale Ninja metadata file(s) under {}.",
        ctx.paths.xdg_cache_home.display()
    ));

    ctx.logger.ok("Meson/Ninja optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn purge_ninja_caches_respects_maxdepth_3() {
        let td = tempdir().expect("tempdir");
        let shallow = td.path().join("a").join("b");
        let deep = td.path().join("a").join("b").join("c").join("d");
        fs::create_dir_all(&deep).expect("mkdir");
        fs::write(shallow.join(".ninja_log"), b"1").expect("write");
        fs::write(shallow.join(".ninja_deps"), b"2").expect("write");
        fs::write(deep.join(".ninja_log"), b"3").expect("write");

        let removed = purge_ninja_caches(td.path(), 3, false);
        assert_eq!(removed, 2);
        assert!(!shallow.join(".ninja_log").exists());
        assert!(!shallow.join(".ninja_deps").exists());
        assert!(deep.join(".ninja_log").exists());
    }

    #[test]
    fn optimize_meson_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_meson(&ctx).expect("dry-run meson optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("Meson/Ninja optimization complete."));
    }
}
