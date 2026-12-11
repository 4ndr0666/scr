use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Component, Path, PathBuf};

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::command_exists;
use crate::paths::ensure_dir;

/// Directories pruned during SCR executable scanning so build outputs, caches,
/// and vendored dependencies are never turned into global shell aliases.
pub const EXCLUDED_SCAN_DIRS: &[&str] = &[
    ".git",
    "target",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
    "venv",
    ".venv",
    "vendor",
    "pkg",
    "out",
    "coverage",
];

/// Binary/object artifact extensions that must never be aliased.
const EXCLUDED_ARTIFACT_EXTS: &[&str] = &[
    "so", "dll", "dylib", "a", "rlib", "rmeta", "d", "o", "pyc", "pyo", "class", "wasm",
];

/// Return `true` if `path` traverses any excluded build/cache/dependency directory.
pub fn is_in_excluded_dir(path: &Path) -> bool {
    path.components().any(|comp| {
        if let Component::Normal(os_name) = comp {
            let s = os_name.to_string_lossy();
            EXCLUDED_SCAN_DIRS.contains(&s.as_ref())
        } else {
            false
        }
    })
}

/// Determine whether a filename qualifies for collision-safe SCR alias generation:
/// - Must be an executable regular file outside excluded build/cache directories
/// - Not hidden (does not start with `.`) and not a compiled library/build-script artifact
/// - Basename contains `-` or `_` (opt-in custom tool naming convention)
/// - Not already reachable on `PATH` or `extra_paths` (including `$CARGO_HOME/bin`, `$XDG_BIN_HOME`)
pub fn is_eligible_scr_alias(path: &Path, extra_paths: &[PathBuf]) -> Option<String> {
    if is_in_excluded_dir(path) {
        return None;
    }
    let meta = fs::metadata(path).ok()?;
    if !meta.is_file() || (meta.permissions().mode() & 0o111 == 0) {
        return None;
    }
    let name = path.file_name()?.to_str()?;
    if name.is_empty() || name.starts_with('.') || name.starts_with("build-script-") {
        return None;
    }
    if let Some(ext) = path.extension().and_then(|e| e.to_str()) {
        if EXCLUDED_ARTIFACT_EXTS.contains(&ext.to_ascii_lowercase().as_str()) {
            return None;
        }
    }
    if !(name.contains('-') || name.contains('_')) {
        return None;
    }
    if command_exists(name, extra_paths) {
        return None;
    }
    Some(name.to_string())
}

fn scan_scr_executables(dir: &Path, extra_paths: &[PathBuf], out: &mut BTreeMap<String, PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let name = entry.file_name();
        let name_str = name.to_string_lossy();
        if name_str.starts_with('.') || EXCLUDED_SCAN_DIRS.contains(&name_str.as_ref()) {
            continue;
        }
        if path.is_dir() && !path.is_symlink() {
            scan_scr_executables(&path, extra_paths, out);
        } else if let Some(alias_name) = is_eligible_scr_alias(&path, extra_paths) {
            out.entry(alias_name).or_insert(path);
        }
    }
}

/// Parse existing `alias <name>=<target>` entries from a Zsh alias manifest.
pub fn parse_alias_manifest(content: &str) -> BTreeMap<String, PathBuf> {
    let mut out = BTreeMap::new();
    for raw_line in content.lines() {
        let line = raw_line.trim();
        let Some(rest) = line.strip_prefix("alias ") else {
            continue;
        };
        let Some((name, val)) = rest.split_once('=') else {
            continue;
        };
        let name = name.trim();
        if name.is_empty() {
            continue;
        }
        let unquoted = val
            .trim()
            .trim_matches('\'')
            .trim_matches('"')
            .replace("'\\''", "'");
        if !unquoted.is_empty() {
            out.insert(name.to_string(), PathBuf::from(unquoted));
        }
    }
    out
}

/// Audit an existing `tool_aliases.zsh` manifest for stale, build-directory, or PATH-shadowing aliases.
/// Returns a list of human-readable defect strings (empty means clean).
pub fn audit_scr_alias_manifest(ctx: &SuiteContext) -> Vec<String> {
    let manifest = ctx.paths.alias_manifest();
    let Ok(raw) = fs::read_to_string(&manifest) else {
        return Vec::new();
    };
    let mut issues = Vec::new();
    for (name, target) in parse_alias_manifest(&raw) {
        if is_in_excluded_dir(&target) {
            issues.push(format!(
                "alias '{name}' points into excluded build/artifact dir: {}",
                target.display()
            ));
        } else if !target.is_file() {
            issues.push(format!(
                "alias '{name}' points to missing target: {}",
                target.display()
            ));
        } else if command_exists(&name, &ctx.extra_paths) {
            issues.push(format!(
                "alias '{name}' shadows installed executable on PATH ({})",
                target.display()
            ));
        }
    }
    issues
}

/// Generate the collision-safe Zsh alias manifest (`~/.cache/4ndr0service/tool_aliases.zsh`).
/// 1. Staleness gate: skip regeneration if manifest exists, `.scr_dirty` is absent, and manifest has no defects (unless `force`).
/// 2. If `SCR_ROOT` is missing, invalidate stale manifest cleanly.
/// 3. Scan `SCR_ROOT` (pruning `target/`, `node_modules/`, `dist/`, `build/`, etc.),
///    emit `unalias <name> 2>/dev/null || true` for any previously generated alias that was evicted,
///    write atomically via temp file + rename, and clear `.scr_dirty`.
pub fn generate_scr_aliases(ctx: &SuiteContext, force: bool) -> Result<usize> {
    let manifest = ctx.paths.alias_manifest();
    let dirty_flag = ctx.paths.scr_dirty_flag();

    if !ctx.paths.scr_root.is_dir() {
        ctx.logger.warn(format!(
            "SCR_ROOT ({}) does not exist; invalidating stale alias manifest.",
            ctx.paths.scr_root.display()
        ));
        if !ctx.dry_run && manifest.exists() {
            let _ = fs::remove_file(&manifest);
        }
        return Ok(0);
    }

    let existing_issues = audit_scr_alias_manifest(ctx);
    if !force && manifest.is_file() && !dirty_flag.exists() && existing_issues.is_empty() {
        ctx.logger
            .info("SCR Zsh alias manifest is fresh and clean (no .scr_dirty flag); skipping.");
        return Ok(0);
    }

    let previous_aliases: BTreeSet<String> = fs::read_to_string(&manifest)
        .map(|raw| parse_alias_manifest(&raw).into_keys().collect())
        .unwrap_or_default();

    let mut aliases: BTreeMap<String, PathBuf> = BTreeMap::new();
    scan_scr_executables(&ctx.paths.scr_root, &ctx.extra_paths, &mut aliases);

    let pruned: Vec<String> = previous_aliases
        .into_iter()
        .filter(|name| !aliases.contains_key(name))
        .collect();

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would write {} collision-safe Zsh alias(es) (pruning {} stale) to {}",
            aliases.len(),
            pruned.len(),
            manifest.display()
        ));
        return Ok(aliases.len());
    }

    if let Some(parent) = manifest.parent() {
        ensure_dir(parent)?;
    }

    let mut body = String::from(
        "# Auto-generated by 4ndr0service-rs (collision-safe SCR aliases; excludes target/build dirs)\n",
    );
    if !pruned.is_empty() {
        body.push_str("# Self-healed stale/shadowing aliases evicted during regeneration:\n");
        for stale in &pruned {
            body.push_str(&format!("unalias {stale} 2>/dev/null || true\n"));
            ctx.logger
                .warn(format!("Evicted stale/shadowing SCR alias: '{stale}'"));
        }
    }
    for (name, target) in &aliases {
        let escaped = target.to_string_lossy().replace('\'', "'\\''");
        body.push_str(&format!("alias {name}='{escaped}'\n"));
    }

    let tmp = manifest.with_file_name(format!(".tool_aliases.{}.tmp", std::process::id()));
    fs::write(&tmp, body).map_err(|e| ServiceError::io(tmp.display().to_string(), e))?;
    fs::rename(&tmp, &manifest).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        ServiceError::io(manifest.display().to_string(), e)
    })?;

    if dirty_flag.exists() {
        let _ = fs::remove_file(&dirty_flag);
    }

    ctx.logger.ok(format!(
        "Indexed {} SCR Zsh alias(es) into {} (evicted {} stale).",
        aliases.len(),
        manifest.display(),
        pruned.len()
    ));
    Ok(aliases.len())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn scr_alias_gen_filters_build_dirs_and_self_heals_stale_aliases() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, false).expect("init");

        fs::create_dir_all(ctx.paths.scr_root.join("tools")).expect("mkdir tools");
        let eligible = ctx.paths.scr_root.join("tools").join("my_custom_tool");
        fs::write(&eligible, "#!/bin/sh\necho ok\n").expect("write");
        fs::set_permissions(&eligible, fs::Permissions::from_mode(0o755)).expect("chmod");

        // Rust Cargo target/release binary must NEVER be aliased
        let rust_target = ctx
            .paths
            .scr_root
            .join("4ndr0tools/4ndr0service-rs/target/release");
        fs::create_dir_all(&rust_target).expect("mkdir target/release");
        let cargo_bin = rust_target.join("4ndr0service-rs");
        fs::write(&cargo_bin, "#!/bin/sh\necho bin\n").expect("write");
        fs::set_permissions(&cargo_bin, fs::Permissions::from_mode(0o755)).expect("chmod");

        // node_modules executable and shared library must NEVER be aliased
        let nm_bin = ctx.paths.scr_root.join("web/node_modules/.bin");
        fs::create_dir_all(&nm_bin).expect("mkdir node_modules");
        let nm_tool = nm_bin.join("some-tool");
        fs::write(&nm_tool, "#!/bin/sh\necho nm\n").expect("write");
        fs::set_permissions(&nm_tool, fs::Permissions::from_mode(0o755)).expect("chmod");

        // Plain name without hyphen/underscore must be skipped
        let plain = ctx.paths.scr_root.join("tools").join("plainname");
        fs::write(&plain, "#!/bin/sh\necho no\n").expect("write");
        fs::set_permissions(&plain, fs::Permissions::from_mode(0o755)).expect("chmod");

        // Non-executable file must be skipped
        let nonexec = ctx.paths.scr_root.join("tools").join("not_exec");
        fs::write(&nonexec, "text").expect("write");

        // Seed a legacy poisoned manifest containing the old target/release alias
        let manifest = ctx.paths.alias_manifest();
        fs::create_dir_all(manifest.parent().expect("parent")).expect("mkdir cache");
        fs::write(
            &manifest,
            format!("alias 4ndr0service-rs='{}'\n", cargo_bin.display()),
        )
        .expect("seed poisoned manifest");

        // Audit must flag the poisoned target/release alias
        let issues = audit_scr_alias_manifest(&ctx);
        assert_eq!(issues.len(), 1);
        assert!(issues[0].contains("excluded build/artifact dir"));

        // Regenerate without --force: dirty/defect auto-triggers self-healing
        let count = generate_scr_aliases(&ctx, false).expect("generate");
        assert_eq!(count, 1);
        assert!(!ctx.paths.scr_dirty_flag().exists());

        let content = fs::read_to_string(&manifest).expect("read manifest");
        assert!(content.contains("unalias 4ndr0service-rs 2>/dev/null || true"));
        assert!(content.contains("alias my_custom_tool='"));
        assert!(!content.contains("alias 4ndr0service-rs="));
        assert!(!content.contains("some-tool"));
        assert!(!content.contains("plainname"));
        assert!(!content.contains("not_exec"));

        // Post-regeneration audit must be 100% clean
        assert!(audit_scr_alias_manifest(&ctx).is_empty());
    }
}
