use std::collections::{BTreeMap, HashSet};
use std::env;
use std::io::{BufRead, BufReader};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use crate::error::{Result, ServiceError};
use crate::logging::SuiteLogger;
use crate::paths::current_euid;

/// Result of a bounded command execution.
#[derive(Debug, Clone)]
pub struct CmdOutput {
    pub exit_code: i32,
    pub stdout: String,
    pub stderr: String,
    pub timed_out: bool,
    pub dry_run: bool,
}

/// Pipx package presence check result — mirrors `common.sh::pipx_package_is_installed`
/// where operational query failure (`InventoryUnavailable`) is never confused with `Missing`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PipxPresence {
    Installed,
    Missing,
    InventoryUnavailable,
}

/// Options for executing a bounded subprocess.
#[derive(Debug, Clone, Default)]
pub struct ExecSpec {
    pub env_overrides: BTreeMap<String, String>,
    pub env_remove: Vec<String>,
    pub prepend_paths: Vec<PathBuf>,
    pub cwd: Option<PathBuf>,
    pub dry_run: bool,
    pub cancel_flag: Option<Arc<AtomicBool>>,
    /// When true, stream child stdout/stderr lines live to `SuiteLogger` as they arrive.
    pub stream_output: bool,
}

/// Check if an executable is reachable via `PATH` (plus any prepended search dirs).
pub fn command_exists(program: &str, extra_dirs: &[PathBuf]) -> bool {
    if program.contains('/') {
        let p = Path::new(program);
        return is_executable_file(p);
    }

    for dir in extra_dirs {
        if is_executable_file(&dir.join(program)) {
            return true;
        }
    }

    if let Some(path_var) = env::var_os("PATH") {
        for dir in env::split_paths(&path_var) {
            if is_executable_file(&dir.join(program)) {
                return true;
            }
        }
    }
    false
}

fn is_executable_file(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    match std::fs::metadata(path) {
        Ok(meta) => meta.is_file() && (meta.permissions().mode() & 0o111 != 0),
        Err(_) => false,
    }
}

fn terminate_process_group(
    child_pid: libc::pid_t,
    child: &mut std::process::Child,
    grace_secs: u64,
) -> bool {
    // SAFETY: `child_pid` is a positive process-group leader PID created via `setpgid(0, 0)`.
    unsafe {
        libc::killpg(child_pid, libc::SIGTERM);
    }
    let kill_deadline = Instant::now() + Duration::from_secs(grace_secs);
    while Instant::now() < kill_deadline {
        if let Ok(Some(_)) = child.try_wait() {
            return false;
        }
        thread::sleep(Duration::from_millis(50));
    }
    if let Ok(None) = child.try_wait() {
        // SAFETY: Escalate to SIGKILL on the process group after grace window.
        unsafe {
            libc::killpg(child_pid, libc::SIGKILL);
        }
        return true;
    }
    false
}

/// Execute an external command with:
/// - Hard timeout & process-group isolation (`SIGTERM` -> 10s grace -> `SIGKILL`, exit `124`/`137`)
/// - Optional live cancellation via `spec.cancel_flag` (`SIGTERM` -> 3s grace -> `SIGKILL`, exit `130`)
/// - Live line-by-line stdout/stderr streaming to `SuiteLogger` so TUI/CLI users never see a silent hang
pub fn run_bounded(
    logger: &SuiteLogger,
    timeout_secs: u64,
    label: &str,
    program: &str,
    args: &[&str],
    spec: &ExecSpec,
) -> Result<CmdOutput> {
    if timeout_secs == 0 {
        return Err(ServiceError::Validation(format!(
            "run_bounded: invalid timeout 0 for {label}"
        )));
    }
    if program.trim().is_empty() {
        return Err(ServiceError::Validation(format!(
            "run_bounded: missing command for {label}"
        )));
    }
    if spec
        .cancel_flag
        .as_ref()
        .is_some_and(|f| f.load(Ordering::Relaxed))
    {
        return Err(ServiceError::Cancelled(label.to_string()));
    }

    if spec.dry_run {
        let rendered = if args.is_empty() {
            program.to_string()
        } else {
            format!("{program} {}", args.join(" "))
        };
        logger.info(format!(
            "[DRY-RUN] Would execute {label} (timeout: {timeout_secs}s): {rendered}"
        ));
        return Ok(CmdOutput {
            exit_code: 0,
            stdout: String::new(),
            stderr: String::new(),
            timed_out: false,
            dry_run: true,
        });
    }

    let started = Instant::now();
    logger.info(format!("Executing {label} (timeout: {timeout_secs}s)..."));

    let mut cmd = Command::new(program);
    cmd.args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    if let Some(cwd) = &spec.cwd {
        cmd.current_dir(cwd);
    }

    for removed in &spec.env_remove {
        cmd.env_remove(removed);
    }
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

    // Place the child in its own process group so timeout/cancel kills the entire subtree.
    // SAFETY: `setpgid(0, 0)` is async-signal-safe and takes no heap allocations.
    unsafe {
        cmd.pre_exec(|| {
            if libc::setpgid(0, 0) != 0 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }

    let mut child = cmd.spawn().map_err(|e| ServiceError::CommandFailed {
        label: label.to_string(),
        exit_code: 127,
        detail: format!("failed to spawn '{program}': {e}"),
    })?;

    let child_pid = child.id() as libc::pid_t;
    let stream_enabled = spec.stream_output;

    // Drain stdout and stderr concurrently on reader threads so pipes never block
    // and live lines stream immediately into the TUI viewport / log file.
    let stdout_handle = child.stdout.take().map(|out_pipe| {
        let log_clone = logger.clone();
        thread::spawn(move || {
            let mut buf = String::new();
            let reader = BufReader::new(out_pipe);
            for line in reader.lines().map_while(std::result::Result::ok) {
                if stream_enabled && !line.trim().is_empty() {
                    log_clone.stream_out(&line);
                }
                buf.push_str(&line);
                buf.push('\n');
            }
            buf
        })
    });

    let stderr_handle = child.stderr.take().map(|err_pipe| {
        let log_clone = logger.clone();
        thread::spawn(move || {
            let mut buf = String::new();
            let reader = BufReader::new(err_pipe);
            for line in reader.lines().map_while(std::result::Result::ok) {
                if stream_enabled && !line.trim().is_empty() {
                    log_clone.stream_err(&line);
                }
                buf.push_str(&line);
                buf.push('\n');
            }
            buf
        })
    });

    let deadline = Instant::now() + Duration::from_secs(timeout_secs);
    let mut timed_out = false;
    let mut cancelled = false;
    let mut killed = false;

    loop {
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) => {
                if spec
                    .cancel_flag
                    .as_ref()
                    .is_some_and(|f| f.load(Ordering::Relaxed))
                {
                    cancelled = true;
                    let _ = terminate_process_group(child_pid, &mut child, 3);
                    break;
                }
                if Instant::now() >= deadline {
                    timed_out = true;
                    killed = terminate_process_group(child_pid, &mut child, 10);
                    break;
                }
                thread::sleep(Duration::from_millis(25));
            }
            Err(e) => {
                return Err(ServiceError::io(format!("waiting for {label}"), e));
            }
        }
    }

    let status = child
        .wait()
        .map_err(|e| ServiceError::io(format!("reaping {label}"), e))?;
    let stdout = stdout_handle
        .and_then(|h| h.join().ok())
        .unwrap_or_default();
    let stderr = stderr_handle
        .and_then(|h| h.join().ok())
        .unwrap_or_default();

    if cancelled {
        logger.warn(format!("{label} cancelled by operator."));
        return Err(ServiceError::Cancelled(label.to_string()));
    }

    if timed_out {
        let code = if killed { 137 } else { 124 };
        logger.fail(format!("{label} timed out after {timeout_secs}s."));
        return Err(ServiceError::Timeout {
            label: label.to_string(),
            timeout_secs,
            exit_code: code,
        });
    }

    let exit_code = status.code().unwrap_or(1);
    let elapsed = started.elapsed().as_secs_f64();
    if exit_code != 0 {
        logger.fail(format!(
            "{label} failed with exit code {exit_code} after {elapsed:.1}s."
        ));
        return Err(ServiceError::CommandFailed {
            label: label.to_string(),
            exit_code,
            detail: stderr.lines().next().unwrap_or("").trim().to_string(),
        });
    }

    logger.info(format!("Completed {label} in {elapsed:.1}s."));

    Ok(CmdOutput {
        exit_code,
        stdout,
        stderr,
        timed_out: false,
        dry_run: false,
    })
}

/// Check if an Arch package is installed via `pacman -Qi <pkg>`.
pub fn pkg_is_installed(pkg: &str) -> bool {
    if pkg.trim().is_empty() {
        return false;
    }
    Command::new("pacman")
        .args(["-Qi", pkg])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

/// Install a system package via `pacman -S --noconfirm --needed`, serializing on
/// `/var/lib/pacman/db.lck` up to 60s and avoiding `sudo` when already root.
pub fn install_sys_pkg(logger: &SuiteLogger, pkg: &str, dry_run: bool) -> Result<()> {
    if pkg.trim().is_empty() {
        return Err(ServiceError::Validation(
            "package name cannot be empty".into(),
        ));
    }
    if pkg_is_installed(pkg) {
        logger.info(format!("{pkg} is already installed."));
        return Ok(());
    }
    if dry_run {
        logger.info(format!("[DRY-RUN] Would deploy {pkg} via Pacman"));
        return Ok(());
    }
    if !command_exists("pacman", &[]) {
        return Err(ServiceError::MissingDependency(format!(
            "pacman is unavailable; cannot install {pkg}"
        )));
    }

    let lock_path = Path::new("/var/lib/pacman/db.lck");
    let mut waited = 0u64;
    while lock_path.exists() && waited < 60 {
        logger.info(format!("Waiting for pacman lock... ({waited}s elapsed)"));
        thread::sleep(Duration::from_secs(5));
        waited += 5;
    }
    if lock_path.exists() {
        let msg = format!(
            "pacman lock persists after 60s. Cannot install {pkg}. Remove /var/lib/pacman/db.lck if stale."
        );
        logger.fail(&msg);
        return Err(ServiceError::Lock(msg));
    }

    logger.info(format!("Deploying {pkg} via Pacman..."));
    let label = format!("pacman deploy {pkg}");
    let spec = ExecSpec {
        stream_output: true,
        ..ExecSpec::default()
    };
    if current_euid() == 0 {
        run_bounded(
            logger,
            600,
            &label,
            "pacman",
            &["-S", "--noconfirm", "--needed", pkg],
            &spec,
        )?;
    } else {
        run_bounded(
            logger,
            600,
            &label,
            "sudo",
            &["pacman", "-S", "--noconfirm", "--needed", pkg],
            &spec,
        )?;
    }
    Ok(())
}

/// Parse exact package names from `pipx list --short` stdout (first whitespace-delimited token per line).
pub fn parse_pipx_short_inventory(stdout: &str) -> HashSet<String> {
    stdout
        .lines()
        .filter_map(|line| line.split_whitespace().next())
        .map(str::to_string)
        .collect()
}

/// Fetch the full installed pipx package set once via `pipx list --short` (D-23 fix).
/// Returns `None` when the inventory query fails so callers fail closed instead of assuming absence.
pub fn fetch_pipx_inventory(logger: &SuiteLogger, spec: &ExecSpec) -> Option<HashSet<String>> {
    match run_bounded(
        logger,
        30,
        "pipx list --short",
        "pipx",
        &["list", "--short"],
        spec,
    ) {
        Ok(out) => Some(parse_pipx_short_inventory(&out.stdout)),
        Err(_) => {
            logger.fail("pipx inventory query failed; refusing to assume packages are absent.");
            None
        }
    }
}

/// Exact package-name lookup against `pipx list --short` (D-23 fix).
pub fn pipx_package_is_installed(
    logger: &SuiteLogger,
    package: &str,
    extra_dirs: &[PathBuf],
) -> PipxPresence {
    let trimmed = package.trim();
    if trimmed.is_empty() {
        logger.fail("pipx_package_is_installed requires a package name.");
        return PipxPresence::InventoryUnavailable;
    }
    let spec = ExecSpec {
        prepend_paths: extra_dirs.to_vec(),
        ..ExecSpec::default()
    };
    match fetch_pipx_inventory(logger, &spec) {
        Some(inv) if inv.contains(trimmed) => PipxPresence::Installed,
        Some(_) => PipxPresence::Missing,
        None => PipxPresence::InventoryUnavailable,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn run_bounded_streams_output_enforces_timeout_and_supports_cancellation() {
        let td = tempdir().expect("tempdir");
        let logger = SuiteLogger::new(td.path().join("service.log"), true);

        let stream_spec = ExecSpec {
            stream_output: true,
            ..ExecSpec::default()
        };
        let ok = run_bounded(
            &logger,
            5,
            "echo test",
            "echo",
            &["hello-stream"],
            &stream_spec,
        )
        .expect("echo should succeed");
        assert_eq!(ok.stdout.trim(), "hello-stream");
        assert_eq!(ok.exit_code, 0);
        assert!(logger
            .recent_lines()
            .iter()
            .any(|l| l.contains("[OUT] hello-stream")));

        let err = run_bounded(
            &logger,
            1,
            "sleep timeout",
            "sleep",
            &["10"],
            &ExecSpec::default(),
        );
        assert!(matches!(err, Err(ServiceError::Timeout { .. })));

        // Cancellation test
        let cancel = Arc::new(AtomicBool::new(false));
        let cancel_trigger = Arc::clone(&cancel);
        let killer = thread::spawn(move || {
            thread::sleep(Duration::from_millis(120));
            cancel_trigger.store(true, Ordering::Relaxed);
        });
        let cancel_spec = ExecSpec {
            cancel_flag: Some(cancel),
            ..ExecSpec::default()
        };
        let cancelled = run_bounded(&logger, 10, "sleep cancel", "sleep", &["10"], &cancel_spec);
        let _ = killer.join();
        assert!(matches!(cancelled, Err(ServiceError::Cancelled(_))));
    }

    #[test]
    fn run_bounded_dry_run_skips_execution() {
        let td = tempdir().expect("tempdir");
        let logger = SuiteLogger::new(td.path().join("service.log"), true);
        let spec = ExecSpec {
            dry_run: true,
            ..ExecSpec::default()
        };
        let out = run_bounded(
            &logger,
            5,
            "nonexistent dry",
            "__definitely_not_a_binary__",
            &[],
            &spec,
        )
        .expect("dry-run must succeed without spawning");
        assert!(out.dry_run);
    }

    #[test]
    fn parse_pipx_short_inventory_extracts_exact_names() {
        let sample = "black 25.1.0\nruff 0.9.6\npoetry 2.1.1\n";
        let inv = parse_pipx_short_inventory(sample);
        assert!(inv.contains("black"));
        assert!(inv.contains("ruff"));
        assert!(inv.contains("poetry"));
        assert!(!inv.contains("poet"));
    }
}
