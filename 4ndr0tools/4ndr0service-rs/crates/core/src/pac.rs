//! Modular orchestration bridge for sibling `4ndr0tools/4ndr0pac` (Arch Linux Pacman / AUR manager).
//!
//! Keeps `4ndr0pac` as an independent suite component — zero monolith duplication — while
//! exposing its canonical one-shot directives and interactive UI through `4ndr0service-rs`'s
//! unified TUI, CLI, dry-run, streaming logger, and cancellation runtime.

use std::env;
use std::path::{Path, PathBuf};
use std::process::Command;

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, run_bounded};

/// Canonical `4ndr0pac.sh` directives orchestrated by `4ndr0service-rs`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PacDirective {
    Analyze,
    ArchNews,
    ListAur,
    BySize,
    PackageInfo,
    FindFileOwner,
    UpdateSystem,
    MaintainSystem,
    FixErrors,
    Cleanup,
}

impl PacDirective {
    /// One-shot directive argument accepted by `4ndr0pac.sh`.
    pub fn cli_flag(self) -> &'static str {
        match self {
            Self::Analyze => "s",
            Self::ArchNews => "news",
            Self::ListAur => "n",
            Self::BySize => "x",
            Self::PackageInfo => "p",
            Self::FindFileOwner => "f",
            Self::UpdateSystem => "u",
            Self::MaintainSystem => "m",
            Self::FixErrors => "z",
            Self::Cleanup => "k",
        }
    }

    /// Human-readable label for streaming logs and status banners.
    pub fn label(self) -> &'static str {
        match self {
            Self::Analyze => "4ndr0pac System Analyze (Read-Only)",
            Self::ArchNews => "4ndr0pac Arch Linux News",
            Self::ListAur => "4ndr0pac List AUR & Manual Packages",
            Self::BySize => "4ndr0pac Packages by Size",
            Self::PackageInfo => "4ndr0pac Package Info",
            Self::FindFileOwner => "4ndr0pac Find File Owner",
            Self::UpdateSystem => "4ndr0pac Update System",
            Self::MaintainSystem => "4ndr0pac Maintain System",
            Self::FixErrors => "4ndr0pac Fix Pacman Errors",
            Self::Cleanup => "4ndr0pac Deep Cleanup",
        }
    }

    /// Bounded timeout (seconds) appropriate for each directive.
    pub fn timeout_secs(self) -> u64 {
        match self {
            Self::Analyze | Self::ArchNews | Self::ListAur | Self::BySize => 120,
            Self::PackageInfo | Self::FindFileOwner => 60,
            Self::UpdateSystem | Self::MaintainSystem | Self::FixErrors | Self::Cleanup => 1800,
        }
    }

    /// Whether the directive requires an operand (e.g., package name or file path).
    pub fn requires_arg(self) -> Option<&'static str> {
        match self {
            Self::PackageInfo => Some("package_name"),
            Self::FindFileOwner => Some("file_path"),
            _ => None,
        }
    }
}

/// Resolve the modular `4ndr0pac.sh` backend script in priority order:
/// 1. `ANDR0PAC_BIN` environment override (explicit path)
/// 2. `<SCR_ROOT>/4ndr0tools/4ndr0pac/4ndr0pac.sh`
/// 3. `<XDG_BIN_HOME>/4ndr0pac.sh`, `/usr/local/bin/4ndr0pac.sh`, `/opt/4ndr0pac/4ndr0pac.sh`
/// 4. `4ndr0pac.sh` discovered on `PATH`
pub fn resolve_pac_backend(ctx: &SuiteContext) -> Option<PathBuf> {
    if let Ok(explicit) = env::var("ANDR0PAC_BIN") {
        let p = PathBuf::from(explicit.trim());
        if p.is_file() {
            return Some(p);
        }
    }

    let candidates = [
        ctx.paths
            .scr_root
            .join("4ndr0tools")
            .join("4ndr0pac")
            .join("4ndr0pac.sh"),
        ctx.paths.bin_dir.join("4ndr0pac.sh"),
        PathBuf::from("/usr/local/bin/4ndr0pac.sh"),
        PathBuf::from("/opt/4ndr0pac/4ndr0pac.sh"),
    ];
    for c in candidates {
        if c.is_file() {
            return Some(c);
        }
    }

    find_on_path("4ndr0pac.sh", &ctx.extra_paths)
}

/// Resolve the interactive `4ndr0pac` frontend (Python wrapper) falling back to `4ndr0pac.sh`.
pub fn resolve_pac_frontend(ctx: &SuiteContext) -> Option<PathBuf> {
    let candidates = [
        ctx.paths
            .scr_root
            .join("4ndr0tools")
            .join("4ndr0pac")
            .join("4ndr0pac"),
        ctx.paths.bin_dir.join("4ndr0pac"),
        PathBuf::from("/usr/local/bin/4ndr0pac"),
        PathBuf::from("/opt/4ndr0pac/4ndr0pac"),
    ];
    for c in candidates {
        if c.is_file() {
            return Some(c);
        }
    }

    find_on_path("4ndr0pac", &ctx.extra_paths).or_else(|| resolve_pac_backend(ctx))
}

fn find_on_path(binary: &str, extra_paths: &[PathBuf]) -> Option<PathBuf> {
    if !command_exists(binary, extra_paths) {
        return None;
    }
    for dir in extra_paths {
        let cand = dir.join(binary);
        if cand.is_file() {
            return Some(cand);
        }
    }
    if let Ok(path_env) = env::var("PATH") {
        for dir in env::split_paths(&path_env) {
            let cand = dir.join(binary);
            if cand.is_file() {
                return Some(cand);
            }
        }
    }
    None
}

fn validate_operand(arg: &str, expected_name: &str) -> Result<String> {
    let trimmed = arg.trim();
    if trimmed.is_empty() {
        return Err(ServiceError::Validation(format!(
            "4ndr0pac directive requires a non-empty {expected_name} argument"
        )));
    }
    if trimmed
        .chars()
        .any(|c| c.is_control() || matches!(c, ';' | '|' | '&' | '`' | '$'))
    {
        return Err(ServiceError::Validation(format!(
            "Invalid characters in {expected_name}: '{trimmed}'"
        )));
    }
    Ok(trimmed.to_string())
}

/// Orchestrate a single `4ndr0pac.sh` directive via bounded streaming execution.
pub fn run_pac_directive(
    ctx: &SuiteContext,
    directive: PacDirective,
    arg: Option<&str>,
) -> Result<()> {
    let validated_arg = match directive.requires_arg() {
        Some(expected) => Some(validate_operand(arg.unwrap_or_default(), expected)?),
        None => None,
    };

    let backend = resolve_pac_backend(ctx);
    let flag = directive.cli_flag();

    if ctx.dry_run {
        let backend_display = backend
            .as_deref()
            .map(Path::display)
            .map(|d| d.to_string())
            .unwrap_or_else(|| "4ndr0pac.sh (not installed in sandbox)".to_string());
        match &validated_arg {
            Some(operand) => ctx.logger.info(format!(
                "[DRY-RUN] Would orchestrate: bash {backend_display} {flag} {operand}"
            )),
            None => ctx.logger.info(format!(
                "[DRY-RUN] Would orchestrate: bash {backend_display} {flag}"
            )),
        }
        return Ok(());
    }

    let backend_path = backend.ok_or_else(|| {
        ServiceError::MissingDependency(format!(
            "Modular 4ndr0pac backend not found (checked ANDR0PAC_BIN, {}/4ndr0tools/4ndr0pac/4ndr0pac.sh, PATH)",
            ctx.paths.scr_root.display()
        ))
    })?;

    ctx.logger.info(format!(
        "Orchestrating {} via {}...",
        directive.label(),
        backend_path.display()
    ));

    let backend_str = backend_path.to_string_lossy().into_owned();
    let spec = ctx.exec_spec();
    let mut cmd_args: Vec<&str> = vec![&backend_str, flag];
    if let Some(ref operand) = validated_arg {
        cmd_args.push(operand.as_str());
    }

    run_bounded(
        &ctx.logger,
        directive.timeout_secs(),
        directive.label(),
        "bash",
        &cmd_args,
        &spec,
    )?;

    ctx.logger.ok(format!("{} completed.", directive.label()));
    Ok(())
}

/// Launch the interactive `4ndr0pac` frontend (or backend menu) with inherited terminal I/O.
pub fn launch_pac_interactive(ctx: &SuiteContext) -> Result<()> {
    let frontend = resolve_pac_frontend(ctx);
    if ctx.dry_run {
        let display = frontend
            .as_deref()
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| "4ndr0pac (not installed in sandbox)".to_string());
        ctx.logger.info(format!(
            "[DRY-RUN] Would suspend TUI and launch interactive 4ndr0pac: {display}"
        ));
        return Ok(());
    }

    let bin = frontend.ok_or_else(|| {
        ServiceError::MissingDependency(format!(
            "Modular 4ndr0pac UI not found (checked {}/4ndr0tools/4ndr0pac/4ndr0pac and PATH)",
            ctx.paths.scr_root.display()
        ))
    })?;

    ctx.logger
        .info(format!("Handing off terminal to {}...", bin.display()));
    let status = Command::new(&bin)
        .status()
        .map_err(|e| ServiceError::io(format!("launching {}", bin.display()), e))?;

    if !status.success() {
        return Err(ServiceError::CommandFailed {
            label: "4ndr0pac interactive UI".into(),
            exit_code: status.code().unwrap_or(1),
            detail: "4ndr0pac exited non-zero".into(),
        });
    }
    ctx.logger.ok("Returned from 4ndr0pac interactive UI.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use tempfile::tempdir;

    #[test]
    fn resolve_pac_backend_finds_scr_root_script() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let pac_dir = paths.scr_root.join("4ndr0tools").join("4ndr0pac");
        fs::create_dir_all(&pac_dir).expect("mkdir 4ndr0pac");
        let script = pac_dir.join("4ndr0pac.sh");
        fs::write(&script, "#!/usr/bin/env bash\necho ok\n").expect("write script");

        let ctx = SuiteContext::init(paths, true, true).expect("init");
        let found = resolve_pac_backend(&ctx).expect("should resolve scr_root 4ndr0pac.sh");
        assert_eq!(found, script);
    }

    #[test]
    fn pac_directive_validates_operands_and_executes_modular_backend() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let pac_dir = paths.scr_root.join("4ndr0tools").join("4ndr0pac");
        fs::create_dir_all(&pac_dir).expect("mkdir 4ndr0pac");
        let script = pac_dir.join("4ndr0pac.sh");
        fs::write(
            &script,
            "#!/usr/bin/env bash\necho \"FAKE_PAC_CALLED:$*\"\n",
        )
        .expect("write fake backend");
        let mut perms = fs::metadata(&script).expect("meta").permissions();
        perms.set_mode(0o755);
        fs::set_permissions(&script, perms).expect("chmod");

        let ctx = SuiteContext::init(paths, true, false).expect("init");

        // Missing or shell-injection operand must fail closed
        assert!(run_pac_directive(&ctx, PacDirective::PackageInfo, Some("")).is_err());
        assert!(run_pac_directive(&ctx, PacDirective::PackageInfo, Some("bash;rm -rf /")).is_err());

        // Valid directive executes fake modular backend and streams output into SuiteLogger
        run_pac_directive(&ctx, PacDirective::PackageInfo, Some("neovim"))
            .expect("pac info should succeed");
        let logged = ctx.logger.recent_lines().join("\n");
        assert!(
            logged.contains("FAKE_PAC_CALLED:p neovim"),
            "expected streamed backend output, got:\n{logged}"
        );
    }
}
