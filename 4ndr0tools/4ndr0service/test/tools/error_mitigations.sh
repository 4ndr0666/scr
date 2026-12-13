#!/usr/bin/env bash
# File: install.sh
# Description: Enterprise-grade installer for 4ndr0service Suite.
#
# Capabilities:
#   - Idempotent: safe to run multiple times; detects and migrates prior layouts.
#   - Atomic:     all filesystem mutations occur inside a POSIX trap so partial
#                 installs are detected and rolled back on abort or error.
#   - Dry-run:    full simulation with no writes.
#   - Uninstall:  complete teardown with lock/symlink cleanup.
#   - Migration:  detects the old test/src/ layout and moves files to test/.
#   - Systemd:    deploys and activates the env_maintenance timer automatically.
#   - Backwards compatible: gracefully handles installations from prior versions.

set -euo pipefail
IFS=$'\n\t'

# ── CONFIGURATION ─────────────────────────────────────────────────────────────
SOURCE_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]:-$0}")")" && pwd -P)"
DEFAULT_INSTALL_LOCATION="/opt/4ndr0service"
BIN_DIR="/usr/local/bin"
SYMLINK_PATH="${BIN_DIR}/4ndr0service"
DRY_RUN=false
UNINSTALL=false
SKIP_SYSTEMD=false
_ROLLBACK_NEEDED=false
_INSTALL_LOCATION=""   # set after prompt; used by rollback trap

# ── LOGGING (standalone; common.sh not yet sourced) ───────────────────────────
log_info()   { printf "\033[1;32m[INFO]\033[0m    %s\n" "$*"; }
log_warn()   { printf "\033[1;33m[WARN]\033[0m    %s\n" "$*" >&2; }
log_error()  { printf "\033[1;31m[ERROR]\033[0m   %s\n" "$*" >&2; }
log_step()   { printf "\033[1;36m[STEP]\033[0m    %s\n" "$*"; }
log_ok()     { printf "\033[1;32m[OK]\033[0m      %s\n" "$*"; }
log_dry()    { printf "\033[1;34m[DRY-RUN]\033[0m %s\n" "$*"; }

# ── DRY-RUN WRAPPER ───────────────────────────────────────────────────────────
# Every filesystem-mutating call goes through run() so dry-run is guaranteed.
run() {
    if [[ "$DRY_RUN" == "true" ]]; then
        log_dry "Would run: $*"
        return 0
    fi
    "$@"
}

# ── ROLLBACK TRAP ─────────────────────────────────────────────────────────────
# Akasha Directive 3: The Iron FINALLY block.
# If the installer exits non-zero after filesystem mutations have begun,
# remove the partially-installed tree and symlink to leave the host pristine.
#
# D-18 FIX: Rollback must NEVER delete $SOURCE_DIR. When a user runs this
# installer from inside an already-installed tree (e.g. `cd /opt/4ndr0service
# && git pull && sudo ./install.sh`), SOURCE_DIR == INSTALL_LOCATION. The
# "same directory, skip sync" branch still armed _ROLLBACK_NEEDED=true, and
# several later steps are NOT failure-guarded (the jq/pacman dependency gate,
# the systemd installer invocation, the symlink `ln -s`). Any one of those
# failing under set -e fired this trap and ran `sudo rm -rf` on the user's own
# source checkout — a directory that was never created by this run and that
# this run has no right to destroy. The D-10 safe-prefix check does not catch
# this because $SOURCE_DIR legitimately lives under /opt or /home and passes
# that check fine; D-10 defends against a different threat (TOCTOU symlink
# redirection to an unrelated system path), not against self-destruction.
# This guard is independent of, and sits in front of, the D-10 check below.
_rollback() {
    local exit_code=$?
    [[ "$DRY_RUN" == "true" ]] && return 0
    if [[ "$_ROLLBACK_NEEDED" == "true" && $exit_code -ne 0 ]]; then
        log_error "Install aborted (exit $exit_code). Rolling back..."
        [[ -L "$SYMLINK_PATH" || -e "$SYMLINK_PATH" ]] && sudo rm -f "$SYMLINK_PATH" 2>/dev/null || true
        if [[ -n "$_INSTALL_LOCATION" && -d "$_INSTALL_LOCATION" ]]; then
            # D-18 FIX: Never remove the directory we were sourced/run from.
            if [[ "$_INSTALL_LOCATION" == "$SOURCE_DIR" ]]; then
                log_warn "Rollback REFUSED: install location equals source directory ($SOURCE_DIR)."
                log_warn "Nothing was created by this run at that path, so nothing will be removed."
                trap - EXIT
                exit "$exit_code"
            fi
            # D-10 FIX: Constrain rollback rm -rf to known-safe path prefixes.
            # Prevents a TOCTOU symlink attack from redirecting the removal to
            # an arbitrary path (e.g., /etc, /usr) between normalize_path()
            # and the rollback trap firing.
            case "$_INSTALL_LOCATION" in
                /opt/*|/home/*|/usr/local/*|/tmp/*)
                    sudo rm -rf "$_INSTALL_LOCATION" 2>/dev/null || true
                    log_warn "Removed partial installation at $_INSTALL_LOCATION"
                    ;;
                *)
                    log_error "Rollback REFUSED: '$_INSTALL_LOCATION' is outside safe prefixes (/opt, /home, /usr/local, /tmp)."
                    log_error "Remove manually: sudo rm -rf '$_INSTALL_LOCATION'"
                    ;;
            esac
        fi
    fi
}
trap '_rollback' EXIT

# ── PATH NORMALISATION ────────────────────────────────────────────────────────
normalize_path() {
    local p="$1"
    [[ "$p" == "~"* ]] && p="${HOME}${p#~}"
    [[ "$p" != /* ]]   && p="$(pwd -P)/$p"
    p="$(readlink -f "$p" 2>/dev/null || printf '%s' "$p")"
    printf '%s' "${p%/}"
}

# ── USAGE ─────────────────────────────────────────────────────────────────────
usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Options:
  -n, --dry-run       Simulate all actions; no filesystem changes made.
  -u, --uninstall     Full teardown: remove install dir, symlink, and lock files.
  --skip-systemd      Skip systemd unit deployment and activation.
  -h, --help          Show this help.

Examples:
  sudo $(basename "$0")               # Standard install to /opt/4ndr0service
  sudo $(basename "$0") -n            # Dry-run simulation
  sudo $(basename "$0") -u            # Uninstall
EOF
}

# ── ARGUMENT PARSING ──────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
    case "$1" in
        -n|--dry-run)      DRY_RUN=true;      shift ;;
        -u|--uninstall)    UNINSTALL=true;     shift ;;
        --skip-systemd)    SKIP_SYSTEMD=true;  shift ;;
        -h|--help)         usage; exit 0 ;;
        *)                 log_error "Unknown option: $1"; usage; exit 1 ;;
    esac
done

# ── UNINSTALL ─────────────────────────────────────────────────────────────────
if [[ "$UNINSTALL" == "true" ]]; then
    log_step "Initiating Scorch Protocol..."
    [[ -L "$SYMLINK_PATH" || -e "$SYMLINK_PATH" ]] && run sudo rm -f "$SYMLINK_PATH"
    [[ -d "$DEFAULT_INSTALL_LOCATION" ]]            && run sudo rm -rf "$DEFAULT_INSTALL_LOCATION"
    run sudo rm -f /tmp/4ndr0service_*.lock
    # Disable and remove deployed systemd units if present
    local_systemd="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    for unit in env_maintenance.service env_maintenance.timer; do
        if [[ -f "$local_systemd/$unit" ]]; then
            run systemctl --user disable --now "${unit%.service}" 2>/dev/null || true
            run rm -f "$local_systemd/$unit"
        fi
    done
    run systemctl --user daemon-reload 2>/dev/null || true
    log_ok "Teardown complete. Zero traces remain."
    exit 0
fi

# ── INSTALL LOCATION PROMPT ───────────────────────────────────────────────────
if [[ "$DRY_RUN" == "false" ]]; then
    printf "\033[1;36m[PROMPT]\033[0m Install location [default: %s]: " "$DEFAULT_INSTALL_LOCATION"
    read -r _USER_INPUT
else
    _USER_INPUT=""
fi
INSTALL_LOCATION="$(normalize_path "${_USER_INPUT:-$DEFAULT_INSTALL_LOCATION}")"
_INSTALL_LOCATION="$INSTALL_LOCATION"   # captured for rollback trap

log_step "Source:  $SOURCE_DIR"
log_step "Target:  $INSTALL_LOCATION"
[[ "$DRY_RUN" == "true" ]] && log_info "DRY-RUN mode active — no changes will be made."

# ── TREE MIGRATION (BACKWARDS COMPATIBILITY) ─────────────────────────────────
# If an older installation exists with the test/src/ layout, migrate it before
# rsync overwrites with the new canonical layout. This prevents stale files
# under test/src/ from persisting alongside the new test/ flat layout.
_migrate_old_tree() {
    local dest="$1"
    local old_src_dir="$dest/test/src"
    local old_verify="$old_src_dir/verify_environment.sh"
    local old_install="$old_src_dir/install_env_maintenance.sh"
    local new_test_dir="$dest/test"

    if [[ -d "$old_src_dir" ]]; then
        log_step "Detected legacy test/src/ layout — migrating to flat test/ layout..."

        if [[ -f "$old_verify" && ! -f "$new_test_dir/verify_environment.sh" ]]; then
            run sudo mv "$old_verify" "$new_test_dir/verify_environment.sh"
            log_info "Migrated: test/src/verify_environment.sh → test/verify_environment.sh"
        fi

        if [[ -f "$old_install" ]]; then
            run sudo rm -f "$old_install"
            # install_env_maintenance.sh moved to systemd/ — remove the old copy
            log_info "Removed stale: test/src/install_env_maintenance.sh (now at systemd/)"
        fi

        if grep -q . < <(run sudo find "$old_src_dir" -mindepth 1 -maxdepth 1 2>/dev/null); then
            log_warn "test/src/ still contains files after migration; leaving in place."
        else
            # Remove src/ dir if now empty
            run sudo rmdir "$old_src_dir" 2>/dev/null || true
            log_info "Removed empty directory: test/src/"
        fi
    fi

    local bats_dir="$dest/test/bats"
    # Remove test/bats/ if empty (it was never populated)
    if [[ -d "$bats_dir" ]]; then
        if ! grep -q . < <(find "$bats_dir" -mindepth 1 -maxdepth 1 2>/dev/null); then
            run sudo rmdir "$bats_dir" 2>/dev/null || true
            log_info "Removed empty directory: test/bats/"
        fi
    fi
}

# ── FILE SYNCHRONISATION ──────────────────────────────────────────────────────
if [[ "$SOURCE_DIR" != "$INSTALL_LOCATION" ]]; then
    log_step "Synchronising source tree to $INSTALL_LOCATION..."

    # Ensure parent and target directories exist
    PARENT_DIR="$(dirname "$INSTALL_LOCATION")"
    [[ -d "$PARENT_DIR" ]] || run sudo mkdir -p "$PARENT_DIR"
    [[ -d "$INSTALL_LOCATION" ]] || run sudo mkdir -p "$INSTALL_LOCATION"

    if [[ -d "$INSTALL_LOCATION" && "$DRY_RUN" == "false" ]]; then
        # Migrate any legacy layout BEFORE rsync so --delete doesn't remove
        # files that are still in the process of being moved.
        _migrate_old_tree "$INSTALL_LOCATION"
    fi

    _ROLLBACK_NEEDED=true   # filesystem mutations begin here

    if command -v rsync &>/dev/null; then
        run sudo rsync -av --delete --progress \
            --exclude '.git/' \
            --exclude '__pycache__/' \
            --exclude '*.bak' \
            --exclude '.gemini/' \
            --exclude '.github/' \
            "${SOURCE_DIR}/" "${INSTALL_LOCATION}/"
    else
        log_warn "rsync not found — falling back to cp (mirror via wipe-then-copy)."
        if [[ "$DRY_RUN" == "false" ]]; then
            sudo find "$INSTALL_LOCATION" -mindepth 1 -delete
        fi
        run sudo cp -r "${SOURCE_DIR}/"* "${INSTALL_LOCATION}/"
    fi
else
    log_info "Source and target are the same directory. Skipping file sync."
    # Still run migration if target already exists with old layout
    [[ "$DRY_RUN" == "false" ]] && _migrate_old_tree "$INSTALL_LOCATION"
    _ROLLBACK_NEEDED=true
fi

# ── PERMISSIONS ───────────────────────────────────────────────────────────────
log_step "Setting execute permissions on all .sh payloads..."
run sudo find "$INSTALL_LOCATION" -type f -name "*.sh" -exec chmod +x {} +

# ── INVOCATION SYMLINK ────────────────────────────────────────────────────────
log_step "Establishing invocation symlink: $SYMLINK_PATH → $INSTALL_LOCATION/main.sh"
[[ -d "$BIN_DIR" ]] || run sudo mkdir -p "$BIN_DIR"
[[ -L "$SYMLINK_PATH" || -e "$SYMLINK_PATH" ]] && run sudo rm -f "$SYMLINK_PATH"
# D-18 FIX: This was unguarded. A failure here (e.g. a stale symlink the
# preceding rm -f silently couldn't remove) propagated under set -e straight
# into the rollback trap. Failing to (re)create the convenience symlink is
# recoverable — log it and continue rather than aborting the whole install.
run sudo ln -s "$INSTALL_LOCATION/main.sh" "$SYMLINK_PATH" \
    || log_warn "Failed to create symlink $SYMLINK_PATH — invoke via $INSTALL_LOCATION/main.sh directly."

# ── DEPENDENCY GATE ───────────────────────────────────────────────────────────
log_step "Verifying runtime dependencies..."
if ! command -v jq &>/dev/null; then
    log_warn "jq not found — required for JSON config parsing."
    if command -v pacman &>/dev/null; then
        # D-18 FIX: This was unguarded. pacman can legitimately fail (no
        # network, db lock held, mirror unavailable) and that failure must
        # not abort an otherwise-successful install of the suite itself.
        run sudo pacman -S --noconfirm --needed jq \
            || log_warn "Automatic jq install failed — install it manually before using the suite."
    else
        log_error "Install jq manually before using the suite."
    fi
else
    log_ok "jq: $(jq --version)"
fi

# ── SYSTEMD DEPLOYMENT ────────────────────────────────────────────────────────
# Deploy and activate the environment maintenance timer for the CURRENT user.
# Skipped if --skip-systemd is passed or if systemd user session is unavailable.
if [[ "$SKIP_SYSTEMD" == "false" ]]; then
    log_step "Deploying systemd maintenance units..."
    _systemd_installer="$INSTALL_LOCATION/systemd/install_env_maintenance.sh"

    if [[ -x "$_systemd_installer" ]]; then
        if systemctl --user status &>/dev/null 2>&1 || systemctl --user list-units &>/dev/null 2>&1; then
            if [[ "$DRY_RUN" == "false" ]]; then
                if [[ "${SUDO_USER:-}" != "" ]]; then
                    # Run as the current (non-root) user; install.sh may be run with sudo
                    # but systemd --user must run as the actual user.
                    # D-18 FIX: This was unguarded. A failure inside the systemd
                    # installer (e.g. common.sh's mutex lock-wait timing out) must
                    # not abort the whole install — the suite itself is already
                    # correctly deployed by this point; only the maintenance timer
                    # activation is at stake, and that is independently retryable.
                    sudo -u "$SUDO_USER" bash "$_systemd_installer" \
                        || log_warn "systemd maintenance timer activation failed — run $_systemd_installer manually later."
                else
                    bash "$_systemd_installer" \
                        || log_warn "systemd maintenance timer activation failed — run $_systemd_installer manually later."
                fi
            else
                log_dry "Would run: bash $_systemd_installer"
            fi
        else
            log_warn "Systemd user session not available. Run '$_systemd_installer' manually after login."
        fi
    else
        log_warn "systemd/install_env_maintenance.sh not found or not executable at $_systemd_installer"
        log_warn "Run it manually to activate the maintenance timer."
    fi
else
    log_info "Skipping systemd deployment (--skip-systemd)."
fi

# ── INITIAL VERIFICATION ─────────────────────────────────────────────────────
log_step "Running post-install verification (--report)..."
if [[ "$DRY_RUN" == "false" ]]; then
    if [[ -n "${SUDO_USER:-}" ]]; then
        # Run report as the invoking user so paths and env vars evaluate correctly
        sudo -u "$SUDO_USER" "$INSTALL_LOCATION/main.sh" --report || log_warn "--report returned non-zero; review output above."
    else
        "$INSTALL_LOCATION/main.sh" --report || log_warn "--report returned non-zero; review output above."
    fi
else
    _dry_user="${SUDO_USER:-${USER:-$(id -un 2>/dev/null || printf 'unknown')}}"
    log_dry "Would run: sudo -u ${_dry_user} $INSTALL_LOCATION/main.sh --report"
fi

# ── DONE ──────────────────────────────────────────────────────────────────────
_ROLLBACK_NEEDED=false   # disarm the rollback trap — install succeeded
log_ok "Deployment complete. 4ndr0service is installed at $INSTALL_LOCATION"
[[ "$DRY_RUN" == "false" ]] && log_info "Invoke with: 4ndr0service  (ensure $BIN_DIR is in PATH)"
