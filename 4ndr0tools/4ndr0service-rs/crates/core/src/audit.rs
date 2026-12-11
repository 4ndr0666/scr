use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::exec::{command_exists, install_sys_pkg, run_bounded};
use crate::paths::{current_euid, ensure_dir};
use crate::plugin::{audit_scr_alias_manifest, generate_scr_aliases};

/// Structured outcome of a single audit check.
#[derive(Debug, Clone)]
pub struct AuditFinding {
    pub category: String,
    pub item: String,
    pub passed: bool,
    pub detail: String,
}

/// Aggregated report returned by `run_full_audit`.
#[derive(Debug, Clone)]
pub struct AuditReport {
    pub findings: Vec<AuditFinding>,
}

impl AuditReport {
    pub fn passed_count(&self) -> usize {
        self.findings.iter().filter(|f| f.passed).count()
    }

    pub fn failed_count(&self) -> usize {
        self.findings.iter().filter(|f| !f.passed).count()
    }

    pub fn is_clean(&self) -> bool {
        self.failed_count() == 0
    }
}

/// Canonical auditd watch keys managed by `4ndr0service-rs`.
pub const AUDITD_WATCH_KEYS: &[&str] = &["config_watch", "data_watch", "cache_watch"];

/// Return the canonical `(path, perms, key)` watch tuples matching `test/final_audit.sh`.
pub fn canonical_auditd_watches(ctx: &SuiteContext) -> Vec<(PathBuf, &'static str, &'static str)> {
    vec![
        (
            ctx.paths.xdg_config_home.join("4ndr0service"),
            "rwxa",
            "config_watch",
        ),
        (ctx.paths.xdg_data_home.clone(), "rwxa", "data_watch"),
        (ctx.paths.xdg_cache_home.clone(), "rwxa", "cache_watch"),
    ]
}

/// Generate the canonical auditd rules file content watching XDG config/data/cache directories.
/// Matches `test/final_audit.sh` (`rwxa` + `xdg_config_home/4ndr0service`) and intentionally
/// omits `-D` so loading never wipes unrelated rules in `/etc/audit/rules.d/`.
pub fn render_auditd_rules(ctx: &SuiteContext) -> String {
    let mut out = String::from(
        "# Managed by 4ndr0service-rs
",
    );
    for (path, perms, key) in canonical_auditd_watches(ctx) {
        out.push_str(&format!(
            "-w {} -p {} -k {}
",
            path.display(),
            perms,
            key
        ));
    }
    out
}

/// Return `true` if `augenrules`/`auditctl` error output indicates a benign idempotency state
/// (`Rule exists` or `No change`).
pub fn is_rule_exists_error(text: &str) -> bool {
    let lower = text.to_ascii_lowercase();
    lower.contains("rule exists") || lower.contains("no change")
}

/// Return `true` if a specific `(path, key)` watch is active in `auditctl -l` output
/// (supports both `-w <path> ... -k <key>` and `-F dir=<path> ... -F key=<key>` formats).
pub fn auditd_watch_present(auditctl_list: &str, path: &Path, key: &str) -> bool {
    let path_str = path.to_string_lossy();
    let eq_dir = format!("dir={path_str}");
    let eq_key = format!("key={key}");
    auditctl_list.lines().any(|line| {
        let tokens: Vec<&str> = line.split_whitespace().collect();
        let has_path = tokens
            .windows(2)
            .any(|w| w[0] == "-w" && w[1] == path_str.as_ref())
            || tokens.contains(&eq_dir.as_str());
        let has_key = tokens.windows(2).any(|w| w[0] == "-k" && w[1] == key)
            || tokens.contains(&eq_key.as_str());
        has_path && has_key
    })
}

/// Return `true` if every expected `(path, perms, key)` watch is active in `auditctl -l` output.
pub fn auditd_all_watches_present(auditctl_list: &str, watches: &[(PathBuf, &str, &str)]) -> bool {
    watches
        .iter()
        .all(|(path, _perms, key)| auditd_watch_present(auditctl_list, path, key))
}

/// Return `true` if every expected auditd watch key is present in `auditctl -l` output.
pub fn auditd_rules_already_loaded(auditctl_list: &str, expected_keys: &[&str]) -> bool {
    expected_keys.iter().all(|key| {
        let eq_key = format!("key={key}");
        auditctl_list.lines().any(|line| {
            let tokens: Vec<&str> = line.split_whitespace().collect();
            tokens.windows(2).any(|w| w[0] == "-k" && w[1] == *key)
                || tokens.contains(&eq_key.as_str())
        })
    })
}

fn run_privileged(
    ctx: &SuiteContext,
    timeout_secs: u64,
    label: &str,
    program: &str,
    args: &[&str],
) -> Result<crate::exec::CmdOutput> {
    let spec = ctx.exec_spec();
    if current_euid() == 0 {
        run_bounded(&ctx.logger, timeout_secs, label, program, args, &spec)
    } else if command_exists("sudo", &spec.prepend_paths) {
        let mut sudo_args = Vec::with_capacity(args.len() + 1);
        sudo_args.push(program);
        sudo_args.extend_from_slice(args);
        run_bounded(&ctx.logger, timeout_secs, label, "sudo", &sudo_args, &spec)
    } else {
        Err(ServiceError::MissingDependency(format!(
            "root privileges or sudo required for {label}"
        )))
    }
}

fn read_rules_file_content(ctx: &SuiteContext, rules_path: &Path) -> Option<String> {
    match fs::read_to_string(rules_path) {
        Ok(text) => Some(text),
        Err(err) if err.kind() == std::io::ErrorKind::PermissionDenied => {
            let path_str = rules_path.to_string_lossy().into_owned();
            run_privileged(ctx, 15, "read auditd rules", "cat", &[&path_str])
                .ok()
                .map(|o| o.stdout)
        }
        Err(_) => None,
    }
}

/// Provision `/etc/audit/rules.d/4ndr0service.rules` and reload idempotently:
/// - Skips rewriting when `/etc/audit/rules.d/4ndr0service.rules` is already byte-identical
///   (supporting `0750 root:root` `/etc/audit/rules.d/` via privileged read).
/// - Short-circuits cleanly when the file matches AND all 3 canonical `(path, key)` watches
///   are already active in `auditctl -l` (zero unnecessary `augenrules --load` churn).
/// - On `augenrules --load` `Rule exists` / `No change`, inserts ONLY missing watches via
///   valid `auditctl -w <path> -p <perms> -k <key>` commands and verifies via `auditctl -l`.
/// - Fails closed on any genuine reload error.
pub fn provision_auditd_rules(ctx: &SuiteContext) -> Result<()> {
    let rules_path = Path::new("/etc/audit/rules.d/4ndr0service.rules");
    let watches = canonical_auditd_watches(ctx);
    let content = render_auditd_rules(ctx);

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would write auditd rules to {} and reload auditd.",
            rules_path.display()
        ));
        return Ok(());
    }

    let spec = ctx.exec_spec();
    let has_auditctl = command_exists("auditctl", &spec.prepend_paths);
    let has_augenrules = command_exists("augenrules", &spec.prepend_paths);
    if !has_auditctl && !has_augenrules {
        ctx.logger
            .warn("auditd tools (auditctl/augenrules) not installed — skipping rule provisioning.");
        return Ok(());
    }

    let already_matches = read_rules_file_content(ctx, rules_path)
        .map(|existing| existing == content)
        .unwrap_or(false);

    if !already_matches {
        if current_euid() == 0 {
            if let Some(parent) = rules_path.parent() {
                ensure_dir(parent)?;
            }
            fs::write(rules_path, &content)
                .map_err(|e| ServiceError::io(rules_path.display().to_string(), e))?;
        } else if command_exists("sudo", &spec.prepend_paths) {
            let script = format!(
                "mkdir -p /etc/audit/rules.d && cat << 'EOF' > /etc/audit/rules.d/4ndr0service.rules
{content}EOF"
            );
            run_bounded(
                &ctx.logger,
                30,
                "provision auditd rules",
                "sudo",
                &["bash", "-c", &script],
                &spec,
            )?;
        } else {
            return Err(ServiceError::MissingDependency(
                "root privileges or sudo required to provision /etc/audit/rules.d/4ndr0service.rules"
                    .into(),
            ));
        }
    }

    let mut current_rules = if has_auditctl {
        run_privileged(ctx, 15, "auditctl -l", "auditctl", &["-l"])
            .ok()
            .map(|o| o.stdout)
            .unwrap_or_default()
    } else {
        String::new()
    };

    if has_auditctl && auditd_all_watches_present(&current_rules, &watches) {
        if !already_matches && has_augenrules {
            // Recompile /etc/audit/audit.rules for next boot without re-inserting already-active kernel watches.
            run_privileged(ctx, 30, "augenrules (compile)", "augenrules", &[])?;
        }
        ctx.logger
            .ok("Auditd rules already provisioned and active in kernel.");
        return Ok(());
    }

    if has_augenrules {
        match run_privileged(ctx, 30, "augenrules --load", "augenrules", &["--load"]) {
            Ok(_) => {}
            Err(err) if is_rule_exists_error(&err.to_string()) && has_auditctl => {
                // Insert only missing canonical watches via valid `auditctl -w` syntax
                // (never `-D`, never invalid `-c -R`), then verify via `auditctl -l`.
                for (path, perms, key) in &watches {
                    if !auditd_watch_present(&current_rules, path, key) {
                        let p_str = path.to_string_lossy().into_owned();
                        run_privileged(
                            ctx,
                            15,
                            &format!("auditctl -w {p_str}"),
                            "auditctl",
                            &["-w", &p_str, "-p", perms, "-k", key],
                        )?;
                    }
                }
                current_rules = run_privileged(ctx, 15, "auditctl -l", "auditctl", &["-l"])?.stdout;
                if auditd_all_watches_present(&current_rules, &watches) {
                    ctx.logger.ok(
                        "Auditd rules verified active in kernel (idempotent reload; pre-existing rules preserved).",
                    );
                    return Ok(());
                }
                return Err(err);
            }
            Err(err) => return Err(err),
        }
    } else if has_auditctl {
        for (path, perms, key) in &watches {
            if !auditd_watch_present(&current_rules, path, key) {
                let p_str = path.to_string_lossy().into_owned();
                run_privileged(
                    ctx,
                    15,
                    &format!("auditctl -w {p_str}"),
                    "auditctl",
                    &["-w", &p_str, "-p", perms, "-k", key],
                )?;
            }
        }
    }

    ctx.logger
        .ok("Provisioned /etc/audit/rules.d/4ndr0service.rules.");
    Ok(())
}

/// Remove `/etc/audit/rules.d/4ndr0service.rules` and unload only our managed watches
/// via `auditctl -W` (never wiping unrelated kernel rules via `-D`).
pub fn remove_auditd_rules(ctx: &SuiteContext) -> Result<()> {
    let rules_path = Path::new("/etc/audit/rules.d/4ndr0service.rules");
    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would remove {} and unload managed auditd watches.",
            rules_path.display()
        ));
        return Ok(());
    }

    let spec = ctx.exec_spec();
    let has_auditctl = command_exists("auditctl", &spec.prepend_paths);
    let has_augenrules = command_exists("augenrules", &spec.prepend_paths);

    if rules_path.exists() || read_rules_file_content(ctx, rules_path).is_some() {
        if current_euid() == 0 {
            let _ = fs::remove_file(rules_path);
        } else if command_exists("sudo", &spec.prepend_paths) {
            if let Err(err) = run_privileged(
                ctx,
                30,
                "remove auditd rules",
                "rm",
                &["-f", "/etc/audit/rules.d/4ndr0service.rules"],
            ) {
                ctx.logger
                    .warn(format!("Could not remove auditd rules file: {err}"));
            }
        }
    }

    if has_auditctl {
        for (path, perms, key) in canonical_auditd_watches(ctx) {
            let p_str = path.to_string_lossy().into_owned();
            let _ = run_privileged(
                ctx,
                15,
                &format!("auditctl -W {p_str}"),
                "auditctl",
                &["-W", &p_str, "-p", perms, "-k", key],
            );
        }
    }
    if has_augenrules {
        let _ = run_privileged(ctx, 30, "augenrules --load", "augenrules", &["--load"]);
    }
    Ok(())
}

/// Check `/var/log/pacman.log` for `"duplicated database entry"` warnings.
pub fn check_pacman_dupes(pacman_log: &Path) -> (bool, String) {
    let Ok(raw) = fs::read_to_string(pacman_log) else {
        return (true, "pacman.log not present (skipped)".into());
    };
    let dupes = raw
        .lines()
        .filter(|l| l.contains("duplicated database entry"))
        .count();
    if dupes > 0 {
        (
            false,
            format!("Found {dupes} 'duplicated database entry' line(s) in pacman.log"),
        )
    } else {
        (true, "No duplicated database entries in pacman.log".into())
    }
}

/// Run the full environment audit & verification suite:
/// 1. Offensive hives check (+ provisioning in `fix_mode`)
/// 2. `required_env` resolution check
/// 3. `directory_vars` existence & writability check (+ `ensure_dir` & `chmod u+w` in `fix_mode`)
/// 4. `tools` PATH availability (+ `install_sys_pkg` in `fix_mode`)
/// 5. Systemd user bus & `env_maintenance.timer` active check (+ enable/start in `fix_mode`)
/// 6. Auditd rules check (+ `provision_auditd_rules` in `fix_mode`)
/// 7. Pacman duplicated database entry scan
/// 8. SCR Zsh alias manifest integrity check (+ self-healing regeneration in `fix_mode`)
pub fn run_full_audit(ctx: &SuiteContext) -> Result<AuditReport> {
    ctx.logger.info(format!(
        "=== Starting Environment Audit (fix_mode={}, report_mode={}, dry_run={}) ===",
        ctx.fix_mode, ctx.report_mode, ctx.dry_run
    ));

    let mut findings = Vec::new();
    let spec = ctx.exec_spec();

    // 1. Offensive hives
    for hive in &ctx.config.offensive_hives {
        let dir = ctx.paths.venv_home.join(hive);
        if dir.is_dir() {
            findings.push(AuditFinding {
                category: "offensive_hives".into(),
                item: hive.clone(),
                passed: true,
                detail: format!("Present at {}", dir.display()),
            });
        } else if ctx.fix_mode && !ctx.dry_run {
            let created = ensure_dir(&dir).is_ok();
            findings.push(AuditFinding {
                category: "offensive_hives".into(),
                item: hive.clone(),
                passed: created,
                detail: if created {
                    format!("Provisioned at {}", dir.display())
                } else {
                    format!("Failed provisioning {}", dir.display())
                },
            });
        } else {
            findings.push(AuditFinding {
                category: "offensive_hives".into(),
                item: hive.clone(),
                passed: false,
                detail: format!("Missing hive at {}", dir.display()),
            });
        }
    }

    // 2. required_env
    for var in &ctx.config.required_env {
        let resolved = ctx.paths.resolve_var(var);
        let ok = resolved.is_some();
        findings.push(AuditFinding {
            category: "required_env".into(),
            item: var.clone(),
            passed: ok,
            detail: resolved
                .map(|p| p.display().to_string())
                .unwrap_or_else(|| "unset".into()),
        });
    }

    // 3. directory_vars
    for var in &ctx.config.directory_vars {
        let Some(dir) = ctx.paths.resolve_var(var) else {
            findings.push(AuditFinding {
                category: "directory_vars".into(),
                item: var.clone(),
                passed: false,
                detail: "variable unresolved".into(),
            });
            continue;
        };

        if !dir.is_dir() && ctx.fix_mode && !ctx.dry_run {
            let _ = ensure_dir(&dir);
        }

        let exists = dir.is_dir();
        let mut writable = fs::metadata(&dir)
            .map(|m| m.permissions().mode() & 0o200 != 0)
            .unwrap_or(false);

        if exists && !writable && ctx.fix_mode && !ctx.dry_run {
            if let Ok(meta) = fs::metadata(&dir) {
                let mode = meta.permissions().mode() | 0o200;
                if fs::set_permissions(&dir, fs::Permissions::from_mode(mode)).is_ok() {
                    writable = true;
                }
            }
        }

        let passed = exists && writable;
        findings.push(AuditFinding {
            category: "directory_vars".into(),
            item: var.clone(),
            passed,
            detail: format!("{} (exists={exists}, writable={writable})", dir.display()),
        });
    }

    // 4. tools
    for tool in &ctx.config.tools {
        let mut present = command_exists(tool, &ctx.extra_paths);
        if !present && ctx.fix_mode {
            let _ = install_sys_pkg(&ctx.logger, tool, ctx.dry_run);
            present = ctx.dry_run || command_exists(tool, &ctx.extra_paths);
        }
        findings.push(AuditFinding {
            category: "tools".into(),
            item: tool.clone(),
            passed: present,
            detail: if present {
                "reachable on PATH".into()
            } else {
                "not found on PATH".into()
            },
        });
    }

    // 5. Systemd user bus & env_maintenance.timer
    if command_exists("systemctl", &ctx.extra_paths) {
        let bus_ok = ctx.dry_run
            || run_bounded(
                &ctx.logger,
                15,
                "systemctl --user status",
                "systemctl",
                &["--user", "is-system-running"],
                &spec,
            )
            .is_ok();
        findings.push(AuditFinding {
            category: "systemd".into(),
            item: "user_bus".into(),
            passed: bus_ok,
            detail: if bus_ok {
                "user bus reachable".into()
            } else {
                "systemd --user bus inactive or unavailable".into()
            },
        });

        let mut timer_ok = ctx.dry_run
            || run_bounded(
                &ctx.logger,
                15,
                "env_maintenance.timer active",
                "systemctl",
                &["--user", "is-active", "env_maintenance.timer"],
                &spec,
            )
            .is_ok();

        if !timer_ok && ctx.fix_mode && !ctx.dry_run {
            let _ = run_bounded(
                &ctx.logger,
                30,
                "enable env_maintenance.timer",
                "systemctl",
                &["--user", "enable", "--now", "env_maintenance.timer"],
                &spec,
            );
            timer_ok = run_bounded(
                &ctx.logger,
                15,
                "env_maintenance.timer recheck",
                "systemctl",
                &["--user", "is-active", "env_maintenance.timer"],
                &spec,
            )
            .is_ok();
        }
        findings.push(AuditFinding {
            category: "systemd".into(),
            item: "env_maintenance.timer".into(),
            passed: timer_ok,
            detail: if timer_ok {
                "active".into()
            } else {
                "inactive or not installed".into()
            },
        });
    } else {
        findings.push(AuditFinding {
            category: "systemd".into(),
            item: "systemctl".into(),
            passed: true,
            detail: "systemctl not installed in this environment (skipped)".into(),
        });
    }

    // 6. Auditd rules
    let rules_file = Path::new("/etc/audit/rules.d/4ndr0service.rules");
    let mut rules_ok = rules_file.is_file();
    if !rules_ok && ctx.fix_mode && provision_auditd_rules(ctx).is_ok() {
        rules_ok = ctx.dry_run || rules_file.is_file();
    }
    findings.push(AuditFinding {
        category: "auditd".into(),
        item: "4ndr0service.rules".into(),
        passed: rules_ok,
        detail: if rules_ok {
            format!("Present at {}", rules_file.display())
        } else {
            format!("Not provisioned at {}", rules_file.display())
        },
    });

    // 7. Pacman dupes
    let (pacman_ok, pacman_detail) = check_pacman_dupes(Path::new("/var/log/pacman.log"));
    findings.push(AuditFinding {
        category: "pacman".into(),
        item: "duplicated_database_entry".into(),
        passed: pacman_ok,
        detail: pacman_detail,
    });

    // 8. SCR Zsh alias manifest integrity (detects target/ build-dir or PATH-shadowing aliases)
    let mut alias_issues = audit_scr_alias_manifest(ctx);
    if !alias_issues.is_empty() && ctx.fix_mode && !ctx.dry_run {
        let _ = generate_scr_aliases(ctx, true);
        alias_issues = audit_scr_alias_manifest(ctx);
    }
    findings.push(AuditFinding {
        category: "scr_aliases".into(),
        item: "tool_aliases.zsh".into(),
        passed: alias_issues.is_empty(),
        detail: if alias_issues.is_empty() {
            "No stale, build-dir, or PATH-shadowing aliases detected".into()
        } else {
            format!(
                "{} issue(s): {}",
                alias_issues.len(),
                alias_issues.join("; ")
            )
        },
    });

    for f in &findings {
        if f.passed {
            ctx.logger
                .ok(format!("[{}] {}: {}", f.category, f.item, f.detail));
        } else {
            ctx.logger
                .warn(format!("[{}] {}: {}", f.category, f.item, f.detail));
        }
    }

    let report = AuditReport { findings };
    ctx.logger.info(format!(
        "Audit complete: {} passed, {} attention required.",
        report.passed_count(),
        report.failed_count()
    ));
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn pacman_dupes_detector_and_auditd_renderer_work() {
        let td = tempdir().expect("tempdir");
        let log = td.path().join("pacman.log");
        fs::write(&log, "[2026-01-01] [ALPM] duplicated database entry foo\n").expect("write");
        let (ok, msg) = check_pacman_dupes(&log);
        assert!(!ok);
        assert!(msg.contains("Found 1"));

        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        let rules = render_auditd_rules(&ctx);
        assert!(rules.contains("config_watch"));
        assert!(rules.contains("data_watch"));
        assert!(rules.contains("cache_watch"));

        let report = run_full_audit(&ctx).expect("audit dry-run");
        assert!(!report.findings.is_empty());
    }

    #[test]
    fn audit_detects_and_fixes_poisoned_target_alias_manifest() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, false).expect("init");
        fs::create_dir_all(&ctx.paths.scr_root).expect("mkdir scr");

        let manifest = ctx.paths.alias_manifest();
        fs::create_dir_all(manifest.parent().expect("parent")).expect("mkdir cache");
        fs::write(
            &manifest,
            "alias 4ndr0service-rs='/tmp/scr/4ndr0tools/4ndr0service-rs/target/release/4ndr0service-rs'\n",
        )
        .expect("seed poisoned manifest");

        // Report mode detects the defect
        let report_before = run_full_audit(&ctx).expect("audit before");
        let alias_finding = report_before
            .findings
            .iter()
            .find(|f| f.category == "scr_aliases")
            .expect("scr_aliases finding");
        assert!(!alias_finding.passed);

        // Fix mode heals tool_aliases.zsh automatically
        ctx.fix_mode = true;
        let report_after = run_full_audit(&ctx).expect("audit after");
        let alias_finding_after = report_after
            .findings
            .iter()
            .find(|f| f.category == "scr_aliases")
            .expect("scr_aliases finding after");
        assert!(alias_finding_after.passed);

        let healed = fs::read_to_string(&manifest).expect("read healed manifest");
        assert!(healed.contains("unalias 4ndr0service-rs 2>/dev/null || true"));
        assert!(!healed.contains("alias 4ndr0service-rs="));
    }

    #[test]
    fn auditd_idempotent_detection_and_rule_exists_matching() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        let rules = render_auditd_rules(&ctx);
        assert!(
            !rules.lines().any(|l| l.trim() == "-D"),
            "4ndr0service.rules must never emit -D and clobber other rules.d files"
        );
        assert!(rules.contains("4ndr0service -p rwxa -k config_watch"));
        assert!(rules.contains("-p rwxa -k data_watch"));
        assert!(rules.contains("-p rwxa -k cache_watch"));

        assert!(is_rule_exists_error(
            "Error sending add rule data request (Rule exists)"
        ));
        assert!(is_rule_exists_error("/usr/bin/augenrules: No change"));
        assert!(!is_rule_exists_error(
            "Error sending add rule data request (Operation not permitted)"
        ));

        let watches = canonical_auditd_watches(&ctx);
        let exact_list = render_auditd_rules(&ctx);
        assert!(auditd_all_watches_present(&exact_list, &watches));
        assert!(auditd_rules_already_loaded(&exact_list, AUDITD_WATCH_KEYS));

        // Stale path with matching key must NOT satisfy exact watch presence
        let wrong_path_list = format!(
            "-w {} -p wa -k config_watch
-w {} -p rwxa -k data_watch
-w {} -p rwxa -k cache_watch
",
            ctx.paths.xdg_config_home.display(),
            ctx.paths.xdg_data_home.display(),
            ctx.paths.xdg_cache_home.display()
        );
        assert!(!auditd_all_watches_present(&wrong_path_list, &watches));

        let eq_key_list = format!(
            "-a always,exit -S all -F dir={} -F perm=rwxa -F key=config_watch
             -a always,exit -S all -F dir={} -F perm=rwxa -F key=data_watch
             -a always,exit -S all -F dir={} -F perm=rwxa -F key=cache_watch
",
            ctx.paths.xdg_config_home.join("4ndr0service").display(),
            ctx.paths.xdg_data_home.display(),
            ctx.paths.xdg_cache_home.display()
        );
        assert!(auditd_all_watches_present(&eq_key_list, &watches));

        let partial_list = format!(
            "-w {} -p rwxa -k config_watch
",
            ctx.paths.xdg_config_home.join("4ndr0service").display()
        );
        assert!(!auditd_all_watches_present(&partial_list, &watches));
    }
}
