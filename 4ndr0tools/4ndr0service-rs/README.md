# 4ndr0service-rs (v1.7.0)

Self-contained Rust suite for XDG environment optimization, Python Hive management, cleanup matrix, and audit verification — featuring a `linutil`-inspired Ratatui TUI, interactive CLI menu, scriptable CLI, and out-of-tree enterprise `install.sh` + `Makefile`.

## Architecture

- **`crates/core` (`ndr0service-core`)**: Self-contained core library providing XDG path resolution (`paths`), RAII `flock(2)` mutex (`lock`), thread-safe dual-sink logger with 4,000-line ring buffer and 512 KiB rotation (`logging`), terminal UI/palette primitives (`ui`), config lifecycle (`config`/`settings`), bounded live-streaming command runner with `SIGTERM -> 3s -> SIGKILL` cancellation (`exec`), 9 ecosystem optimizers (`services`), Python Hive manager (`hive`), Purge Matrix & `prunesys` (`purge`), environment & auditd verification (`audit`), SCR Zsh alias indexer (`plugin`), systemd user timer lifecycle (`systemd`), and the 26-task canonical registry (`registry`).
- **`crates/cli` (`4ndr0service-rs`)**: Non-blocking Ratatui TUI (background worker thread, braille spinner, live elapsed timer, scrollable color-coded Live Log Viewport, `c`/`Esc` live cancellation, visible `.config` status), interactive CLI menu (`--cli`), and full subcommand CLI.
- **`install.sh` & `Makefile`**: Idempotent, atomic, rollback-guarded installer compiling out-of-tree into `${XDG_CACHE_HOME:-$HOME/.cache}/4ndr0service-rs/target` and automatically removing stale in-tree `target/` trees.
- **`config.default.json`**: Reference configuration template documenting the canonical `$XDG_CONFIG_HOME/4ndr0service/config.json` schema.

## Quick Start (Zsh / POSIX)

```zsh
# Build & test (uses out-of-tree CARGO_TARGET_DIR automatically via Makefile)
make check

# Dry-run and live enterprise install
make install-dry
make install

# Launch the non-blocking Ratatui TUI (default)
4ndr0service-rs

# Fast read-only environment audit report
4ndr0service-rs --report

# Inspect or initialize configuration
4ndr0service-rs settings path
4ndr0service-rs settings init
4ndr0service-rs settings show
4ndr0service-rs settings set node_version 22.11.0
4ndr0service-rs settings reset

# List all 26 canonical tasks
4ndr0service-rs tasks --json

# Run a single optimization service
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
