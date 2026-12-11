mod cli_menu;
mod tui;

use std::io::Write;
use std::process::ExitCode;
use std::time::Duration;

use clap::{Parser, Subcommand};
use ndr0service_core::audit::run_full_audit;
use ndr0service_core::context::SuiteContext;
use ndr0service_core::hive::{adopt_hive_tool, prune_orphaned_hive_tool};
use ndr0service_core::pac::{
    launch_pac_interactive, resolve_pac_backend, resolve_pac_frontend, run_pac_directive,
    PacDirective,
};

use ndr0service_core::error::{Result, ServiceError};
use ndr0service_core::execute_task_by_id;
use ndr0service_core::hive::{
    clean_pip_ghosts, install_resilient_tool, list_hive_tools, remove_hive_tool, run_sync,
};
use ndr0service_core::lock::SuiteLock;
use ndr0service_core::paths::SuitePaths;
use ndr0service_core::plugin::generate_scr_aliases;
use ndr0service_core::purge::{run_prunesys, run_purge_matrix};
use ndr0service_core::registry::canonical_tasks;
use ndr0service_core::services::{
    run_all_services, run_parallel_services, run_service, ServiceKind,
};
use ndr0service_core::settings::{
    init_config, open_config_in_editor, reset_config, set_config_value,
};
use ndr0service_core::systemd::{install_systemd_timer, uninstall_systemd_timer};

/// 4ndr0service-rs — Self-contained Rust environment optimizer, Python Hive manager, cleanup matrix, and audit suite (v1.6.5).
#[derive(Debug, Parser)]
#[command(
    name = "4ndr0service-rs",
    version,
    about = "4ndr0service-rs: XDG environment optimizer, Python Hive manager, cleanup matrix, and audit suite"
)]
struct Cli {
    /// Run read-only environment verification & audit report (mirrors main.sh --report)
    #[arg(long)]
    report: bool,

    /// Automatically remediate detected environment/audit issues
    #[arg(long)]
    fix: bool,

    /// Execute independent optimization services (go, ruby, cargo) in parallel
    #[arg(long)]
    parallel: bool,

    /// Run environment verification & final audit
    #[arg(long)]
    test: bool,

    /// Launch the interactive CLI menu
    #[arg(long)]
    cli: bool,

    /// Launch the linutil-style Ratatui TUI
    #[arg(long)]
    tui: bool,

    /// Simulate mutating commands without modifying system state
    #[arg(long)]
    dry_run: bool,

    #[command(subcommand)]
    command: Option<Commands>,
}

#[derive(Debug, Subcommand)]
enum Commands {
    /// Run one optimization service, `all`, or `parallel`
    Service {
        /// Target service: go, ruby, cargo, node, nvm, meson, python, electron, venv, all, parallel
        target: String,
    },
    /// Python Hive (Ascension) management
    Hive {
        #[command(subcommand)]
        action: HiveAction,
    },
    /// Modular 4ndr0pac (Pacman & AUR) orchestration
    Pac {
        #[command(subcommand)]
        action: PacAction,
    },
    /// Destructive Deep Clean (Purge Matrix)
    Purge {
        /// Required confirmation flag for live execution
        #[arg(long)]
        force: bool,
    },
    /// Non-destructive 6-ecosystem cache prune (prunesys)
    Prune,
    /// Full environment verification & audit
    Audit {
        /// Attempt automatic remediation
        #[arg(long)]
        fix: bool,
    },
    /// Plugin utilities (SCR Zsh alias indexer)
    Plugin {
        #[command(subcommand)]
        action: PluginAction,
    },
    /// Systemd user maintenance timer lifecycle
    Systemd {
        #[command(subcommand)]
        action: SystemdAction,
    },
    /// Inspect, initialize, edit, update, or reset config.json
    Settings {
        #[command(subcommand)]
        action: SettingsAction,
    },
    /// List all canonical tasks in the Phase 1 registry
    Tasks {
        /// Output machine-readable JSON
        #[arg(long)]
        json: bool,
    },
    /// Execute any registered task by its canonical ID (e.g. svc.go, audit.full, config.show)
    Run {
        task_id: String,
        #[arg(long)]
        arg: Option<String>,
        #[arg(long)]
        force: bool,
    },
}

#[derive(Debug, Subcommand)]
enum HiveAction {
    Sync,
    Inject { package: String },
    Eject { package: String },
    Adopt { package: String },
    PruneOrphan { package: String },
    List,
    CleanGhosts,
}

#[derive(Debug, Subcommand)]
enum PacAction {
    /// Print resolved modular 4ndr0pac backend/frontend paths
    Status,
    /// Read-only system health analyze (4ndr0pac.sh s)
    Analyze,
    /// Latest Arch Linux news (4ndr0pac.sh news)
    News,
    /// List manually installed & AUR packages (4ndr0pac.sh n)
    ListAur,
    /// List installed packages sorted by size (4ndr0pac.sh x)
    BySize,
    /// Detailed info for a package (4ndr0pac.sh p <pkg>)
    Info { package: String },
    /// Find which package owns a file (4ndr0pac.sh f <path>)
    FindFile { path: String },
    /// Update system & AUR packages (4ndr0pac.sh u)
    Update,
    /// Maintain system, mirrors, stale locks (4ndr0pac.sh m)
    Maintain,
    /// Fix pacman/mirror/keyring errors (4ndr0pac.sh z)
    Fix,
    /// Deep cleanup of cache, orphans, logs (4ndr0pac.sh k)
    Cleanup,
    /// Launch interactive 4ndr0pac frontend/menu
    Ui,
}

#[derive(Debug, Subcommand)]
enum PluginAction {
    ScrAliases {
        #[arg(long)]
        force: bool,
    },
}

#[derive(Debug, Subcommand)]
enum SystemdAction {
    Install,
    Uninstall,
}

#[derive(Debug, Subcommand)]
enum SettingsAction {
    /// Print the resolved config.json path
    Path,
    /// Ensure XDG directories and config.json exist
    Init,
    /// Print the active config.json as pretty JSON
    Show,
    /// Open config.json in the configured editor
    Edit,
    /// Atomically set a scalar config key
    Set { key: String, value: String },
    /// Reset config.json to freshly detected defaults
    Reset,
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    match run_app(cli) {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("[FAIL] {err}");
            let code = err.exit_code().clamp(1, 255) as u8;
            ExitCode::from(code)
        }
    }
}

fn run_app(cli: Cli) -> Result<()> {
    // Pure read-only registry listing does not require lock or XDG initialization
    if let Some(Commands::Tasks { json }) = &cli.command {
        let tasks = canonical_tasks();
        if *json {
            let encoded = serde_json::to_string_pretty(&tasks)
                .map_err(|e| ServiceError::Operation(format!("JSON serialization failed: {e}")))?;
            let _ = writeln!(std::io::stdout(), "{encoded}");
        } else {
            for t in &tasks {
                println!(
                    "{:<20} [{:<11}] {:<24} {}",
                    t.id,
                    t.safety.badge(),
                    t.category.label(),
                    t.name
                );
            }
        }
        return Ok(());
    }

    let paths = SuitePaths::from_env()?;

    // Read-only config path lookup requires no lock
    if let Some(Commands::Settings {
        action: SettingsAction::Path,
    }) = &cli.command
    {
        let _ = writeln!(std::io::stdout(), "{}", paths.config_file.display());
        return Ok(());
    }

    let launch_tui = cli.tui
        || (cli.command.is_none()
            && !cli.report
            && !cli.fix
            && !cli.parallel
            && !cli.test
            && !cli.cli);
    let quiet_stdout = launch_tui
        || matches!(
            &cli.command,
            Some(Commands::Settings {
                action: SettingsAction::Show | SettingsAction::Path
            })
        );

    let mut ctx = SuiteContext::init(paths, quiet_stdout, cli.dry_run)?;
    ctx.fix_mode = cli.fix;
    ctx.report_mode = cli.report;

    // Acquire per-EUID flock mutex for operational runs (10s wait)
    let _lock = SuiteLock::acquire(&ctx.paths.lock_file_path(), Duration::from_secs(10))?;

    if let Some(cmd) = cli.command {
        return dispatch_subcommand(&mut ctx, cmd);
    }

    // Legacy `main.sh` flag workflows
    if cli.test {
        let report = run_full_audit(&ctx)?;
        if !report.is_clean() && !ctx.dry_run {
            return Err(ServiceError::Operation(format!(
                "Audit found {} issue(s).",
                report.failed_count()
            )));
        }
        return Ok(());
    }

    if cli.parallel {
        return run_parallel_services(&ctx);
    }

    if cli.report || cli.fix {
        return run_report_or_fix_workflow(&ctx);
    }

    if cli.cli {
        return cli_menu::run_cli_menu(&mut ctx);
    }

    tui::run_tui(&mut ctx)
}

fn dispatch_subcommand(ctx: &mut SuiteContext, cmd: Commands) -> Result<()> {
    match cmd {
        Commands::Service { target } => match target.trim().to_ascii_lowercase().as_str() {
            "all" => run_all_services(ctx),
            "parallel" => run_parallel_services(ctx),
            other => {
                let kind = ServiceKind::parse(other).ok_or_else(|| {
                    ServiceError::Validation(format!(
                        "Unknown service '{other}'. Valid: go, ruby, cargo, node, nvm, meson, python, electron, venv, all, parallel"
                    ))
                })?;
                run_service(ctx, kind)
            }
        },
        Commands::Hive { action } => match action {
            HiveAction::Sync => run_sync(ctx),
            HiveAction::Inject { package } => install_resilient_tool(ctx, &package).map(|_| ()),
            HiveAction::Eject { package } => remove_hive_tool(ctx, &package),
            HiveAction::Adopt { package } => adopt_hive_tool(ctx, &package),
            HiveAction::PruneOrphan { package } => prune_orphaned_hive_tool(ctx, &package),
            HiveAction::List => {
                let inv = list_hive_tools(ctx);
                println!("Registered present : {:?}", inv.registered_present);
                println!("Registered orphaned: {:?}", inv.registered_orphaned);
                println!("Untracked live     : {:?}", inv.untracked_live);
                Ok(())
            }
            HiveAction::CleanGhosts => clean_pip_ghosts(ctx).map(|_| ()),
        },
        Commands::Pac { action } => match action {
            PacAction::Status => {
                let backend = resolve_pac_backend(ctx)
                    .map(|p| p.display().to_string())
                    .unwrap_or_else(|| "NOT FOUND".into());
                let frontend = resolve_pac_frontend(ctx)
                    .map(|p| p.display().to_string())
                    .unwrap_or_else(|| "NOT FOUND".into());
                println!("4ndr0pac backend : {backend}");
                println!("4ndr0pac frontend: {frontend}");
                Ok(())
            }
            PacAction::Analyze => run_pac_directive(ctx, PacDirective::Analyze, None),
            PacAction::News => run_pac_directive(ctx, PacDirective::ArchNews, None),
            PacAction::ListAur => run_pac_directive(ctx, PacDirective::ListAur, None),
            PacAction::BySize => run_pac_directive(ctx, PacDirective::BySize, None),
            PacAction::Info { package } => {
                run_pac_directive(ctx, PacDirective::PackageInfo, Some(&package))
            }
            PacAction::FindFile { path } => {
                run_pac_directive(ctx, PacDirective::FindFileOwner, Some(&path))
            }
            PacAction::Update => run_pac_directive(ctx, PacDirective::UpdateSystem, None),
            PacAction::Maintain => run_pac_directive(ctx, PacDirective::MaintainSystem, None),
            PacAction::Fix => run_pac_directive(ctx, PacDirective::FixErrors, None),
            PacAction::Cleanup => run_pac_directive(ctx, PacDirective::Cleanup, None),
            PacAction::Ui => launch_pac_interactive(ctx),
        },
        Commands::Purge { force } => run_purge_matrix(ctx, force),
        Commands::Prune => run_prunesys(ctx),
        Commands::Audit { fix } => {
            if fix {
                ctx.fix_mode = true;
            }
            let report = run_full_audit(ctx)?;
            if !report.is_clean() && !ctx.dry_run {
                return Err(ServiceError::Operation(format!(
                    "Audit found {} issue(s).",
                    report.failed_count()
                )));
            }
            Ok(())
        }
        Commands::Plugin { action } => match action {
            PluginAction::ScrAliases { force } => generate_scr_aliases(ctx, force).map(|_| ()),
        },
        Commands::Systemd { action } => match action {
            SystemdAction::Install => install_systemd_timer(ctx),
            SystemdAction::Uninstall => uninstall_systemd_timer(ctx),
        },
        Commands::Settings { action } => match action {
            SettingsAction::Path => {
                let _ = writeln!(std::io::stdout(), "{}", ctx.paths.config_file.display());
                Ok(())
            }
            SettingsAction::Init => init_config(ctx),
            SettingsAction::Show => {
                let json = serde_json::to_string_pretty(&ctx.config)
                    .map_err(|e| ServiceError::Config(format!("serialize config: {e}")))?;
                let _ = writeln!(std::io::stdout(), "{json}");
                Ok(())
            }
            SettingsAction::Edit => open_config_in_editor(ctx),
            SettingsAction::Set { key, value } => set_config_value(ctx, &key, &value),
            SettingsAction::Reset => reset_config(ctx),
        },
        Commands::Run {
            task_id,
            arg,
            force,
        } => execute_task_by_id(ctx, &task_id, arg.as_deref(), force),
        Commands::Tasks { .. } => Ok(()),
    }
}

/// Mirrors `main.sh` `--report` / `--fix` contract:
/// verifies Ghost Link integrity, runs full environment audit (with optional remediation when `fix_mode` is set),
/// touches `.scr_dirty` only when `fix_mode` ran live, and fails closed if any audit checks remain failed.
fn run_report_or_fix_workflow(ctx: &SuiteContext) -> Result<()> {
    ctx.ensure_ghost_link()?;
    let report = run_full_audit(ctx)?;
    if ctx.fix_mode && !ctx.dry_run {
        let _ = ctx.paths.mark_scr_dirty();
    }
    if !report.is_clean() && !ctx.dry_run {
        return Err(ServiceError::Operation(format!(
            "Audit found {} issue(s).",
            report.failed_count()
        )));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn report_workflow_runs_audit_only_and_never_touches_scr_dirty() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, true).expect("init");
        ctx.report_mode = true;
        ctx.fix_mode = false;
        run_report_or_fix_workflow(&ctx).expect("dry-run report workflow must succeed");
        assert!(!ctx.paths.scr_dirty_flag().exists());
        let joined = ctx.logger.recent_lines().join("\n");
        assert!(joined.contains("Starting Environment Audit"));
        assert!(!joined.contains("Running All Optimization Services"));
    }
}
