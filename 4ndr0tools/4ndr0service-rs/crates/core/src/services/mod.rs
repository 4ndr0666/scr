pub mod cargo;
pub mod electron;
pub mod go;
pub mod meson;
pub mod node;
pub mod nvm;
pub mod python;
pub mod ruby;
pub mod venv;

use std::thread;

use crate::context::SuiteContext;
use crate::error::{Result, ServiceError};

/// All 9 optimization services in `4ndr0service-rs`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ServiceKind {
    Go,
    Ruby,
    Cargo,
    Node,
    Nvm,
    Meson,
    Python,
    Electron,
    Venv,
}

impl ServiceKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Go => "go",
            Self::Ruby => "ruby",
            Self::Cargo => "cargo",
            Self::Node => "node",
            Self::Nvm => "nvm",
            Self::Meson => "meson",
            Self::Python => "python",
            Self::Electron => "electron",
            Self::Venv => "venv",
        }
    }

    pub fn parse(name: &str) -> Option<Self> {
        match name.trim().to_ascii_lowercase().as_str() {
            "go" | "svc.go" => Some(Self::Go),
            "ruby" | "svc.ruby" => Some(Self::Ruby),
            "cargo" | "rust" | "svc.cargo" => Some(Self::Cargo),
            "node" | "nodejs" | "svc.node" => Some(Self::Node),
            "nvm" | "svc.nvm" => Some(Self::Nvm),
            "meson" | "ninja" | "svc.meson" => Some(Self::Meson),
            "python" | "svc.python" => Some(Self::Python),
            "electron" | "svc.electron" => Some(Self::Electron),
            "venv" | "pipx" | "svc.venv" => Some(Self::Venv),
            _ => None,
        }
    }

    /// Services executed during `run_all_services` (mirrors `controller.sh`: skips standalone `nvm`
    /// because `node` delegates to `nvm` as its D-04 prerequisite).
    pub fn sequential_batch() -> &'static [Self] {
        &[
            Self::Go,
            Self::Ruby,
            Self::Cargo,
            Self::Node,
            Self::Meson,
            Self::Python,
            Self::Electron,
            Self::Venv,
        ]
    }
}

/// Dispatch a single optimization service by `ServiceKind`.
pub fn run_service(ctx: &mut SuiteContext, kind: ServiceKind) -> Result<()> {
    if ctx.is_cancelled() {
        return Err(ServiceError::Cancelled(kind.as_str().to_string()));
    }
    match kind {
        ServiceKind::Go => go::optimize_go(ctx),
        ServiceKind::Ruby => ruby::optimize_ruby(ctx),
        ServiceKind::Cargo => cargo::optimize_cargo(ctx),
        ServiceKind::Node => node::optimize_node(ctx),
        ServiceKind::Nvm => nvm::optimize_nvm(ctx),
        ServiceKind::Meson => meson::optimize_meson(ctx),
        ServiceKind::Python => python::optimize_python(ctx),
        ServiceKind::Electron => electron::optimize_electron(ctx),
        ServiceKind::Venv => venv::optimize_venv(ctx),
    }
}

/// Run all optimization services sequentially in recoverable mode (mirrors `controller.sh::run_all_services`).
/// A failure in one service does not abort the remaining services, unless cancelled by the operator.
/// Touches `XDG_CACHE_HOME/.scr_dirty` when not in dry-run mode.
pub fn run_all_services(ctx: &mut SuiteContext) -> Result<()> {
    ctx.logger
        .info("=== Running All Optimization Services (Sequential) ===");

    let batch = ServiceKind::sequential_batch();
    let total = batch.len();
    let mut failed: Vec<String> = Vec::new();
    for (idx, &svc) in batch.iter().enumerate() {
        if ctx.is_cancelled() {
            return Err(ServiceError::Cancelled("run_all_services".into()));
        }
        ctx.logger.info(format!(
            "--- [{}/{}] Running service: {} ---",
            idx + 1,
            total,
            svc.as_str()
        ));
        if let Err(err) = run_service(ctx, svc) {
            if matches!(err, ServiceError::Cancelled(_)) {
                return Err(err);
            }
            ctx.logger
                .fail(format!("Service '{}' failed: {err}", svc.as_str()));
            failed.push(format!("{}: {err}", svc.as_str()));
        }
    }

    if !ctx.dry_run {
        let _ = ctx.paths.mark_scr_dirty();
    }

    if !failed.is_empty() {
        return Err(ServiceError::Operation(format!(
            "{} service(s) failed: {}",
            failed.len(),
            failed.join("; ")
        )));
    }

    ctx.logger
        .ok("All optimization services completed cleanly.");
    Ok(())
}

/// Run independent non-conflicting services (`go`, `ruby`, `cargo`) concurrently via scoped threads
/// (mirrors `controller.sh::run_parallel_services`).
pub fn run_parallel_services(ctx: &SuiteContext) -> Result<()> {
    ctx.logger
        .info("=== Running Independent Services in Parallel (go, ruby, cargo) ===");

    let results: Vec<(&'static str, Result<()>)> = thread::scope(|s| {
        let h_go = s.spawn(|| ("go", go::optimize_go(ctx)));
        let h_ruby = s.spawn(|| ("ruby", ruby::optimize_ruby(ctx)));
        let h_cargo = s.spawn(|| ("cargo", cargo::optimize_cargo(ctx)));

        let mut out = Vec::with_capacity(3);
        for handle in [h_go, h_ruby, h_cargo] {
            match handle.join() {
                Ok(res) => out.push(res),
                Err(_) => out.push((
                    "worker",
                    Err(ServiceError::Operation("parallel worker panicked".into())),
                )),
            }
        }
        out
    });

    if !ctx.dry_run {
        let _ = ctx.paths.mark_scr_dirty();
    }

    let mut failed = Vec::new();
    for (name, res) in results {
        if let Err(err) = res {
            ctx.logger
                .fail(format!("Parallel service '{name}' failed: {err}"));
            failed.push(format!("{name}: {err}"));
        }
    }

    if !failed.is_empty() {
        return Err(ServiceError::Operation(format!(
            "{} parallel service(s) failed: {}",
            failed.len(),
            failed.join("; ")
        )));
    }

    ctx.logger
        .ok("Parallel services (go, ruby, cargo) completed cleanly.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn sequential_and_parallel_dry_run_batches_succeed() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, true).expect("init");

        run_all_services(&mut ctx).expect("sequential batch dry-run");
        run_parallel_services(&ctx).expect("parallel batch dry-run");
        assert_eq!(ServiceKind::parse("svc.python"), Some(ServiceKind::Python));
        assert_eq!(ServiceKind::parse("unknown"), None);
    }
}
