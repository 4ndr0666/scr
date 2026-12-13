#!/usr/bin/env bash
# File: test/suckless_v16_runtime.sh
# Red/Green TDD regression gate for 4ndr0service v1.6.0 (@4ndr0neering-suckless)
set -euo pipefail
IFS=$'\n\t'

TEST_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd -P)"
SUITE_ROOT="$(dirname "$TEST_DIR")"
REPO_ROOT="$(git -C "$SUITE_ROOT" rev-parse --show-toplevel)"

pass=0
fail=0
assert_ok() {
    local label="$1"
    shift
    if "$@"; then
        printf '[PASS] %s\n' "$label"
        pass=$((pass + 1))
    else
        printf '[FAIL] %s\n' "$label" >&2
        fail=$((fail + 1))
    fi
}

TD="$(mktemp -d)"
trap 'rm -rf "$TD"' EXIT

# 1. scr_alias_gen: single-quoted output, injection guard, PATH self-collision isolation, artifact filter, unalias eviction
test_scr_alias_gen() {
    local sb="$TD/t1"
    mkdir -p "$sb/scr/tools" "$sb/extbin" "$sb/.cache/4ndr0service" "$sb/.config/4ndr0service" "$sb/.local/share" "$sb/.local/state" "$sb/.local/bin"

    # Valid tool whose dir is ALREADY on PATH (must still be indexed!)
    printf '#!/bin/sh\necho ok\n' > "$sb/scr/tools/my_custom-tool"
    chmod +x "$sb/scr/tools/my_custom-tool"

    # External binary outside SCR_ROOT (must be skipped!)
    printf '#!/bin/sh\necho scr\n' > "$sb/scr/tools/ext_shadow-bin"
    chmod +x "$sb/scr/tools/ext_shadow-bin"
    printf '#!/bin/sh\necho ext\n' > "$sb/extbin/ext_shadow-bin"
    chmod +x "$sb/extbin/ext_shadow-bin"

    # Non-CLI artifacts with +x bit (must be skipped!)
    printf '[Trigger]\n' > "$sb/scr/tools/90-dracut-install.hook"
    chmod +x "$sb/scr/tools/90-dracut-install.hook"
    printf 'pkgname=x\n' > "$sb/scr/tools/PKGBUILD_4-1-25"
    chmod +x "$sb/scr/tools/PKGBUILD_4-1-25"

    # Shell-injection filename (must be rejected!)
    printf '#!/bin/sh\n' > "$sb/scr/tools/evil_a;id"
    chmod +x "$sb/scr/tools/evil_a;id"

    # Seed stale alias to test unalias eviction
    printf "alias old_stale_tool='/nonexistent/old_stale_tool'\n" > "$sb/.cache/4ndr0service/tool_aliases.zsh"
    touch "$sb/.cache/.scr_dirty"

    env -u BASH_ENV \
        HOME="$sb" \
        XDG_CONFIG_HOME="$sb/.config" \
        XDG_DATA_HOME="$sb/.local/share" \
        XDG_STATE_HOME="$sb/.local/state" \
        XDG_CACHE_HOME="$sb/.cache" \
        XDG_BIN_HOME="$sb/.local/bin" \
        SCR_ROOT="$sb/scr" \
        PKG_PATH="$SUITE_ROOT" \
        PATH="$sb/scr/tools:$sb/extbin:$PATH" \
        bash -c 'source "$PKG_PATH/plugins/scr_alias_gen.sh" && plugin_scr_alias_gen' >/dev/null 2>&1

    local manifest="$sb/.cache/4ndr0service/tool_aliases.zsh"
    [[ -f "$manifest" ]] || return 1
    grep -Fq "alias my_custom-tool='$sb/scr/tools/my_custom-tool'" "$manifest" || return 1
    grep -Fq "unalias old_stale_tool 2>/dev/null || true" "$manifest" || return 1
    ! grep -Fq "ext_shadow-bin" "$manifest" || return 1
    ! grep -Fq "90-dracut-install.hook" "$manifest" || return 1
    ! grep -Fq "PKGBUILD_4-1-25" "$manifest" || return 1
    ! grep -Fq "evil_a;id" "$manifest" || return 1
}

# 2. install.sh: no global auditctl -D wipe; SUDO_USER systemctl --user helper
test_install_sh_hardening() {
    ! grep -q 'auditctl -D' "$SUITE_ROOT/install.sh" || return 1
    grep -q 'auditctl -W' "$SUITE_ROOT/install.sh" || return 1
    grep -q 'XDG_RUNTIME_DIR' "$SUITE_ROOT/install.sh" || return 1
}

# 3. final_audit.sh: idempotent on augenrules "Rule exists" when all 3 watches active
test_final_audit_rule_exists() {
    local sb="$TD/t3"
    mkdir -p "$sb/bin" "$sb/etc/audit/rules.d" "$sb/.config/4ndr0service" "$sb/.local/share" "$sb/.cache/4ndr0service" "$sb/.local/state" "$sb/.local/bin"
    cat > "$sb/bin/sudo" << 'EOF'
#!/usr/bin/env bash
"$@"
EOF
    cat > "$sb/bin/augenrules" << 'EOF'
#!/usr/bin/env bash
echo "Rule exists" >&2
exit 1
EOF
    cat > "$sb/bin/auditctl" << 'EOF'
#!/usr/bin/env bash
if [[ "${1:-}" == "-l" ]]; then
    echo "-w /tmp/a -p rwxa -k config_watch"
    echo "-w /tmp/b -p rwxa -k data_watch"
    echo "-w /tmp/c -p rwxa -k cache_watch"
    exit 0
fi
exit 0
EOF
    chmod +x "$sb/bin/sudo" "$sb/bin/augenrules" "$sb/bin/auditctl"

    env -u BASH_ENV \
        HOME="$sb" \
        XDG_CONFIG_HOME="$sb/.config" \
        XDG_DATA_HOME="$sb/.local/share" \
        XDG_STATE_HOME="$sb/.local/state" \
        XDG_CACHE_HOME="$sb/.cache" \
        XDG_BIN_HOME="$sb/.local/bin" \
        PKG_PATH="$SUITE_ROOT" \
        PATH="$sb/bin:$PATH" \
        bash -c 'source "$PKG_PATH/test/final_audit.sh"; _AUDITD_RULES_FILE="'"$sb"'/etc/audit/rules.d/4ndr0service.rules"; provision_auditd_rules' >/dev/null 2>&1
}

# 4. optimize_nvm.sh: strict TLS curl + tag validation
test_nvm_strict_curl() {
    grep -q -- "--proto '=https' --tlsv1.2" "$SUITE_ROOT/service/optimize_nvm.sh" || return 1
    grep -Eq '\^v\[0-9\]' "$SUITE_ROOT/service/optimize_nvm.sh" || return 1
}

# 5. optimize_electron.sh: loads NVM first even if system npm exists on PATH
test_electron_nvm_first() {
    local sb="$TD/t5"
    mkdir -p "$sb/bin" "$sb/.local/share/nvm" "$sb/.config/4ndr0service" "$sb/.cache/4ndr0service" "$sb/.local/state" "$sb/.local/bin"
    printf '{"electron_tools":[]}\n' > "$sb/.config/4ndr0service/config.json"
    printf 'echo NVM_SOURCED > "%s/nvm_was_sourced"\n' "$sb" > "$sb/.local/share/nvm/nvm.sh"
    cat > "$sb/bin/npm" << 'EOF'
#!/usr/bin/env bash
exit 0
EOF
    chmod +x "$sb/bin/npm"

    env -u BASH_ENV \
        HOME="$sb" \
        XDG_CONFIG_HOME="$sb/.config" \
        XDG_DATA_HOME="$sb/.local/share" \
        XDG_STATE_HOME="$sb/.local/state" \
        XDG_CACHE_HOME="$sb/.cache" \
        XDG_BIN_HOME="$sb/.local/bin" \
        PKG_PATH="$SUITE_ROOT" \
        PATH="$sb/bin:$PATH" \
        bash -c 'source "$PKG_PATH/service/optimize_electron.sh" && optimize_electron_service' >/dev/null 2>&1
    [[ -f "$sb/nvm_was_sourced" ]]
}

# 6. optimize_go.sh / optimize_ruby.sh: empty JSON arrays do not invoke empty tool name
test_empty_tool_arrays() {
    ! grep -q 'mapfile -t g_tools <<<' "$SUITE_ROOT/service/optimize_go.sh" || return 1
    ! grep -q 'mapfile -t r_gems <<<' "$SUITE_ROOT/service/optimize_ruby.sh" || return 1
    ! grep -q 'mapfile -t e_tools <<<' "$SUITE_ROOT/service/optimize_electron.sh" || return 1
}

# 7. optimize_python.sh: no hard exit 1, uses install_sys_pkg, no duplicate clean_pip_ghosts
test_python_dedup_and_resilience() {
    ! grep -q 'install_pyenv || exit 1' "$SUITE_ROOT/service/optimize_python.sh" || return 1
    ! grep -q '^clean_pip_ghosts()' "$SUITE_ROOT/service/optimize_python.sh" || return 1
    grep -q 'install_sys_pkg "python-pipx"' "$SUITE_ROOT/service/optimize_python.sh" || return 1
}

# 8. optimize_venv.sh: validates bpkg against path traversal
test_venv_bpkg_allowlist() {
    grep -q '\[A-Za-z0-9._-\]' "$SUITE_ROOT/service/optimize_venv.sh" || return 1
}

# 9. prunesys: uses XDG CARGO_HOME/GOPATH and -xdev -prune for __pycache__
test_prunesys_xdg_and_xdev() {
    grep -q 'XDG_DATA_HOME' "$SUITE_ROOT/prunesys" || return 1
    grep -q -- '-xdev' "$SUITE_ROOT/prunesys" || return 1
}

# 10. main.sh: read-only --report does NOT touch .scr_dirty
test_report_no_scr_dirty() {
    local sb="$TD/t10"
    mkdir -p "$sb/.config/4ndr0service" "$sb/.local/share" "$sb/.local/state" "$sb/.cache/4ndr0service" "$sb/.local/bin"
    printf '{"python_version":"3.11.2","required_env":[],"directory_vars":[],"tools":[],"audit_keywords":[]}\n' > "$sb/.config/4ndr0service/config.json"
    env -u BASH_ENV \
        HOME="$sb" \
        XDG_CONFIG_HOME="$sb/.config" \
        XDG_DATA_HOME="$sb/.local/share" \
        XDG_STATE_HOME="$sb/.local/state" \
        XDG_CACHE_HOME="$sb/.cache" \
        XDG_BIN_HOME="$sb/.local/bin" \
        bash "$SUITE_ROOT/main.sh" --report >/dev/null 2>&1 || true
    [[ ! -e "$sb/.cache/.scr_dirty" ]]
}

# 11. ascension.sh --list symlink health + shared view/common_view.sh + 4ndr0service-rs removed
test_suckless_enhancements_and_rs_removal() {
    [[ ! -f "$REPO_ROOT/4ndr0tools/4ndr0service-rs/Cargo.toml" ]] || return 1
    if [[ -d "$REPO_ROOT/.git" ]] && command -v git >/dev/null 2>&1; then
        [[ -z "$(git -C "$REPO_ROOT" ls-files 4ndr0tools/4ndr0service-rs)" ]] || return 1
    fi
    [[ -f "$SUITE_ROOT/view/common_view.sh" ]] || return 1
    grep -q 'common_view.sh' "$SUITE_ROOT/view/cli.sh" || return 1
    grep -q 'common_view.sh' "$SUITE_ROOT/view/dialog.sh" || return 1
    grep -q 'Rebuild SCR Zsh Aliases' "$SUITE_ROOT/view/cli.sh" || return 1
    grep -q 'System Cache Prune' "$SUITE_ROOT/view/cli.sh" || return 1
    grep -q '\[linked\]' "$SUITE_ROOT/ascension.sh" || return 1
    grep -q '\[broken-link\]' "$SUITE_ROOT/ascension.sh" || return 1
    ! grep -q '^source-path=' "$REPO_ROOT/.shellcheckrc" || return 1
    ! grep -rnE '# shellcheck source=\.' "$SUITE_ROOT" >/dev/null || return 1
}

assert_ok "scr_alias_gen injection guard, PATH isolation, artifact filter, unalias eviction" test_scr_alias_gen
assert_ok "install.sh targeted auditctl -W and SUDO_USER XDG_RUNTIME_DIR" test_install_sh_hardening
assert_ok "final_audit.sh idempotent on augenrules Rule exists" test_final_audit_rule_exists
assert_ok "optimize_nvm.sh strict TLS curl and tag validation" test_nvm_strict_curl
assert_ok "optimize_electron.sh loads NVM first even with system npm" test_electron_nvm_first
assert_ok "optimize_go/ruby/electron avoid empty-array phantom element" test_empty_tool_arrays
assert_ok "optimize_python.sh deduplicates clean_pip_ghosts and uses install_sys_pkg" test_python_dedup_and_resilience
assert_ok "optimize_venv.sh validates bpkg against path traversal" test_venv_bpkg_allowlist
assert_ok "prunesys uses XDG paths and -xdev -prune" test_prunesys_xdg_and_xdev
assert_ok "main.sh read-only --report never touches .scr_dirty" test_report_no_scr_dirty
assert_ok "4ndr0service-rs removed, common_view.sh shared, hive link status added" test_suckless_enhancements_and_rs_removal

printf 'Suckless v1.6.0 runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
