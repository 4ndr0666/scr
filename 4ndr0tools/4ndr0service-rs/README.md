# 4ndr0service-rs

Phase 1 of the **4ndr0tools Rust Suite** — a native Rust rewrite of `4ndr0tools/4ndr0service` (v1.5.1 parity) structured around a `linutil`-style categorized task registry, Ratatui TUI, 18-item interactive CLI menu, and scriptable subcommands.

## Workspace Layout

- `crates/core` (`ndr0service-core`): Zero-panic library crate containing XDG path resolution, per-EUID `flock` mutex, atomic `config.json` persistence, ANSI-free rotating `service.log` (512 KiB `.1`), process-group bounded subprocess execution (`SIGTERM` -> 10s -> `SIGKILL`), all 9 ecosystem optimization services, Python Hive (`ascension`), `purge_matrix` & 6-ecosystem `prunesys`, environment & auditd verification, collision-safe SCR Zsh alias indexer, systemd user timer lifecycle, settings manager, and the 20-task canonical registry.
- `crates/cli` (`4ndr0service-rs`): Binary crate exposing all legacy `main.sh` flags (`--report`, `--fix`, `--parallel`, `--test`, `--cli`), `--dry-run`, `--tui`, subcommands (`service`, `hive`, `purge`, `prune`, `audit`, `plugin`, `systemd`, `settings`, `tasks`, `run`), the 18-item CLI menu, and the Ratatui TUI.

## Quick Start

```bash
cargo build --release --manifest-path 4ndr0tools/4ndr0service-rs/Cargo.toml
./4ndr0tools/4ndr0service-rs/target/release/4ndr0service-rs --help
./4ndr0tools/4ndr0service-rs/target/release/4ndr0service-rs tasks --json
./4ndr0tools/4ndr0service-rs/target/release/4ndr0service-rs --dry-run --report
```

## Verification

```bash
cargo fmt --manifest-path 4ndr0tools/4ndr0service-rs/Cargo.toml --all -- --check
cargo clippy --manifest-path 4ndr0tools/4ndr0service-rs/Cargo.toml --workspace --all-targets -- -D warnings
cargo test --manifest-path 4ndr0tools/4ndr0service-rs/Cargo.toml --workspace
```
