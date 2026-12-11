use std::io::{self, BufRead, Write};
use std::time::Instant;

use ndr0libs::ui::{format_err, format_ok, format_op, header_banner, ready_banner};
use ndr0service_core::audit::run_full_audit;
use ndr0service_core::context::SuiteContext;
use ndr0service_core::error::Result;
use ndr0service_core::hive::{
    clean_pip_ghosts, install_resilient_tool, list_hive_tools, remove_hive_tool, run_sync,
};
use ndr0service_core::plugin::generate_scr_aliases;
use ndr0service_core::purge::{run_prunesys, run_purge_matrix};
use ndr0service_core::services::{
    run_all_services, run_parallel_services, run_service, ServiceKind,
};
use ndr0service_core::settings::{
    init_config, log_config_summary, open_config_in_editor, reset_config,
};
use ndr0service_core::systemd::install_systemd_timer;

/// Interactive CLI menu mirroring `view/cli.sh` + `4ndr0libs-bash` branding,
/// live elapsed status banners, config lifecycle actions, and clean EOF exit.
pub fn run_cli_menu(ctx: &mut SuiteContext) -> Result<()> {
    let stdin = io::stdin();
    let mut reader = stdin.lock();
    let mut input = String::new();

    println!("{}", header_banner("4NDR0SERVICE-RS"));
    println!("{}", ready_banner("4NDR0TOOLS PHASE 1 : RUST SUITE"));

    loop {
        print_menu(ctx);
        print!("Select option [0-18, c/i/s/r/d]: ");
        let _ = io::stdout().flush();

        input.clear();
        let bytes = match reader.read_line(&mut input) {
            Ok(n) => n,
            Err(e) => {
                ctx.logger.warn(format!("stdin read error: {e}"));
                break;
            }
        };
        if bytes == 0 {
            println!();
            break;
        }

        let choice = input.trim();
        if matches!(choice, "0" | "q" | "quit" | "exit") {
            break;
        }
        if choice.is_empty() {
            continue;
        }

        let started = Instant::now();
        println!(
            "{}",
            format_op(&format!("Dispatching selection '{choice}'..."))
        );

        let res = match choice {
            "1" => run_all_services(ctx),
            "2" => run_parallel_services(ctx),
            "3" => run_service(ctx, ServiceKind::Go),
            "4" => run_service(ctx, ServiceKind::Ruby),
            "5" => run_service(ctx, ServiceKind::Cargo),
            "6" => run_service(ctx, ServiceKind::Node),
            "7" => run_service(ctx, ServiceKind::Nvm),
            "8" => run_service(ctx, ServiceKind::Meson),
            "9" => run_service(ctx, ServiceKind::Python),
            "10" => run_service(ctx, ServiceKind::Electron),
            "11" => run_service(ctx, ServiceKind::Venv),
            "12" => run_sync(ctx),
            "13" => {
                if let Some(pkg) = prompt_line(&mut reader, "Package to inject into Python Hive: ")
                {
                    install_resilient_tool(ctx, &pkg).map(|_| ())
                } else {
                    Ok(())
                }
            }
            "14" => {
                if let Some(pkg) = prompt_line(&mut reader, "Package to eject from Python Hive: ") {
                    remove_hive_tool(ctx, &pkg)
                } else {
                    Ok(())
                }
            }
            "15" => {
                let inv = list_hive_tools(ctx);
                println!("  Registered present : {:?}", inv.registered_present);
                println!("  Registered orphaned: {:?}", inv.registered_orphaned);
                println!("  Untracked live     : {:?}", inv.untracked_live);
                let _ = clean_pip_ghosts(ctx);
                Ok(())
            }
            "16" => {
                let confirm = prompt_line(
                    &mut reader,
                    "Deep Clean (Purge Matrix) is DESTRUCTIVE. Type 'yes' to confirm: ",
                );
                if confirm.as_deref() == Some("yes") || ctx.dry_run {
                    run_purge_matrix(ctx, true)
                } else {
                    ctx.logger.info("Purge Matrix cancelled.");
                    Ok(())
                }
            }
            "17" => run_prunesys(ctx),
            "18" => {
                let _ = run_full_audit(ctx)?;
                let _ = generate_scr_aliases(ctx, false);
                let _ = install_systemd_timer(ctx);
                Ok(())
            }
            "c" | "config" => log_config_summary(ctx),
            "i" | "init" => init_config(ctx),
            "s" | "settings" => open_config_in_editor(ctx),
            "r" | "reset" => {
                let confirm = prompt_line(
                    &mut reader,
                    "Reset config.json to defaults? Type 'yes' to confirm: ",
                );
                if confirm.as_deref() == Some("yes") || ctx.dry_run {
                    reset_config(ctx)
                } else {
                    ctx.logger.info("Config reset cancelled.");
                    Ok(())
                }
            }
            "d" => {
                ctx.dry_run = !ctx.dry_run;
                ctx.logger
                    .info(format!("Dry-run mode toggled: {}", ctx.dry_run));
                Ok(())
            }
            other => {
                println!("Unknown selection: '{other}'");
                Ok(())
            }
        };

        let elapsed = started.elapsed();
        match res {
            Ok(()) => {
                println!(
                    "{}",
                    format_ok(&format!(
                        "Selection '{choice}' completed in {:.2}s.",
                        elapsed.as_secs_f64()
                    ))
                );
            }
            Err(err) => {
                ctx.logger.fail(format!("Operation error: {err}"));
                println!(
                    "{}",
                    format_err(&format!(
                        "Selection '{choice}' failed after {:.2}s: {err}",
                        elapsed.as_secs_f64()
                    ))
                );
            }
        }
    }

    Ok(())
}

fn prompt_line<R: BufRead>(reader: &mut R, prompt: &str) -> Option<String> {
    print!("{prompt}");
    let _ = io::stdout().flush();
    let mut line = String::new();
    match reader.read_line(&mut line) {
        Ok(0) | Err(_) => None,
        Ok(_) => {
            let trimmed = line.trim().to_string();
            if trimmed.is_empty() {
                None
            } else {
                Some(trimmed)
            }
        }
    }
}

fn print_menu(ctx: &SuiteContext) {
    let mode = if ctx.dry_run { "DRY-RUN" } else { "LIVE" };
    println!(
        "\n=== 4ndr0service-rs Interactive CLI [{mode}] ===\n  Config: {}",
        ctx.paths.config_file.display()
    );
    println!("  1) Run All Optimization Services (Sequential)");
    println!("  2) Run Parallel Services (Go, Ruby, Cargo)");
    println!("  3) Optimize Go              4) Optimize Ruby");
    println!("  5) Optimize Cargo           6) Optimize Node.js");
    println!("  7) Optimize NVM             8) Optimize Meson/Ninja");
    println!("  9) Optimize Python         10) Optimize Electron");
    println!(" 11) Optimize Venv & Pipx    12) Sync Python Hive & Ghost Links");
    println!(" 13) Inject Hive Tool        14) Eject Hive Tool");
    println!(" 15) List Hive & Clean Ghosts 16) Deep Clean (Purge Matrix)");
    println!(" 17) Unified Cache Prune     18) Audit + SCR Aliases + Systemd");
    println!("  c) Show config summary      i) Init/verify config.json");
    println!("  s) Edit config.json         r) Reset config.json");
    println!("  d) Toggle Dry-Run           0) Exit");
}
