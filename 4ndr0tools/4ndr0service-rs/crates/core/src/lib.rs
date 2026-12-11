pub mod audit;
pub mod config;
pub mod context;
pub mod error;
pub mod exec;
pub mod hive;
pub mod lock;
pub mod logging;
pub mod pac;
pub mod paths;
pub mod plugin;
pub mod purge;
pub mod registry;
pub mod services;
pub mod settings;
pub mod systemd;
pub mod ui;

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::services::ServiceKind;

/// Execute any canonical registry task by its stable ID (e.g. `"svc.go"`, `"audit.full"`, `"config.show"`).
/// Used by both the Ratatui TUI background worker and CLI subcommand dispatcher so every registered task is 100% wired.
pub fn execute_task_by_id(
    ctx: &mut SuiteContext,
    task_id: &str,
    arg: Option<&str>,
    force: bool,
) -> Result<()> {
    match task_id {
        "svc.all" => services::run_all_services(ctx),
        "svc.parallel" => services::run_parallel_services(ctx),
        "svc.go" => services::run_service(ctx, ServiceKind::Go),
        "svc.ruby" => services::run_service(ctx, ServiceKind::Ruby),
        "svc.cargo" => services::run_service(ctx, ServiceKind::Cargo),
        "svc.node" => services::run_service(ctx, ServiceKind::Node),
        "svc.nvm" => services::run_service(ctx, ServiceKind::Nvm),
        "svc.meson" => services::run_service(ctx, ServiceKind::Meson),
        "svc.python" => services::run_service(ctx, ServiceKind::Python),
        "svc.electron" => services::run_service(ctx, ServiceKind::Electron),
        "svc.venv" => services::run_service(ctx, ServiceKind::Venv),
        "hive.sync" => hive::run_sync(ctx),
        "hive.inject" => {
            let pkg = arg.filter(|s| !s.trim().is_empty()).ok_or_else(|| {
                ServiceError::Validation("hive.inject requires a package_name argument".into())
            })?;
            hive::install_resilient_tool(ctx, pkg).map(|_| ())
        }
        "hive.eject" => {
            let pkg = arg.filter(|s| !s.trim().is_empty()).ok_or_else(|| {
                ServiceError::Validation("hive.eject requires a package_name argument".into())
            })?;
            hive::remove_hive_tool(ctx, pkg)
        }
        "hive.list" => {
            let _ = hive::list_hive_tools(ctx);
            Ok(())
        }
        "hive.clean_ghosts" => hive::clean_pip_ghosts(ctx).map(|_| ()),
        "hive.adopt" => {
            let pkg = arg.filter(|s| !s.trim().is_empty()).ok_or_else(|| {
                ServiceError::Validation("hive.adopt requires a package_name argument".into())
            })?;
            hive::adopt_hive_tool(ctx, pkg)
        }
        "hive.prune_orphan" => {
            let pkg = arg.filter(|s| !s.trim().is_empty()).ok_or_else(|| {
                ServiceError::Validation(
                    "hive.prune_orphan requires a package_name argument".into(),
                )
            })?;
            hive::prune_orphaned_hive_tool(ctx, pkg)
        }
        "pac.analyze" => pac::run_pac_directive(ctx, pac::PacDirective::Analyze, None),
        "pac.news" => pac::run_pac_directive(ctx, pac::PacDirective::ArchNews, None),
        "pac.list_aur" => pac::run_pac_directive(ctx, pac::PacDirective::ListAur, None),
        "pac.by_size" => pac::run_pac_directive(ctx, pac::PacDirective::BySize, None),
        "pac.info" => pac::run_pac_directive(ctx, pac::PacDirective::PackageInfo, arg),
        "pac.find_file" => pac::run_pac_directive(ctx, pac::PacDirective::FindFileOwner, arg),
        "pac.update" => pac::run_pac_directive(ctx, pac::PacDirective::UpdateSystem, None),
        "pac.maintain" => pac::run_pac_directive(ctx, pac::PacDirective::MaintainSystem, None),
        "pac.fix" => pac::run_pac_directive(ctx, pac::PacDirective::FixErrors, None),
        "pac.cleanup" => pac::run_pac_directive(ctx, pac::PacDirective::Cleanup, None),
        "pac.ui" => pac::launch_pac_interactive(ctx),
        "cleanup.purge" => purge::run_purge_matrix(ctx, force),
        "cleanup.prunesys" => purge::run_prunesys(ctx),
        "audit.full" => audit::run_full_audit(ctx).map(|_| ()),
        "systemd.install" => systemd::install_systemd_timer(ctx),
        "systemd.uninstall" => systemd::uninstall_systemd_timer(ctx),
        "config.show" => settings::log_config_summary(ctx),
        "config.init" => settings::init_config(ctx),
        "config.edit" => settings::open_config_in_editor(ctx),
        "config.reset" => settings::reset_config(ctx),
        "plugin.scr_aliases" => plugin::generate_scr_aliases(ctx, force).map(|_| ()),
        other => Err(ServiceError::Validation(format!(
            "Unknown task id: '{other}'"
        ))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use crate::registry::canonical_tasks;
    use tempfile::tempdir;

    #[test]
    fn every_canonical_task_is_wired_in_execute_task_by_id() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, true).expect("init");

        for task in canonical_tasks() {
            let arg = task.requires_arg.map(|_| "samplepkg");
            execute_task_by_id(&mut ctx, task.id, arg, true)
                .unwrap_or_else(|e| panic!("task {} failed in dry-run: {e}", task.id));
        }
    }
}
