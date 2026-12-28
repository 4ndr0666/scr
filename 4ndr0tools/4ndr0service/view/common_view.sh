#!/usr/bin/env bash
# File: view/common_view.sh
# Description: Shared view dispatch helpers for view/cli.sh and view/dialog.sh.
# Single canonical owner — eliminates duplicated audit/hive/purge/action wrappers.

set -euo pipefail
IFS=$'\n\t'

if [[ -n "${_4NDR0_COMMON_VIEW_SOURCED:-}" ]]; then
    return 0
fi
_4NDR0_COMMON_VIEW_SOURCED=1

_run_full_audit() {
    local _fa="$PKG_PATH/test/final_audit.sh"
    if [[ -f "$_fa" ]]; then
        # shellcheck source=/dev/null
        source "$_fa"
        run_audit
    else
        log_warn "final_audit.sh not found at $_fa — falling back to run_verification"
        if declare -f run_verification >/dev/null 2>&1; then
            run_verification
        else
            # shellcheck source=/dev/null
            source "$PKG_PATH/test/verify_environment.sh"
            run_verification
        fi
    fi
    if [[ "${FIX_MODE:-false}" == "true" && -n "${XDG_CACHE_HOME:-}" ]]; then
        mkdir -p -- "$XDG_CACHE_HOME" 2>/dev/null || true
        touch "${XDG_CACHE_HOME}/.scr_dirty" 2>/dev/null || true
    fi
}

_ensure_asc_loaded() {
    if ! declare -f run_sync >/dev/null 2>&1; then
        local _asc="$PKG_PATH/ascension.sh"
        if [[ -f "$_asc" ]]; then
            # shellcheck source=/dev/null
            source "$_asc"
        else
            log_warn "ascension.sh not found at $_asc"
            return 1
        fi
    fi
}

_ensure_purge_loaded() {
    if ! declare -f run_purge >/dev/null 2>&1; then
        local _purge="$PKG_PATH/purge_matrix.sh"
        if [[ -f "$_purge" ]]; then
            # shellcheck source=/dev/null
            source "$_purge"
        else
            log_warn "purge_matrix.sh not found at $_purge"
            return 1
        fi
    fi
}

_run_prunesys() {
    local _prune_bin="$PKG_PATH/prunesys"
    if [[ -x "$_prune_bin" ]]; then
        PKG_PATH="$PKG_PATH" "$_prune_bin"
    elif [[ -f "$_prune_bin" ]]; then
        PKG_PATH="$PKG_PATH" bash "$_prune_bin"
    else
        log_warn "prunesys not found at $_prune_bin"
        return 1
    fi
}

_run_scr_alias_rebuild() {
    local _plugin="$PKG_PATH/plugins/scr_alias_gen.sh"
    if [[ -f "$_plugin" ]]; then
        # shellcheck source=/dev/null
        source "$_plugin"
        FORCE_SCR_ALIAS=1 plugin_scr_alias_gen
    else
        log_warn "scr_alias_gen.sh not found at $_plugin"
        return 1
    fi
}

_run_menu_action() {
    local label="$1"
    shift
    local rc=0
    "$@" || rc=$?
    if (( rc != 0 )); then
        log_error "Menu action '$label' failed (rc=$rc) — returning to menu."
    fi
    return 0
}
