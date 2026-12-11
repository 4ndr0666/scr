use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;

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

/// Generate the canonical auditd rules file content watching XDG config/data/cache directories.
/// Intentionally omits `-D` so loading never wipes unrelated rules in `/etc/audit/rules.d/`.
pub fn render_auditd_rules(ctx: &SuiteContext) -> String {
    format!(
        "# Managed by 4ndr0service-rs\n\
         -w {} -p wa -k config_watch\n\
         -w {} -p wa -k data_watch\n\
         -w {} -p wa -k cache_watch\n",
        ctx.paths.xdg_config_home.display(),
        ctx.paths.xdg_data_home.display(),
        ctx.paths.xdg_cache_home.display(),
    )
}

/// Return `true` if `augenrules`/`auditctl` error output indicates a benign duplicate-rule error
/// (`Error sending add rule data request (Rule exists)`).
pub fn is_rule_exists_error(text: &str) -> bool {
    text.to_ascii_lowercase().contains("rule exists")
}

/// Return `true` if every expected auditd watch key is present in `auditctl -l` output
/// (supports both `-k <key>` and `key=<key>` kernel rule renderings).
pub fn auditd_rules_already_loaded(auditctl_list: &str, expected_keys: &[&str]) -> bool {
    expected_keys.iter().all(|key| {
        let dash_k = format!("-k {key}");
        let eq_key = format!("key={key}");
        auditctl_list.lines().any(|line| {
            line.split_whitespace()
                .collect::<Vec<_>>()
                .windows(2)
                .any(|w| w[0] == "-k" && w[1] == *key)
                || line.split_whitespace().any(|tok| tok == eq_key)
                || line.trim_end().ends_with(&dash_k)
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
    } else {
        let mut sudo_args = Vec::with_capacity(args.len() + 1);
        sudo_args.push(program);
        sudo_args.extend_from_slice(args);
        run_bounded(&ctx.logger, timeout_secs, label, "sudo", &sudo_args, &spec)
    }
}

/// Provision `/etc/audit/rules.d/4ndr0service.rules` and reload idempotently via
/// `augenrules --load` (with `auditctl -c -R` + `auditctl -l` verification on `Rule exists`),
/// failing closed on genuine reload errors instead of swallowing them.
pub fn provision_auditd_rules(ctx: &SuiteContext) -> Result<()> {
    let rules_path = Path::new("/etc/audit/rules.d/4ndr0service.rules");
    let content = render_auditd_rules(ctx);

    if ctx.dry_run {
        ctx.logger.info(format!(
            "[DRY-RUN] Would write auditd rules to {} and reload auditd.",
            rules_path.display()
        ));
        return Ok(());
    }

    let spec = ctx.exec_spec();
    let already_matches = fs::read_to_string(rules_path)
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
                "mkdir -p /etc/audit/rules.d && cat << 'EOF' > /etc/audit/rules.d/4ndr0service.rules\n{content}EOF"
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

    let has_auditctl = command_exists("auditctl", &spec.prepend_paths);
    if has_auditctl {
        if let Ok(list_out) = run_privileged(ctx, 15, "auditctl -l", "auditctl", &["-l"]) {
            if auditd_rules_already_loaded(&list_out.stdout, AUDITD_WATCH_KEYS) && already_matches {
                ctx.logger
                    .ok("Auditd rules already provisioned and active in kernel.");
                return Ok(());
            }
        }
    }

    if command_exists("augenrules", &spec.prepend_paths) {
        match run_privileged(ctx, 30, "augenrules --load", "augenrules", &["--load"]) {
            Ok(_) => {}
            Err(err) if is_rule_exists_error(&err.to_string()) && has_auditctl => {
                // `/etc/audit/rules.d/` may omit a `-D` flush rule; continue-load remaining rules
                // without wiping unrelated watches, then verify our 3 keys are active in kernel.
                let _ = run_privileged(
                    ctx,
                    30,
                    "auditctl -c -R /etc/audit/audit.rules",
                    "auditctl",
                    &["-c", "-R", "/etc/audit/audit.rules"],
                );
                let list_out = run_privileged(ctx, 15, "auditctl -l", "auditctl", &["-l"])?;
                if auditd_rules_already_loaded(&list_out.stdout, AUDITD_WATCH_KEYS) {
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
        match run_privileged(
            ctx,
            30,
            "auditctl -c -R",
            "auditctl",
            &["-c", "-R", "/etc/audit/rules.d/4ndr0service.rules"],
        ) {
            Ok(_) => {}
            Err(err) if is_rule_exists_error(&err.to_string()) => {
                let list_out = run_privileged(ctx, 15, "auditctl -l", "auditctl", &["-l"])?;
                if !auditd_rules_already_loaded(&list_out.stdout, AUDITD_WATCH_KEYS) {
                    return Err(err);
                }
            }
            Err(err) => return Err(err),
        }
    }

    ctx.logger
        .ok("Provisioned /etc/audit/rules.d/4ndr0service.rules.");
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

        assert!(is_rule_exists_error(
            "Error sending add rule data request (Rule exists)"
        ));
        assert!(!is_rule_exists_error(
            "Error sending add rule data request (Operation not permitted)"
        ));

        let dash_k_list = "-w /home/andro/.config -p wa -k config_watch
-w /home/andro/.local/share -p wa -k data_watch
-w /home/andro/.cache -p wa -k cache_watch
";
        assert!(auditd_rules_already_loaded(dash_k_list, AUDITD_WATCH_KEYS));

        let eq_key_list =
            "-a always,exit -S all -F dir=/home/andro/.config -F perm=wa -F key=config_watch
-a always,exit -S all -F dir=/home/andro/.local/share -F perm=wa -F key=data_watch
-a always,exit -S all -F dir=/home/andro/.cache -F perm=wa -F key=cache_watch
";
        assert!(auditd_rules_already_loaded(eq_key_list, AUDITD_WATCH_KEYS));

        let partial_list = "-w /home/andro/.config -p wa -k config_watch
";
        assert!(!auditd_rules_already_loaded(
            partial_list,
            AUDITD_WATCH_KEYS
        ));
    }
}
