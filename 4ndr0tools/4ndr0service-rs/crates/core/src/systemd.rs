use std::env;
use std::fs;
use std::path::{Path, PathBuf};

use crate::audit::{provision_auditd_rules, remove_auditd_rules};
use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, run_bounded};
use crate::paths::ensure_dir;
use crate::plugin::is_in_excluded_dir;

/// Resolve the canonical installed `4ndr0service-rs` binary path for systemd `ExecStart`.
/// Avoids baking volatile `target/debug/` or `target/release/` build paths into user units
/// whenever an installed binary exists in `$CARGO_HOME/bin`, `$XDG_BIN_HOME`, or `/usr/local/bin`.
pub fn resolve_installed_binary(ctx: &SuiteContext) -> PathBuf {
    let candidates = [
        ctx.paths.cargo_home.join("bin").join("4ndr0service-rs"),
        ctx.paths.xdg_bin_home.join("4ndr0service-rs"),
        ctx.paths.bin_dir.join("4ndr0service-rs"),
        PathBuf::from("/usr/local/bin/4ndr0service-rs"),
    ];

    if let Ok(exe) = env::current_exe() {
        if !is_in_excluded_dir(&exe) {
            return exe;
        }
        for cand in &candidates {
            if cand.is_file() {
                return cand.clone();
            }
        }
        return exe;
    }

    for cand in &candidates {
        if cand.is_file() {
            return cand.clone();
        }
    }
    ctx.paths.cargo_home.join("bin").join("4ndr0service-rs")
}

/// Render `env_maintenance.service` targeting the active `4ndr0service-rs` binary.
pub fn render_systemd_service(binary_path: &Path) -> String {
    format!(
        "[Unit]\n\
         Description=4ndr0service-rs Automated Environment Maintenance\n\
         After=network-online.target\n\n\
         [Service]\n\
         Type=oneshot\n\
         ExecStart={} --fix --report\n\
         StandardOutput=journal\n\
         StandardError=journal\n\
         Nice=10\n\
         IOSchedulingClass=idle\n\n\
         [Install]\n\
         WantedBy=default.target\n",
        binary_path.display()
    )
}

/// Render `env_maintenance.timer` (weekly randomized persistent schedule).
pub fn render_systemd_timer() -> &'static str {
    "[Unit]\n\
     Description=Weekly 4ndr0service-rs Environment Maintenance Timer\n\n\
     [Timer]\n\
     OnCalendar=weekly\n\
     RandomizedDelaySec=1h\n\
     Persistent=true\n\n\
     [Install]\n\
     WantedBy=timers.target\n"
}

/// Deploy patched `env_maintenance.service` and `env_maintenance.timer` to `~/.config/systemd/user/`,
/// reload systemd user daemon, enable `--now env_maintenance.timer`, and provision auditd rules.
/// Mirrors `systemd/install_env_maintenance.sh` + `install.sh`.
pub fn install_systemd_timer(ctx: &SuiteContext) -> Result<()> {
    ctx.logger
        .info("=== Installing Systemd Maintenance Timer ===");

    let unit_dir = ctx.paths.systemd_user_dir();
    let service_path = unit_dir.join("env_maintenance.service");
    let timer_path = unit_dir.join("env_maintenance.timer");
    let binary_path = resolve_installed_binary(ctx);

    let service_body = render_systemd_service(&binary_path);
    let timer_body = render_systemd_timer();

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would deploy {} (ExecStart={}) and {}, run systemctl --user daemon-reload & enable --now env_maintenance.timer.",
            service_path.display(),
            binary_path.display(),
            timer_path.display()
        ));
        return Ok(());
    }

    ensure_dir(&unit_dir)?;
    fs::write(&service_path, service_body)
        .map_err(|e| ServiceError::io(service_path.display().to_string(), e))?;
    fs::write(&timer_path, timer_body)
        .map_err(|e| ServiceError::io(timer_path.display().to_string(), e))?;

    let spec = ctx.exec_spec();
    if command_exists("systemctl", &ctx.extra_paths) {
        if let Err(err) = run_bounded(
            &ctx.logger,
            30,
            "systemctl --user daemon-reload",
            "systemctl",
            &["--user", "daemon-reload"],
            &spec,
        ) {
            ctx.logger
                .warn(format!("systemctl --user daemon-reload warning: {err}"));
        }
        if let Err(err) = run_bounded(
            &ctx.logger,
            30,
            "systemctl --user enable --now env_maintenance.timer",
            "systemctl",
            &["--user", "enable", "--now", "env_maintenance.timer"],
            &spec,
        ) {
            ctx.logger
                .warn(format!("Could not activate user timer immediately: {err}"));
        }
    }

    if let Err(err) = provision_auditd_rules(ctx) {
        ctx.logger
            .warn(format!("Auditd rule provisioning skipped/warn: {err}"));
    }

    ctx.logger
        .ok(format!("Systemd units deployed to {}.", unit_dir.display()));
    Ok(())
}

/// Disable and remove user systemd units, lock file, and `/etc/audit/rules.d/4ndr0service.rules`.
/// Mirrors `install.sh --uninstall`.
pub fn uninstall_systemd_timer(ctx: &SuiteContext) -> Result<()> {
    ctx.logger
        .info("=== Uninstalling Systemd Maintenance Timer & Auditd Rules ===");

    let unit_dir = ctx.paths.systemd_user_dir();
    let service_path = unit_dir.join("env_maintenance.service");
    let timer_path = unit_dir.join("env_maintenance.timer");
    let lock_path = ctx.paths.lock_file_path();

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would disable env_maintenance.timer and remove {}, {}, {}, and /etc/audit/rules.d/4ndr0service.rules.",
            service_path.display(),
            timer_path.display(),
            lock_path.display()
        ));
        return Ok(());
    }

    let spec = ctx.exec_spec();
    if command_exists("systemctl", &ctx.extra_paths) {
        let _ = run_bounded(
            &ctx.logger,
            30,
            "systemctl --user disable --now env_maintenance.timer",
            "systemctl",
            &["--user", "disable", "--now", "env_maintenance.timer"],
            &spec,
        );
    }

    for p in [&service_path, &timer_path] {
        if p.exists() {
            let _ = fs::remove_file(p);
        }
    }

    if command_exists("systemctl", &ctx.extra_paths) {
        if let Err(err) = run_bounded(
            &ctx.logger,
            30,
            "systemctl --user daemon-reload",
            "systemctl",
            &["--user", "daemon-reload"],
            &spec,
        ) {
            ctx.logger
                .warn(format!("systemctl --user daemon-reload warning: {err}"));
        }
    }

    if lock_path.exists() {
        if let Err(err) = fs::remove_file(&lock_path) {
            ctx.logger.warn(format!(
                "Could not remove lock {}: {err}",
                lock_path.display()
            ));
        }
    }
    if let Err(err) = remove_auditd_rules(ctx) {
        ctx.logger
            .warn(format!("Auditd rule teardown warning: {err}"));
    }

    ctx.logger.ok("Systemd maintenance teardown complete.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn render_and_sandbox_install_uninstall_roundtrip() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, false).expect("init");

        // Seed an installed cargo bin binary so resolve_installed_binary prefers it over target/debug/deps test exe
        let installed = ctx.paths.cargo_home.join("bin").join("4ndr0service-rs");
        fs::create_dir_all(installed.parent().expect("parent")).expect("mkdir cargo bin");
        fs::write(&installed, "#!/bin/sh\necho installed\n").expect("write bin");
        assert_eq!(resolve_installed_binary(&ctx), installed);

        let svc = render_systemd_service(Path::new("/usr/local/bin/4ndr0service-rs"));
        assert!(svc.contains("ExecStart=/usr/local/bin/4ndr0service-rs --fix --report"));
        assert!(render_systemd_timer().contains("OnCalendar=weekly"));

        install_systemd_timer(&ctx).expect("install");
        let unit_body =
            fs::read_to_string(ctx.paths.systemd_user_dir().join("env_maintenance.service"))
                .expect("read service");
        assert!(unit_body.contains(&installed.display().to_string()));
        assert!(ctx
            .paths
            .systemd_user_dir()
            .join("env_maintenance.timer")
            .is_file());

        uninstall_systemd_timer(&ctx).expect("uninstall");
        assert!(!ctx
            .paths
            .systemd_user_dir()
            .join("env_maintenance.service")
            .exists());
        assert!(!ctx
            .paths
            .systemd_user_dir()
            .join("env_maintenance.timer")
            .exists());
    }
}
