#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'
# ── SUITE DIR RESOLUTION (GAP-F FIX) ──────────────────────────────────────────
# Dual-layout: honor GUP_REPO_ROOT when it targets the legacy 4ndr0tools/
# layout (the original dotfiles repo), else self-resolve — this file lives at
# <suite>/test/, so the suite root is one dirname up. The proofs now run from
# both repository layouts with no CI env hints and no git dependency.
_TEST_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd -P)"
if [[ -n "${GUP_REPO_ROOT:-}" && -f "$GUP_REPO_ROOT/4ndr0tools/4ndr0service/common.sh" ]]; then
    SUITE_DIR="$GUP_REPO_ROOT/4ndr0tools/4ndr0service"
else
    SUITE_DIR="$(dirname -- "$_TEST_DIR")"
fi
SVC="$SUITE_DIR"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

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

# ── Case 1: Existing proof — NVM prerequisite failure propagates ─────────────
mkdir -p "$TMP/c1/service/service" "$TMP/c1/home/.local/share/nvm"
cat >"$TMP/c1/service/common.sh" <<'EOF'
log_info() { :; }
log_success() { :; }
log_warn() { :; }
log_error() { :; }
handle_error() { return "${1:-1}"; }
ensure_dir() { mkdir -p "$1"; }
run_bounded() { shift 2; "$@"; }
CONFIG_FILE=/dev/null
EOF
cat >"$TMP/c1/service/service/optimize_nvm.sh" <<'EOF'
optimize_nvm_service() { return 73; }
EOF
sed '/^if \[\[ "\${BASH_SOURCE\[0\]}" == "\$0" \]\]; then/,$d' "$SVC/service/optimize_node.sh" >"$TMP/c1/service/service/optimize_node.sh"
set +e
(
    export PKG_PATH="$TMP/c1/service"
    # shellcheck source=/dev/null
    source "$TMP/c1/service/service/optimize_node.sh"
    optimize_node_service >/dev/null 2>&1
)
rc=$?
set -e
if [[ "$rc" -ne 0 ]]; then
    printf '[PASS] NVM prerequisite failure propagates: rc=%s\n' "$rc"
    pass=$((pass + 1))
else
    printf '[FAIL] NVM prerequisite failure was suppressed: rc=%s\n' "$rc" >&2
    fail=$((fail + 1))
fi

# ── Case 2 (Ticket 01): check_node_version_drift read-only audit ─────────────
mkdir -p "$TMP/c2/bin" "$TMP/c2/nvm/alias" "$TMP/c2/cfg/4ndr0service"
printf '%s\n' '{"node_version":"22"}' >"$TMP/c2/config.json"
cp "$TMP/c2/config.json" "$TMP/c2/cfg/4ndr0service/config.json"
printf '%s\n' 'v24.1.0' >"$TMP/c2/nvm/alias/default"
cat >"$TMP/c2/bin/node" <<'EOF'
#!/usr/bin/env bash
echo "v24.1.0"
EOF
chmod +x "$TMP/c2/bin/node"
orig_cfg_sha="$(sha256sum "$TMP/c2/config.json" | awk '{print $1}')"
orig_alias="$(cat "$TMP/c2/nvm/alias/default")"
drift_out="$(
    export PATH="$TMP/c2/bin:$PATH"
    export HOME="$TMP/c2/home"
    export XDG_DATA_HOME="$TMP/c2/data"
    export XDG_CONFIG_HOME="$TMP/c2/cfg"
    export XDG_STATE_HOME="$TMP/c2/state"
    export XDG_CACHE_HOME="$TMP/c2/cache"
    export NVM_DIR="$TMP/c2/nvm"
    export CONFIG_FILE="$TMP/c2/config.json"
    mkdir -p "$HOME" "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" "$XDG_STATE_HOME" "$XDG_CACHE_HOME"
    # shellcheck source=/dev/null
    source "$SVC/common.sh"
    declare -f check_node_version_drift >/dev/null 2>&1 || { echo "MISSING_FN"; exit 1; }
    check_node_version_drift 2>&1
)" || drift_rc=$?
drift_rc="${drift_rc:-0}"
new_cfg_sha="$(sha256sum "$TMP/c2/config.json" | awk '{print $1}')"
new_alias="$(cat "$TMP/c2/nvm/alias/default")"
assert_ok "check_node_version_drift exists and warns on drift" \
    bash -c '[[ "$1" -eq 0 && "$2" == *"drift"* && "$2" == *"22"* && "$2" == *"v24.1.0"* ]]' _ "$drift_rc" "$drift_out"
assert_ok "check_node_version_drift is strictly read-only" \
    bash -c '[[ "$1" == "$2" && "$3" == "$4" ]]' _ "$orig_cfg_sha" "$new_cfg_sha" "$orig_alias" "$new_alias"

# ── Case 2b: check_node_version_drift stays quiet on matching pin ────────────
mkdir -p "$TMP/c2/cfg_match/4ndr0service"
printf '%s\n' '{"node_version":"24"}' >"$TMP/c2/cfg_match/4ndr0service/config.json"
match_out="$(
    export PATH="$TMP/c2/bin:$PATH"
    export HOME="$TMP/c2/home"
    export XDG_DATA_HOME="$TMP/c2/data"
    export XDG_CONFIG_HOME="$TMP/c2/cfg_match"
    export XDG_STATE_HOME="$TMP/c2/state"
    export XDG_CACHE_HOME="$TMP/c2/cache"
    export NVM_DIR="$TMP/c2/nvm"
    export CONFIG_FILE="$TMP/c2/config_match.json"
    # shellcheck source=/dev/null
    source "$SVC/common.sh"
    declare -f check_node_version_drift >/dev/null 2>&1 || { echo "MISSING_FN"; exit 1; }
    check_node_version_drift 2>&1
)" || match_rc=$?
match_rc="${match_rc:-0}"
assert_ok "check_node_version_drift emits no drift warning when major matches" \
    bash -c '[[ "$1" -eq 0 && "$2" != *"drift"* && "$2" != *"MISSING_FN"* ]]' _ "$match_rc" "$match_out"

# ── Case 2c: non-interactive PATH (system node) prefers installed NVM default ─
mkdir -p "$TMP/c2c/sysbin" "$TMP/c2c/nvm/alias" "$TMP/c2c/nvm/versions/node/v22.11.0/bin" "$TMP/c2c/cfg/4ndr0service"
printf '%s\n' '{"node_version":"22.11.0"}' >"$TMP/c2c/cfg/4ndr0service/config.json"
printf '%s\n' '22.11.0' >"$TMP/c2c/nvm/alias/default"
cat >"$TMP/c2c/sysbin/node" <<'EOF'
#!/usr/bin/env bash
echo "v26.15.1"
EOF
cat >"$TMP/c2c/nvm/versions/node/v22.11.0/bin/node" <<'EOF'
#!/usr/bin/env bash
echo "v22.11.0"
EOF
chmod +x "$TMP/c2c/sysbin/node" "$TMP/c2c/nvm/versions/node/v22.11.0/bin/node"
noninteractive_out="$(
    export PATH="$TMP/c2c/sysbin:/usr/bin:/bin"
    export HOME="$TMP/c2c/home"
    export XDG_DATA_HOME="$TMP/c2c/data"
    export XDG_CONFIG_HOME="$TMP/c2c/cfg"
    export XDG_STATE_HOME="$TMP/c2c/state"
    export XDG_CACHE_HOME="$TMP/c2c/cache"
    export NVM_DIR="$TMP/c2c/nvm"
    mkdir -p "$HOME" "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" "$XDG_STATE_HOME" "$XDG_CACHE_HOME"
    # shellcheck source=/dev/null
    source "$SVC/common.sh"
    check_node_version_drift 2>&1
)" || noninteractive_rc=$?
noninteractive_rc="${noninteractive_rc:-0}"
assert_ok "check_node_version_drift prefers installed NVM default over system node in non-interactive PATH" \
    bash -c '[[ "$1" -eq 0 && "$2" != *"drift"* ]]' _ "$noninteractive_rc" "$noninteractive_out"

# ── Case 3 (Ticket 02): _ensure_corepack_ready Node 25+ bootstrap ────────────
mkdir -p "$TMP/c3/service/service" "$TMP/c3/bin" "$TMP/c3/log"
cat >"$TMP/c3/service/common.sh" <<'EOF'
log_info() { printf '[INFO] %s\n' "$*"; }
log_success() { printf '[OK] %s\n' "$*"; }
log_warn() { printf '[WARN] %s\n' "$*" >&2; }
log_error() { printf '[ERROR] %s\n' "$*" >&2; }
handle_error() { return "${1:-1}"; }
ensure_dir() { mkdir -p "$1"; }
run_bounded() { shift 2; "$@"; }
CONFIG_FILE=/dev/null
EOF
sed '/^if \[\[ "\${BASH_SOURCE\[0\]}" == "\$0" \]\]; then/,$d' "$SVC/service/optimize_node.sh" >"$TMP/c3/service/service/optimize_node.sh"
cat >"$TMP/c3/bin/node" <<'EOF'
#!/usr/bin/env bash
echo "v25.2.0"
EOF
cat >"$TMP/c3/bin/npm" <<EOF
#!/usr/bin/env bash
printf 'npm %s\n' "\$*" >>"$TMP/c3/log/calls"
if [[ "\$*" == *"install -g corepack@latest"* ]]; then
    cat >"$TMP/c3/bin/corepack" <<'CPEOF'
#!/usr/bin/env bash
printf 'corepack %s\n' "\$*" >>"$TMP/c3/log/calls"
exit 0
CPEOF
    chmod +x "$TMP/c3/bin/corepack"
fi
exit 0
EOF
chmod +x "$TMP/c3/bin/node" "$TMP/c3/bin/npm"
c3_out="$(
    export PKG_PATH="$TMP/c3/service"
    export PATH="$TMP/c3/bin:/usr/bin:/bin"
    # shellcheck source=/dev/null
    source "$TMP/c3/service/service/optimize_node.sh"
    declare -f _ensure_corepack_ready >/dev/null 2>&1 || { echo "MISSING_FN"; exit 1; }
    _ensure_corepack_ready 2>&1
)" || c3_rc=$?
c3_rc="${c3_rc:-0}"
assert_ok "Node 25+ missing corepack bootstraps corepack@latest and enables shims" \
    bash -c '[[ "$1" -eq 0 && "$3" != *"MISSING_FN"* && -f "$2" ]] && grep -q "npm install -g corepack@latest" "$2" && grep -q "corepack enable" "$2"' _ "$c3_rc" "$TMP/c3/log/calls" "$c3_out"

# ── Case 4 (Ticket 02): keyid single-shot recovery + retry ───────────────────
mkdir -p "$TMP/c4/bin" "$TMP/c4/log"
: >"$TMP/c4/log/calls"
cat >"$TMP/c4/bin/npm" <<EOF
#!/usr/bin/env bash
printf 'npm %s\n' "\$*" >>"$TMP/c4/log/calls"
exit 0
EOF
cat >"$TMP/c4/bin/corepack" <<EOF
#!/usr/bin/env bash
printf 'corepack %s\n' "\$*" >>"$TMP/c4/log/calls"
if [[ "\$1" == "prepare" ]]; then
    count_file="$TMP/c4/log/prepare_count"
    n=0
    [[ -f "\$count_file" ]] && n=\$(cat "\$count_file")
    n=\$((n + 1))
    echo "\$n" >"\$count_file"
    if [[ "\$n" -eq 1 ]]; then
        echo "Error: Cannot find matching keyid: {\"signatures\":[{\"keyid\":\"SHA256:old\"}]}" >&2
        exit 1
    fi
fi
exit 0
EOF
chmod +x "$TMP/c4/bin/npm" "$TMP/c4/bin/corepack"
c4_out="$(
    export PKG_PATH="$TMP/c3/service"
    export PATH="$TMP/c4/bin:/usr/bin:/bin"
    # shellcheck source=/dev/null
    source "$TMP/c3/service/service/optimize_node.sh"
    declare -f _activate_corepack_tool >/dev/null 2>&1 || { echo "MISSING_FN"; exit 1; }
    _activate_corepack_tool "yarn@stable" 2>&1
)" || c4_rc=$?
c4_rc="${c4_rc:-0}"
assert_ok "keyid error triggers single-shot corepack@latest upgrade, enable, and retry" \
    bash -c '[[ "$1" -eq 0 && "$3" == *"keyid"* ]] && [[ "$(cat "$2/prepare_count")" -eq 2 ]] && grep -q "npm install -g corepack@latest" "$2/calls" && grep -q "corepack enable" "$2/calls"' _ "$c4_rc" "$TMP/c4/log" "$c4_out"

# ── Case 4b: keyid error printed to STDOUT (clipanion/corepack real behavior)
mkdir -p "$TMP/c4b/bin" "$TMP/c4b/log"
: >"$TMP/c4b/log/calls"
cat >"$TMP/c4b/bin/npm" <<EOF
#!/usr/bin/env bash
printf 'npm %s\n' "\$*" >>"$TMP/c4b/log/calls"
exit 0
EOF
cat >"$TMP/c4b/bin/corepack" <<EOF
#!/usr/bin/env bash
printf 'corepack %s\n' "\$*" >>"$TMP/c4b/log/calls"
if [[ "\$1" == "prepare" ]]; then
    count_file="$TMP/c4b/log/prepare_count"
    n=0
    [[ -f "\$count_file" ]] && n=\$(cat "\$count_file")
    n=\$((n + 1))
    echo "\$n" >"\$count_file"
    if [[ "\$n" -eq 1 ]]; then
        echo "Internal Error: Cannot find matching keyid: {\"signatures\":[{\"keyid\":\"SHA256:stdout\"}]}"
        exit 1
    fi
fi
exit 0
EOF
chmod +x "$TMP/c4b/bin/npm" "$TMP/c4b/bin/corepack"
c4b_out="$(
    export PKG_PATH="$TMP/c3/service"
    export PATH="$TMP/c4b/bin:/usr/bin:/bin"
    # shellcheck source=/dev/null
    source "$TMP/c3/service/service/optimize_node.sh"
    _activate_corepack_tool "pnpm@latest" 2>&1
)" || c4b_rc=$?
c4b_rc="${c4b_rc:-0}"
assert_ok "stdout keyid error triggers single-shot corepack@latest upgrade, enable, and retry" \
    bash -c '[[ "$1" -eq 0 && "$3" == *"keyid"* && "$3" == *"Corepack recovered and activated: pnpm@latest"* ]] && [[ "$(cat "$2/prepare_count")" -eq 2 ]] && grep -q "npm install -g corepack@latest" "$2/calls" && grep -q "corepack enable" "$2/calls"' _ "$c4b_rc" "$TMP/c4b/log" "$c4b_out"

# ── Case 5 (Ticket 02): non-keyid error surfaces stderr <=240 chars, no retry
mkdir -p "$TMP/c5/bin" "$TMP/c5/log"
: >"$TMP/c5/log/calls"
cat >"$TMP/c5/bin/npm" <<EOF
#!/usr/bin/env bash
printf 'npm %s\n' "\$*" >>"$TMP/c5/log/calls"
exit 0
EOF
cat >"$TMP/c5/bin/corepack" <<EOF
#!/usr/bin/env bash
printf 'corepack %s\n' "\$*" >>"$TMP/c5/log/calls"
if [[ "\$1" == "prepare" ]]; then
    printf 'registry offline: %0300d\n' 0 >&2
    exit 1
fi
exit 0
EOF
chmod +x "$TMP/c5/bin/npm" "$TMP/c5/bin/corepack"
c5_out="$(
    export PKG_PATH="$TMP/c3/service"
    export PATH="$TMP/c5/bin:/usr/bin:/bin"
    # shellcheck source=/dev/null
    source "$TMP/c3/service/service/optimize_node.sh"
    declare -f _activate_corepack_tool >/dev/null 2>&1 || { echo "MISSING_FN"; exit 1; }
    _activate_corepack_tool "pnpm@latest" 2>&1
)" || c5_rc=$?
c5_rc="${c5_rc:-0}"
assert_ok "non-keyid error does not retry npm install and surfaces stderr (<=240 chars)" \
    bash -c '[[ "$1" == *"registry offline"* ]] && ! grep -q "npm install -g corepack@latest" "$2/calls"' _ "$c5_out" "$TMP/c5/log"
warn_len="$(printf '%s' "$c5_out" | grep 'registry offline' | head -n1 | wc -c)"
assert_ok "non-keyid surfaced stderr line is bounded" \
    bash -c '[[ "$1" -gt 0 && "$1" -le 360 ]]' _ "$warn_len"

# ── Case 6 (Ticket 03): Electron unsets conflicting NVM prefix env vars ──────
mkdir -p "$TMP/c6/service/service" "$TMP/c6/nvm" "$TMP/c6/cache" "$TMP/c6/bin"
cat >"$TMP/c6/service/common.sh" <<'EOF'
log_info() { :; }
log_success() { :; }
log_warn() { :; }
log_error() { :; }
handle_error() { return "${1:-1}"; }
ensure_dir() { mkdir -p "$1"; }
run_bounded() { shift 2; "$@"; }
CONFIG_FILE=/dev/null
XDG_CACHE_HOME="$TMP/c6/cache"
EOF
cat >"$TMP/c6/nvm/nvm.sh" <<EOF
printf 'PREFIX=%s|NPM_CONFIG_PREFIX=%s|npm_config_prefix=%s|NPM_CONFIG_GLOBALCONFIG=%s\n' \
    "\${PREFIX:-}" "\${NPM_CONFIG_PREFIX:-}" "\${npm_config_prefix:-}" "\${NPM_CONFIG_GLOBALCONFIG:-}" >"$TMP/c6/seen_env"
EOF
cat >"$TMP/c6/bin/npm" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
chmod +x "$TMP/c6/bin/npm"
sed '/^if \[\[ "\${BASH_SOURCE\[0\]}" == "\$0" \]\]; then/,$d' "$SVC/service/optimize_electron.sh" >"$TMP/c6/service/service/optimize_electron.sh"
(
    export PKG_PATH="$TMP/c6/service"
    export XDG_DATA_HOME="$TMP/c6/data"
    export XDG_CACHE_HOME="$TMP/c6/cache"
    export PATH="$TMP/c6/bin:/usr/bin:/bin"
    export PREFIX="/usr/local"
    export NPM_CONFIG_PREFIX="/opt/npm"
    export npm_config_prefix="/opt/npm-lower"
    export NPM_CONFIG_GLOBALCONFIG="/etc/npmrc"
    # shellcheck source=/dev/null
    source "$TMP/c6/service/service/optimize_electron.sh"
    export NVM_DIR="$TMP/c6/nvm"
    optimize_electron_service >/dev/null 2>&1
) || true
seen_env="$(cat "$TMP/c6/seen_env" 2>/dev/null || echo 'NO_ENV_RECORDED')"
assert_ok "optimize_electron_service clears PREFIX/NPM_CONFIG_*/GLOBALCONFIG before _load_nvm_context" \
    bash -c '[[ "$1" == "PREFIX=|NPM_CONFIG_PREFIX=|npm_config_prefix=|NPM_CONFIG_GLOBALCONFIG=" ]]' _ "$seen_env"

printf '\nGUPv5.3.1 Node/NVM runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
