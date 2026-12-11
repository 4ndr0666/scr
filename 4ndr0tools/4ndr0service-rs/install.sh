#!/usr/bin/env bash
# File: install.sh
# Description: Enterprise-grade installer for 4ndr0service-rs (Self-Contained Rust Suite).
#
# Capabilities:
#   - Idempotent:  safe to run repeatedly; detects existing installs and updates atomically.
#   - Atomic:      stages binary via temp file + mv and backs up any prior binary inside a
#                  POSIX EXIT trap so partial installs roll back cleanly on abort or error.
#   - Dry-run:     full simulation with zero filesystem writes and guaranteed exit 0.
#   - Uninstall:   Scorch Protocol teardown — disables/removes systemd user units, lock files,
#                  managed auditd rules (via targeted auditctl -W, never -D), and installed binary.
#   - Out-of-tree: compiles into $XDG_CACHE_HOME/4ndr0service-rs/target and purges any stale
#                  in-tree target/ directory so Zsh PATH indexers never overflow ARG_MAX.
#   - SUDO-safe:   preserves real user ownership for cargo build, XDG config, and systemd --user.
#   - Verified:    checks installed --version against Cargo.toml, initializes config.json,
#                  self-heals SCR aliases, deploys systemd + auditd, and gates on --report.

# Prevent execution if this script was only partially downloaded (linutil pattern)
{
set -euo pipefail
IFS=$'\n\t'

SOURCE_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]:-$0}")")" && pwd -P)"
BIN_NAME="4ndr0service-rs"

if [[ -n "${SUDO_USER:-}" ]]; then
    _REAL_USER="$SUDO_USER"
    _REAL_HOME="$(getent passwd "$SUDO_USER" | cut -d: -f6)"
else
    _REAL_USER="${USER:-$(id -un 2>/dev/null || printf 'unknown')}"
    _REAL_HOME="${HOME}"
fi

_REAL_XDG_DATA_HOME="${XDG_DATA_HOME:-${_REAL_HOME}/.local/share}"
_REAL_XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-${_REAL_HOME}/.config}"
_REAL_XDG_CACHE_HOME="${XDG_CACHE_HOME:-${_REAL_HOME}/.cache}"
_REAL_CARGO_HOME="${CARGO_HOME:-${_REAL_XDG_DATA_HOME}/cargo}"
_REAL_CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-${_REAL_XDG_CACHE_HOME}/4ndr0service-rs/target}"
DEFAULT_BIN_DIR="${_REAL_CARGO_HOME}/bin"

BIN_DIR=""
DRY_RUN=false
UNINSTALL=false
SKIP_SYSTEMD=false
SKIP_REPORT=false
NO_BUILD=false
ASSUME_YES=false

_ROLLBACK_NEEDED=false
_INSTALLED_BIN=""
_BACKUP_BIN=""
_TMP_STAGE=""

log_info()  { printf "\033[1;32m[INFO]\033[0m    %s\n" "$*"; }
log_warn()  { printf "\033[1;33m[WARN]\033[0m    %s\n" "$*" >&2; }
log_error() { printf "\033[1;31m[ERROR]\033[0m   %s\n" "$*" >&2; }
log_step()  { printf "\033[1;36m[STEP]\033[0m    %s\n" "$*"; }
log_ok()    { printf "\033[1;32m[OK]\033[0m      %s\n" "$*"; }
log_dry()   { printf "\033[1;34m[DRY-RUN]\033[0m %s\n" "$*"; }

run_cmd() {
    if [[ "$DRY_RUN" == "true" ]]; then
        local IFS=' '
        log_dry "Would run: $*"
        return 0
    fi
    "$@"
}

run_as_real_user() {
    if [[ "$DRY_RUN" == "true" ]]; then
        local IFS=' '
        log_dry "Would run (as ${_REAL_USER}): $*"
        return 0
    fi
    if [[ "$(id -u)" -eq 0 && -n "${SUDO_USER:-}" ]]; then
        sudo -u "$_REAL_USER" \
            HOME="$_REAL_HOME" \
            XDG_CONFIG_HOME="$_REAL_XDG_CONFIG_HOME" \
            XDG_DATA_HOME="$_REAL_XDG_DATA_HOME" \
            XDG_CACHE_HOME="$_REAL_XDG_CACHE_HOME" \
            CARGO_HOME="$_REAL_CARGO_HOME" \
            "$@"
    else
        "$@"
    fi
}

_need_sudo_for_dir() {
    local dir="$1"
    if [[ "$(id -u)" -eq 0 ]]; then
        return 1
    fi
    local probe="$dir"
    while [[ ! -e "$probe" && "$probe" != "/" ]]; do
        probe="$(dirname "$probe")"
    done
    [[ ! -w "$probe" ]]
}

_cleanup_and_rollback() {
    local exit_code=$?
    if [[ -n "$_TMP_STAGE" && -e "$_TMP_STAGE" ]]; then
        rm -f "$_TMP_STAGE" 2>/dev/null || true
    fi

    if [[ "$DRY_RUN" == "true" ]]; then
        return 0
    fi

    if [[ "$_ROLLBACK_NEEDED" == "true" && $exit_code -ne 0 ]]; then
        log_error "Install aborted (exit ${exit_code}). Rolling back..."
        if [[ -n "$_BACKUP_BIN" && -f "$_BACKUP_BIN" && -n "$_INSTALLED_BIN" ]]; then
            if _need_sudo_for_dir "$(dirname "$_INSTALLED_BIN")"; then
                sudo mv -f "$_BACKUP_BIN" "$_INSTALLED_BIN" 2>/dev/null || true
            else
                mv -f "$_BACKUP_BIN" "$_INSTALLED_BIN" 2>/dev/null || true
            fi
            log_warn "Restored previous binary at ${_INSTALLED_BIN}"
        elif [[ -n "$_INSTALLED_BIN" && -e "$_INSTALLED_BIN" ]]; then
            case "$_INSTALLED_BIN" in
                /home/*|/opt/*|/usr/local/*|/tmp/*)
                    if _need_sudo_for_dir "$(dirname "$_INSTALLED_BIN")"; then
                        sudo rm -f "$_INSTALLED_BIN" 2>/dev/null || true
                    else
                        rm -f "$_INSTALLED_BIN" 2>/dev/null || true
                    fi
                    log_warn "Removed partial binary at ${_INSTALLED_BIN}"
                    ;;
                *)
                    log_error "Rollback REFUSED: '${_INSTALLED_BIN}' is outside safe prefixes."
                    ;;
            esac
        fi
    elif [[ -n "$_BACKUP_BIN" && -f "$_BACKUP_BIN" ]]; then
        rm -f "$_BACKUP_BIN" 2>/dev/null || true
    fi
}
trap '_cleanup_and_rollback' EXIT

normalize_path() {
    local p="$1"
    [[ "$p" == "~"* ]] && p="${_REAL_HOME}${p#~}"
    [[ "$p" != /* ]]   && p="$(pwd -P)/$p"
    p="$(readlink -m "$p" 2>/dev/null || printf '%s' "$p")"
    printf '%s' "${p%/}"
}

find_arch() {
    case "$(uname -m)" in
        x86_64|amd64)  printf 'x86_64' ;;
        aarch64|arm64) printf 'aarch64' ;;
        *)             log_error "Unsupported architecture: $(uname -m)"; exit 1 ;;
    esac
}

expected_cargo_version() {
    awk -F'"' '/^version[[:space:]]*=/ { print $2; exit }' "${SOURCE_DIR}/Cargo.toml"
}

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Options:
  -n, --dry-run       Simulate all actions; no filesystem changes made (exits 0).
  -u, --uninstall     Scorch Protocol teardown: remove binary, systemd units, lock, auditd rules.
  --bin-dir <DIR>     Target directory for ${BIN_NAME} (default: ${DEFAULT_BIN_DIR}).
  --skip-systemd      Skip systemd user timer and auditd rule deployment.
  --skip-report       Skip post-install --report audit verification gate.
  --no-build          Install from existing release binary without running cargo build.
  -y, --yes           Non-interactive mode (accept default target without prompting).
  -h, --help          Show this help.

Examples:
  ./$(basename "$0")                  # Build release and install to ${DEFAULT_BIN_DIR}
  ./$(basename "$0") -n               # Dry-run simulation
  ./$(basename "$0") -y --bin-dir /usr/local/bin
  ./$(basename "$0") -u               # Full teardown
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -n|--dry-run)     DRY_RUN=true; shift ;;
        -u|--uninstall)   UNINSTALL=true; shift ;;
        --skip-systemd)   SKIP_SYSTEMD=true; shift ;;
        --skip-report)    SKIP_REPORT=true; shift ;;
        --no-build)       NO_BUILD=true; shift ;;
        -y|--yes)         ASSUME_YES=true; shift ;;
        --bin-dir)
            [[ $# -ge 2 ]] || { log_error "--bin-dir requires a directory path"; exit 1; }
            BIN_DIR="$2"
            shift 2
            ;;
        -h|--help)        usage; exit 0 ;;
        *)                log_error "Unknown option: $1"; usage; exit 1 ;;
    esac
done

if [[ -z "$BIN_DIR" ]]; then
    if [[ "$DRY_RUN" == "false" && "$ASSUME_YES" == "false" && "$UNINSTALL" == "false" && -t 0 ]]; then
        printf "\033[1;36m[PROMPT]\033[0m Install bin directory [default: %s]: " "$DEFAULT_BIN_DIR"
        read -r _USER_INPUT || _USER_INPUT=""
        BIN_DIR="${_USER_INPUT:-$DEFAULT_BIN_DIR}"
    else
        BIN_DIR="$DEFAULT_BIN_DIR"
    fi
fi
BIN_DIR="$(normalize_path "$BIN_DIR")"
TARGET_BIN="${BIN_DIR}/${BIN_NAME}"

# ── UNINSTALL (SCORCH PROTOCOL) ───────────────────────────────────────────────
if [[ "$UNINSTALL" == "true" ]]; then
    log_step "Initiating Scorch Protocol for ${BIN_NAME}..."

    if [[ -x "$TARGET_BIN" ]]; then
        if [[ "$SKIP_SYSTEMD" == "false" ]]; then
            log_step "Running '${TARGET_BIN} systemd uninstall'..."
            run_as_real_user "$TARGET_BIN" systemd uninstall || log_warn "systemd uninstall returned non-zero; continuing cleanup."
        fi
    else
        if [[ "$SKIP_SYSTEMD" == "false" ]]; then
            _local_systemd="${_REAL_XDG_CONFIG_HOME}/systemd/user"
            for unit in env_maintenance.service env_maintenance.timer; do
                if [[ -f "${_local_systemd}/${unit}" ]]; then
                    run_as_real_user systemctl --user disable --now "${unit%.service}" 2>/dev/null || true
                    run_cmd rm -f "${_local_systemd}/${unit}"
                fi
            done
            if command -v systemctl &>/dev/null; then
                run_as_real_user systemctl --user daemon-reload 2>/dev/null || true
            fi
        fi
        if [[ -f /etc/audit/rules.d/4ndr0service.rules ]]; then
            run_cmd sudo rm -f /etc/audit/rules.d/4ndr0service.rules
            if command -v auditctl &>/dev/null; then
                run_cmd sudo auditctl -W "${_REAL_XDG_CONFIG_HOME}/4ndr0service" -p rwxa -k config_watch 2>/dev/null || true
                run_cmd sudo auditctl -W "${_REAL_XDG_DATA_HOME}" -p rwxa -k data_watch 2>/dev/null || true
                run_cmd sudo auditctl -W "${_REAL_XDG_CACHE_HOME}" -p rwxa -k cache_watch 2>/dev/null || true
            fi
            if command -v augenrules &>/dev/null; then
                run_cmd sudo augenrules --load 2>/dev/null || true
            fi
            log_ok "Removed managed auditd rules without clobbering unrelated rules."
        fi
    fi

    if [[ -e "$TARGET_BIN" || -L "$TARGET_BIN" ]]; then
        if _need_sudo_for_dir "$BIN_DIR"; then
            run_cmd sudo rm -f "$TARGET_BIN"
        else
            run_cmd rm -f "$TARGET_BIN"
        fi
        log_ok "Removed binary: ${TARGET_BIN}"
    else
        log_info "Binary not present at ${TARGET_BIN} (already removed)."
    fi

    if [[ "$TARGET_BIN" != "/usr/local/bin/${BIN_NAME}" && -L "/usr/local/bin/${BIN_NAME}" ]]; then
        run_cmd sudo rm -f "/usr/local/bin/${BIN_NAME}"
        log_ok "Removed symlink: /usr/local/bin/${BIN_NAME}"
    fi

    for lock_file in /tmp/4ndr0service_*.lock; do
        [[ -e "$lock_file" ]] || continue
        run_cmd rm -f "$lock_file" 2>/dev/null || run_cmd sudo rm -f "$lock_file" 2>/dev/null || true
    done

    if [[ "$DRY_RUN" == "true" ]]; then
        log_dry "Dry-run uninstall complete. No filesystem changes were made."
    else
        log_ok "Teardown complete. Zero traces remain."
    fi
    exit 0
fi

# ── INSTALL FLOW ──────────────────────────────────────────────────────────────
log_step "Source:  ${SOURCE_DIR}"
log_step "Target:  ${TARGET_BIN}"
[[ "$DRY_RUN" == "true" ]] && log_info "DRY-RUN mode active — no changes will be made."

if [[ ! -f "${SOURCE_DIR}/Cargo.toml" || ! -f "${SOURCE_DIR}/crates/cli/Cargo.toml" ]]; then
    log_error "Workspace Cargo.toml or crates/cli/Cargo.toml missing under ${SOURCE_DIR}"
    exit 1
fi

EXPECTED_VER="$(expected_cargo_version)"
log_step "Workspace version: ${EXPECTED_VER}"

HOST_ARCH="$(find_arch)"
log_step "Architecture: ${HOST_ARCH}"
_REAL_CARGO_TARGET_DIR="$(normalize_path "${_REAL_CARGO_TARGET_DIR}")"
log_step "Build cache:  ${_REAL_CARGO_TARGET_DIR}"
RELEASE_BIN="${_REAL_CARGO_TARGET_DIR}/release/${BIN_NAME}"

# Purge any legacy in-tree Cargo target/ directory when building out-of-tree so
# Zsh SCR PATH indexers never traverse thousands of build dirs and overflow ARG_MAX.
_LEGACY_IN_TREE_TARGET="${SOURCE_DIR}/target"
if [[ "$_REAL_CARGO_TARGET_DIR" != "$_LEGACY_IN_TREE_TARGET" && -d "$_LEGACY_IN_TREE_TARGET" ]]; then
    log_step "Removing legacy in-tree build dir ${_LEGACY_IN_TREE_TARGET} (out-of-tree cache active)..."
    run_cmd rm -rf "$_LEGACY_IN_TREE_TARGET"
fi

if [[ "$NO_BUILD" == "false" ]]; then
    log_step "Verifying Rust toolchain..."
    if ! command -v cargo &>/dev/null; then
        log_error "cargo not found on PATH. Install Rust (pacman -S rust / rustup) before installing."
        exit 1
    fi
    log_ok "cargo: $(cargo --version)"

    log_step "Building release binary (${BIN_NAME} v${EXPECTED_VER})..."
    run_as_real_user env CARGO_TARGET_DIR="${_REAL_CARGO_TARGET_DIR}" cargo build --release --manifest-path "${SOURCE_DIR}/Cargo.toml" --bin "${BIN_NAME}"
else
    log_info "Skipping cargo build (--no-build)."
fi

if [[ "$DRY_RUN" == "false" && ! -x "$RELEASE_BIN" ]]; then
    log_error "Expected compiled binary not found or not executable at ${RELEASE_BIN}"
    exit 1
fi

log_step "Installing ${BIN_NAME} atomically to ${TARGET_BIN}..."
if [[ "$DRY_RUN" == "true" ]]; then
    log_dry "Would ensure directory ${BIN_DIR} and atomically install ${RELEASE_BIN} -> ${TARGET_BIN}"
else
    if _need_sudo_for_dir "$BIN_DIR"; then
        sudo mkdir -p "$BIN_DIR"
    else
        mkdir -p "$BIN_DIR"
    fi

    if [[ -f "$TARGET_BIN" ]]; then
        _BACKUP_BIN="$(mktemp "/tmp/${BIN_NAME}.backup.XXXXXX")"
        cp -p "$TARGET_BIN" "$_BACKUP_BIN"
    fi

    _ROLLBACK_NEEDED=true
    _INSTALLED_BIN="$TARGET_BIN"
    _TMP_STAGE="${BIN_DIR}/.${BIN_NAME}.stage.$$"

    if _need_sudo_for_dir "$BIN_DIR"; then
        sudo install -m 0755 "$RELEASE_BIN" "$_TMP_STAGE"
        sudo mv -f "$_TMP_STAGE" "$TARGET_BIN"
    else
        install -m 0755 "$RELEASE_BIN" "$_TMP_STAGE"
        mv -f "$_TMP_STAGE" "$TARGET_BIN"
    fi
    _TMP_STAGE=""

    INSTALLED_VER="$("$TARGET_BIN" --version 2>&1 || true)"
    if [[ "$INSTALLED_VER" != *"${EXPECTED_VER}"* ]]; then
        log_error "Version mismatch after install: expected '${EXPECTED_VER}', got '${INSTALLED_VER}'"
        exit 1
    fi
    log_ok "Installed verified binary: ${INSTALLED_VER} (${TARGET_BIN})"
fi

log_step "Initializing config.json and self-healing SCR aliases..."
run_as_real_user "$TARGET_BIN" settings init
run_as_real_user "$TARGET_BIN" plugin scr-aliases --force

if [[ "$SKIP_SYSTEMD" == "false" ]]; then
    log_step "Deploying systemd user maintenance timer and auditd rules..."
    if command -v systemctl &>/dev/null && run_as_real_user systemctl --user list-units &>/dev/null 2>&1; then
        run_as_real_user "$TARGET_BIN" systemd install
    else
        log_warn "Systemd user session not available. Run '${TARGET_BIN} systemd install' after login."
    fi
else
    log_info "Skipping systemd deployment (--skip-systemd)."
fi

if [[ "$SKIP_REPORT" == "false" ]]; then
    log_step "Running post-install audit verification (--report)..."
    run_as_real_user "$TARGET_BIN" --report
else
    log_info "Skipping post-install --report verification (--skip-report)."
fi

_ROLLBACK_NEEDED=false
if [[ "$DRY_RUN" == "false" ]]; then
    log_ok "Deployment complete. ${BIN_NAME} v${EXPECTED_VER} is installed at ${TARGET_BIN}"
    if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
        log_warn "${BIN_DIR} is not currently in PATH; add it in your shell profile."
    fi
else
    log_dry "Dry-run complete. No filesystem changes were made."
fi
exit 0
} # End partial-download guard
