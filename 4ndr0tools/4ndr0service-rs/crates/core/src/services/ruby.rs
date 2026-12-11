use std::env;
use std::path::PathBuf;
use std::process::{Command, Stdio};

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, install_sys_pkg, run_bounded, ExecSpec};
use crate::paths::ensure_dir;

/// Derive Arch-style `X.Y.0` Ruby API directory (`<GEM_HOME>/ruby/<X.Y.0>/bin`).
pub fn ruby_gem_bin_dir(gem_home: &std::path::Path, version_str: &str) -> PathBuf {
    let mut parts = version_str.trim().split('.');
    let major = parts.next().unwrap_or("3");
    let minor = parts.next().unwrap_or("0");
    gem_home
        .join("ruby")
        .join(format!("{major}.{minor}.0"))
        .join("bin")
}

fn detect_ruby_version() -> String {
    Command::new("ruby")
        .args(["-e", "print RUBY_VERSION"])
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "3.0.0".to_string())
}

/// Quiet boolean probe for whether a Ruby gem is installed under `spec`'s `GEM_HOME`/`GEM_PATH`.
/// Avoids emitting false `[FAIL]` log lines when a gem is simply not installed yet.
fn gem_is_installed(gem_name: &str, spec: &ExecSpec) -> bool {
    let mut cmd = Command::new("gem");
    cmd.args(["list", "-i", gem_name])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    for (k, v) in &spec.env_overrides {
        cmd.env(k, v);
    }
    if !spec.prepend_paths.is_empty() {
        let mut merged: Vec<PathBuf> = spec
            .prepend_paths
            .iter()
            .filter(|d| d.is_dir())
            .cloned()
            .collect();
        if let Some(existing) = env::var_os("PATH") {
            for entry in env::split_paths(&existing) {
                if !merged.contains(&entry) {
                    merged.push(entry);
                }
            }
        }
        if let Ok(joined) = env::join_paths(&merged) {
            cmd.env("PATH", joined);
        }
    }
    cmd.status().map(|s| s.success()).unwrap_or(false)
}

/// Optimize the Ruby environment and gems (mirrors `service/optimize_ruby.sh`):
/// 1. Ensure `ruby` is installed via Pacman if absent
/// 2. Enforce XDG `GEM_HOME`/`GEM_PATH` and Arch `X.Y.0` gem bin path
/// 3. Install/update every gem in `config.ruby_gems` with `--no-document` (600s bound)
/// 4. Run `gem cleanup` (300s bound)
pub fn optimize_ruby(ctx: &SuiteContext) -> Result<()> {
    ctx.logger.info("=== Starting Ruby Optimization ===");

    if !command_exists("ruby", &ctx.extra_paths) {
        ctx.logger
            .warn("Ruby not found. Attempting installation via Pacman...");
        install_sys_pkg(&ctx.logger, "ruby", ctx.dry_run)?;
    }

    if !ctx.dry_run && !command_exists("ruby", &ctx.extra_paths) {
        ctx.logger.fail("Ruby installation failed.");
        return Err(ServiceError::MissingDependency(
            "ruby binary not found in PATH".into(),
        ));
    }

    if !ctx.dry_run {
        ensure_dir(&ctx.paths.gem_home)?;
    }

    let ruby_ver = if ctx.dry_run {
        "3.3.0".to_string()
    } else {
        detect_ruby_version()
    };
    let gem_bin = ruby_gem_bin_dir(&ctx.paths.gem_home, &ruby_ver);

    let mut spec = ctx.exec_spec();
    spec.prepend_paths.insert(0, gem_bin);
    spec.env_overrides.insert(
        "GEM_HOME".into(),
        ctx.paths.gem_home.to_string_lossy().into_owned(),
    );
    spec.env_overrides.insert(
        "GEM_PATH".into(),
        ctx.paths.gem_home.to_string_lossy().into_owned(),
    );

    if !ctx.config.ruby_gems.is_empty() {
        ctx.logger.info("Synchronizing Ruby gems...");
        for gem in &ctx.config.ruby_gems {
            let trimmed = gem.trim();
            if trimmed.is_empty() {
                continue;
            }
            let installed = !ctx.dry_run && gem_is_installed(trimmed, &spec);

            if installed {
                ctx.logger.info(format!("Updating gem: {trimmed}..."));
                if let Err(err) = run_bounded(
                    &ctx.logger,
                    600,
                    &format!("gem update {trimmed}"),
                    "gem",
                    &["update", "--no-document", trimmed],
                    &spec,
                ) {
                    ctx.logger
                        .warn(format!("Failed to update gem {trimmed}: {err}"));
                }
            } else {
                ctx.logger.info(format!("Installing gem: {trimmed}..."));
                if let Err(err) = run_bounded(
                    &ctx.logger,
                    600,
                    &format!("gem install {trimmed}"),
                    "gem",
                    &["install", "--no-document", trimmed],
                    &spec,
                ) {
                    ctx.logger
                        .warn(format!("Failed to install gem {trimmed}: {err}"));
                }
            }
        }
    }

    ctx.logger.info("Cleaning up obsolete Ruby gem versions...");
    if let Err(err) = run_bounded(&ctx.logger, 300, "gem cleanup", "gem", &["cleanup"], &spec) {
        ctx.logger
            .warn(format!("gem cleanup reported an error: {err}"));
    }

    ctx.logger.ok("Ruby optimization complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use std::path::Path;
    use tempfile::tempdir;

    #[test]
    fn ruby_gem_bin_dir_normalizes_arch_api_version() {
        let dir = ruby_gem_bin_dir(Path::new("/tmp/gem"), "3.3.5");
        assert_eq!(dir, PathBuf::from("/tmp/gem/ruby/3.3.0/bin"));
    }

    #[test]
    fn optimize_ruby_dry_run_succeeds_in_sandbox() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        optimize_ruby(&ctx).expect("dry-run ruby optimization should succeed");
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("Ruby optimization complete."));
    }
}
