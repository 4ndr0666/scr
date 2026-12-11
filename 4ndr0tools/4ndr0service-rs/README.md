# 4ndr0service-rs (v1.6.0)

Phase 1 of the **4ndr0tools Rust Suite** — a `linutil`-style Ratatui TUI, interactive CLI menu, and scriptable CLI mirroring `4ndr0tools/4ndr0service` with zero shell-eval hazards, bounded process execution, live streaming output, cancellation, and shared foundation primitives in `4ndr0tools/4ndr0libs/4ndr0libs-rs` (`ndr0libs`).

## Architecture

- **`4ndr0tools/4ndr0libs/4ndr0libs-rs` (`ndr0libs`)**: Shared Rust foundation crate living alongside `4ndr0libs-bash`, providing:
  - Verbatim `4ndr0libs-bash` 256-color palette (`CYAN_256`, `ORANGE_256`, `RED_256`), box-framed headers, log formatters, and ANSI CSI stripping (`ndr0libs::ui`).
  - XDG Base Directory resolution and POSIX EUID helpers (`ndr0libs::xdg`).
  - User-scoped RAII `flock(2)` mutex (`ndr0libs::lock::SuiteLock`).
  - Thread-safe dual-sink logger with 4,000-line live ring buffer and 512 KiB log rotation (`ndr0libs::logging::SuiteLogger`).
- **`crates/core` (`ndr0service-core`)**: Config lifecycle, bounded live-streaming command runner with `SIGTERM -> 3s -> SIGKILL` cancellation, 9 ecosystem optimizers, Python Hive manager, Purge Matrix & `prunesys`, environment audit, SCR Zsh alias indexer, systemd user timer manager, and the 26-task canonical registry.
- **`crates/cli` (`4ndr0service-rs`)**: Non-blocking Ratatui TUI (background worker thread, braille spinner, live elapsed timer, scrollable color-coded Live Log Viewport, `c`/`Esc` live cancellation, visible `.config` status), interactive CLI menu (`--cli`), and full subcommand CLI.
- **`config.default.json`**: Reference configuration template documenting the canonical `$XDG_CONFIG_HOME/4ndr0service/config.json` schema.

## Quick Start

```bash
# Build & test (includes shared ndr0libs)
cargo test --manifest-path 4ndr0tools/4ndr0service-rs/Cargo.toml --workspace

# Launch the non-blocking Ratatui TUI (default)
4ndr0service-rs

# Inspect or initialize configuration
4ndr0service-rs settings path
4ndr0service-rs settings init
4ndr0service-rs settings show
4ndr0service-rs settings set node_version 22.11.0
4ndr0service-rs settings reset

# List all 26 canonical tasks
4ndr0service-rs tasks --json

# Run a single optimization service or dry-run report
4ndr0service-rs --dry-run --report
4ndr0service-rs service go
```

## TUI Controls

- `Tab` / `Shift+Tab` or `h` / `l`: Switch category tabs
- `j` / `k` or `Up` / `Down`: Select task
- `/`: Filter tasks across all categories
- `d`: Toggle `DRY-RUN` / `LIVE` mode
- `Enter`: Run selected task asynchronously (with live streaming output, spinner, and elapsed timer)
- `c` / `Esc` (while running): Cancel active task (`SIGTERM` -> 3s grace -> `SIGKILL`)
- `PgUp` / `PgDn` or `[` / `]`: Scroll Live Log Viewport (`End` returns to live tail)
- `q` / `Esc` (when idle): Quit
