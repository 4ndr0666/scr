#!/usr/bin/env bash
# File: plugins/scr_alias_gen.sh
# Description: The Tool Indexer — Maps SCR executables to collision-safe Zsh aliases.
# - Eliminates PATH-bloat by using single-quoted absolute path aliasing.
# - Isolates in-SCR PATH self-collisions from external system/user binaries.
# - Filters non-CLI artifacts (.hook, PKGBUILD*, configs, docs) and unsafe names.
# - Emits `unalias` lines for evicted stale entries and clear scan telemetry.

set -euo pipefail
IFS=$'\n\t'

if [[ "${BASH_SOURCE[0]}" != "$0" && -n "${PKG_PATH:-}" && -f "${PKG_PATH}/common.sh" ]]; then
    :
else
    _4NDR0_SELF_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]:-$0}")")" && pwd -P)"
    _4NDR0_FOUND=""
    for _4NDR0_CAND in "$_4NDR0_SELF_DIR" "$(dirname "$_4NDR0_SELF_DIR")" "$(dirname "$(dirname "$_4NDR0_SELF_DIR")")"; do
        [[ -f "${_4NDR0_CAND}/common.sh" ]] || continue
        _4NDR0_MARKED=0
        while IFS= read -r _4NDR0_LINE; do
            if [[ "${_4NDR0_LINE}" == *4ndr0service* ]]; then
                _4NDR0_MARKED=1
                break
            fi
        done 2>/dev/null < "${_4NDR0_CAND}/common.sh" || true
        [[ "${_4NDR0_MARKED}" == 1 ]] || continue
        _4NDR0_FOUND="${_4NDR0_CAND}"
        break
    done
    if [[ -z "${_4NDR0_FOUND}" ]]; then
        printf '[FATAL] %s: cannot locate the 4ndr0service suite root (common.sh) near %s\n' \
            "${BASH_SOURCE[0]:-$0}" "${_4NDR0_SELF_DIR}" >&2
        exit 1
    fi
    export PKG_PATH="${_4NDR0_FOUND}"
fi
# shellcheck source=/dev/null
source "${PKG_PATH}/common.sh"
unset _4NDR0_SELF_DIR _4NDR0_FOUND _4NDR0_CAND _4NDR0_MARKED _4NDR0_LINE

_scr_is_excluded_artifact() {
    local name="$1"
    [[ "$name" == PKGBUILD* || "$name" == build-script-* ]] && return 0
    local lower="${name,,}"
    case "$lower" in
        *.so|*.dll|*.dylib|*.a|*.rlib|*.rmeta|*.d|*.o|*.pyc|*.pyo|*.class|*.wasm|\
        *.hook|*.service|*.timer|*.socket|*.target|*.desktop|*.rules|*.conf|*.cfg|\
        *.ini|*.json|*.toml|*.yaml|*.yml|*.md|*.txt|*.patch|*.diff|*.lock|*.log)
            return 0
            ;;
    esac
    return 1
}

# Return 0 if `tool_name` resolves on PATH to an executable OUTSIDE `canon_root`.
# Executables whose PATH hit resolves inside `canon_root` (e.g. .zshrc adding SCR
# subdirs to PATH or symlinks pointing into SCR_ROOT) are NOT external collisions.
_scr_command_exists_outside_root() {
    local tool_name="$1"
    local canon_root="$2"
    local hit resolved
    while IFS= read -r hit; do
        [[ -z "$hit" ]] && continue
        resolved="$(readlink -f "$hit" 2>/dev/null || printf '%s' "$hit")"
        if [[ "$resolved" == "$canon_root"/* || "$hit" == "$canon_root"/* ]]; then
            continue
        fi
        return 0
    done < <(type -aP -- "$tool_name" 2>/dev/null || true)
    return 1
}

plugin_scr_alias_gen() {
    local scr_root="${SCR_ROOT:-/home/git/clone/4ndr0666/scr}"
    local alias_file="${XDG_CACHE_HOME:-$HOME/.cache}/4ndr0service/tool_aliases.zsh"
    local dirty_flag="${XDG_CACHE_HOME:-$HOME/.cache}/.scr_dirty"
    local force="${FORCE_SCR_ALIAS:-0}"

    if [[ "$force" != "1" && -f "$alias_file" && ! -f "$dirty_flag" ]]; then
        if [[ ! -d "$scr_root" ]]; then
            log_warn "SCR root $scr_root no longer exists. Invalidating stale alias manifest."
            rm -f "$alias_file"
            return 0
        fi
        log_info "SCR alias manifest is current. Skipping regeneration."
        return 0
    fi

    if [[ ! -d "$scr_root" ]]; then
        log_warn "SCR repository not found at $scr_root. Skipping alias generation."
        return 0
    fi

    local canon_root
    canon_root="$(readlink -f "$scr_root" 2>/dev/null || printf '%s' "$scr_root")"
    canon_root="${canon_root%/}"

    log_info "Scanning SCR_ROOT ($canon_root) for collision-safe Zsh aliases..."
    ensure_dir "$(dirname "$alias_file")"

    # Capture previously indexed alias names so evicted/stale ones emit unalias
    local -A prev_aliases=()
    if [[ -f "$alias_file" ]]; then
        local line aname
        while IFS= read -r line; do
            if [[ "$line" =~ ^alias[[:space:]]+([A-Za-z0-9._+-]+)= ]]; then
                aname="${BASH_REMATCH[1]}"
                prev_aliases["$aname"]=1
            fi
        done < "$alias_file"
    fi

    local -A seen_aliases=()
    local -a emitted_lines=()
    local found_exec=0
    local count=0
    local skipped_ext_path=0
    local skipped_artifact_or_name=0
    local tool_path tool_name escaped_path

    while IFS= read -r tool_path; do
        [[ -z "$tool_path" ]] && continue
        found_exec=$((found_exec + 1))
        tool_name="$(basename "$tool_path")"

        # Allowlist shell-safe custom tool names containing - or _
        if [[ ! "$tool_name" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] \
            || [[ "$tool_name" != *[-_]* ]] \
            || _scr_is_excluded_artifact "$tool_name"; then
            skipped_artifact_or_name=$((skipped_artifact_or_name + 1))
            continue
        fi

        # Skip only when an executable with the same name exists OUTSIDE SCR_ROOT
        if _scr_command_exists_outside_root "$tool_name" "$canon_root"; then
            skipped_ext_path=$((skipped_ext_path + 1))
            continue
        fi

        # First-seen wins deterministically (sorted input)
        if [[ -n "${seen_aliases[$tool_name]:-}" ]]; then
            continue
        fi
        seen_aliases["$tool_name"]=1
        escaped_path="${tool_path//\'/\'\\\'\'}"
        emitted_lines+=("alias ${tool_name}='${escaped_path}'")
        count=$((count + 1))
    done < <(find "$canon_root" \( -type d \( -name '.git' -o -name 'target' -o -name 'node_modules' -o -name 'dist' -o -name 'build' -o -name '__pycache__' -o -name 'venv' -o -name '.venv' -o -name 'vendor' -o -name 'pkg' -o -name 'out' -o -name 'coverage' -o -name 'tmp' \) -prune \) -o \( -type f -executable -print \) 2>/dev/null | sort)

    local -a evicted=()
    local old_name
    for old_name in "${!prev_aliases[@]}"; do
        if [[ -z "${seen_aliases[$old_name]:-}" ]]; then
            evicted+=("$old_name")
        fi
    done

    local tmp_file
    tmp_file="$(mktemp "$(dirname "$alias_file")/.tool_aliases.XXXXXX")"
    {
        printf '# 4ndr0666OS: Dynamic SCR Tool Manifest\n'
        printf '# Generated: %s\n' "$(date +'%Y-%m-%d %H:%M:%S')"
        printf '# Source:    %s\n' "$canon_root"
        printf '# Safety:    single-quoted, shell-safe custom names (-/_), external-PATH isolated.\n\n'
        if (( ${#evicted[@]} > 0 )); then
            printf '# Self-healed stale/shadowing aliases evicted during regeneration:\n'
            local stale
            for stale in "${evicted[@]}"; do
                printf 'unalias %s 2>/dev/null || true\n' "$stale"
            done
            printf '\n'
        fi
        if (( count > 0 )); then
            printf '%s\n' "${emitted_lines[@]}"
        fi
    } > "$tmp_file"
    mv -f "$tmp_file" "$alias_file"
    rm -f "$dirty_flag"

    log_info "SCR scan summary: $found_exec executable(s) found -> $count indexed, $skipped_ext_path external PATH shadow(s), $skipped_artifact_or_name non-custom/artifact skipped."
    if (( count > 0 )); then
        log_success "Indexed $count SCR Zsh alias(es) into $alias_file (evicted ${#evicted[@]} stale)."
    else
        log_warn "Indexed 0 SCR Zsh alias(es) from $canon_root (evicted ${#evicted[@]} stale). Verify SCR_ROOT or executable permissions."
    fi
}

PLUGIN_REGISTER="plugin_scr_alias_gen"
export PLUGIN_REGISTER

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    if [[ "${1:-}" == "--force" ]]; then
        FORCE_SCR_ALIAS=1
    fi
    plugin_scr_alias_gen
fi
