pub mod audit;
pub mod config;
pub mod context;
pub mod error;
pub mod exec;
pub mod hive;
pub mod lock;
pub mod logging;
pub mod paths;
pub mod plugin;
pub mod purge;
pub mod registry;
pub mod services;
pub mod settings;
pub mod systemd;

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};
use crate::services::ServiceKind;

/// Execute any canonical registry task by its stable ID (e.g. `"svc.go"`, `"audit.full"`, `"hive.sync"`).
/// Used by both the Ratatui TUI and CLI subcommand dispatcher so every registered task is 100% wired.
pub fn execute_task_by_id(
    ctx: &mut SuiteContext,
    task_id: &str,
    arg: Option<&str>,
    force: bool,
) -> Result<()> {
    match task_id {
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
        "cleanup.purge" => purge::run_purge_matrix(ctx, force),
        "cleanup.prunesys" => purge::run_prunesys(ctx),
        "audit.full" => audit::run_full_audit(ctx).map(|_| ()),
        "systemd.install" => systemd::install_systemd_timer(ctx),
        "systemd.uninstall" => systemd::uninstall_systemd_timer(ctx),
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
