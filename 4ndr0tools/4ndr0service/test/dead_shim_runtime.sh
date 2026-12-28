#!/usr/bin/env bash
# File: test/dead_shim_runtime.sh
# Description: Isolated runtime proof for sweep_dead_python_shims() across
# BIN_DIR + PIPX_BIN_DIR and _run_canonical_ghost_clean() non-recursion.

set -euo pipefail
IFS=$'\n\t'

_TEST_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd -P)"
SUITE_DIR="$(dirname -- "$_TEST_DIR")"

tmpdir="$(mktemp -d)"
cleanup() { rm -rf -- "$tmpdir"; }
trap cleanup EXIT INT TERM HUP

pass=0
fail=0
pass_case() { printf '[PASS] %s\n' "$1"; ((pass++)) || true; }
fail_case() { printf '[FAIL] %s\n' "$1" >&2; ((fail++)) || true; }

# Extract sweep_dead_python_shims() from common.sh
awk '
    /^sweep_dead_python_shims\(\)[[:space:]]*\{/ { capture=1 }
    capture { print }
    capture && /^}$/ { exit }
' "$SUITE_DIR/common.sh" >"$tmpdir/sweep_unit.sh"
grep -q '^sweep_dead_python_shims()' "$tmpdir/sweep_unit.sh"

# Extract check_pipx_home_perms() from common.sh
awk '
    /^check_pipx_home_perms\(\)[[:space:]]*\{/ { capture=1 }
    capture { print }
    capture && /^}$/ { exit }
' "$SUITE_DIR/common.sh" >"$tmpdir/pipx_perms_unit.sh"
grep -q '^check_pipx_home_perms()' "$tmpdir/pipx_perms_unit.sh" 

# Extract _run_canonical_ghost_clean() from service/optimize_python.sh
awk '
    /^_run_canonical_ghost_clean\(\)[[:space:]]*\{/ { capture=1 }
    capture { print }
    capture && /^}$/ { exit }
' "$SUITE_DIR/service/optimize_python.sh" >"$tmpdir/ghost_unit.sh"
grep -q '^_run_canonical_ghost_clean()' "$tmpdir/ghost_unit.sh"

log_warn() { printf '[WARN] %s\n' "$*"; }
log_success() { printf '[OK] %s\n' "$*"; }

BIN_DIR="$tmpdir/local_bin"
PIPX_BIN_DIR="$tmpdir/pipx_bin"
mkdir -p "$BIN_DIR" "$PIPX_BIN_DIR"

# Seed dead pyenv shim in BIN_DIR (exact register-python-argcomplete failure class)
cat >"$BIN_DIR/register-python-argcomplete" <<'SHIM'
#!/nonexistent/.local/share/pyenv/versions/3.10.14/bin/python3
print("dead")
SHIM
chmod +x "$BIN_DIR/register-python-argcomplete"

# Seed dead pyenv shim in PIPX_BIN_DIR
cat >"$PIPX_BIN_DIR/stale-tool" <<'SHIM'
#!/nonexistent/.local/share/pyenv/versions/3.10.14/bin/python3
print("dead")
SHIM
chmod +x "$PIPX_BIN_DIR/stale-tool"

# Seed healthy bash script (must survive)
cat >"$BIN_DIR/healthy-tool" <<'SHIM'
#!/usr/bin/env bash
echo ok
SHIM
chmod +x "$BIN_DIR/healthy-tool"

# Seed non-Python broken script (must survive repair with warning)
cat >"$BIN_DIR/custom-broken" <<'SHIM'
#!/nonexistent/custom/runtime
echo custom
SHIM
chmod +x "$BIN_DIR/custom-broken"

# shellcheck source=/dev/null
source "$tmpdir/sweep_unit.sh"

# 1. Audit mode reports dead shims without deleting
audit_out="$(sweep_dead_python_shims audit)"
if [[ -e "$BIN_DIR/register-python-argcomplete" && "$audit_out" == *"register-python-argcomplete"* && "$audit_out" == *"stale-tool"* ]]; then
    pass_case "audit mode surfaces dead shims across BIN_DIR and PIPX_BIN_DIR without deleting"
else
    fail_case "audit mode missed dead shims or mutated disk: $audit_out"
fi

# 2. Repair mode deletes dead Python shims in both dirs, preserves healthy + non-Python scripts
repair_out="$(sweep_dead_python_shims repair)"
if [[ ! -e "$BIN_DIR/register-python-argcomplete" && ! -e "$PIPX_BIN_DIR/stale-tool" && "$repair_out" == *"Removed dead Python shim"* ]]; then
    pass_case "repair mode removed dead pyenv shims in both BIN_DIR and PIPX_BIN_DIR"
else
    fail_case "repair mode left dead pyenv shim behind: $repair_out"
fi
if [[ -e "$BIN_DIR/healthy-tool" && -e "$BIN_DIR/custom-broken" ]]; then
    pass_case "repair mode preserved healthy script and non-Python broken script"
else
    fail_case "repair mode removed non-target script"
fi

# 3. _run_canonical_ghost_clean delegates to clean_pip_ghosts without recursion
ghost_called=""
clean_pip_ghosts() { ghost_called="$1"; }
# shellcheck source=/dev/null
source "$tmpdir/ghost_unit.sh"
_run_canonical_ghost_clean "3.14.6"
if [[ "$ghost_called" == "3.14.6" ]]; then
    pass_case "_run_canonical_ghost_clean delegates cleanly to clean_pip_ghosts without recursion"
else
    fail_case "_run_canonical_ghost_clean did not invoke clean_pip_ghosts (got: '$ghost_called')"
fi

# 4. optimize_python.sh invokes _run_canonical_ghost_clean (not bare clean_pip_ghosts)
if grep -qE '^[[:space:]]+_run_canonical_ghost_clean[[:space:]]+"\$target_ver"' "$SUITE_DIR/service/optimize_python.sh"; then
    pass_case "optimize_python.sh calls _run_canonical_ghost_clean for standalone safety"
else
    fail_case "optimize_python.sh still calls bare clean_pip_ghosts"
fi

# 5. Clean sweep_dead_python_shims audit emits explicit [OK] confirmation
rm -f "$BIN_DIR/custom-broken"
clean_audit_out="$(sweep_dead_python_shims audit)"
if [[ "$clean_audit_out" == *"[OK]"* ]]; then
    pass_case "clean sweep_dead_python_shims audit emits [OK] confirmation"
else
    fail_case "clean sweep_dead_python_shims audit stayed silent: $clean_audit_out"
fi

# 6-7. check_pipx_home_perms audit & repair (g+w/o+w rejection by modern pipx)
# shellcheck source=/dev/null
source "$tmpdir/pipx_perms_unit.sh"
HOME_SAVE="$HOME"
HOME="$tmpdir/home"
PIPX_HOME="$HOME/.local/share/pipx"
mkdir -p "$PIPX_HOME"
chmod 755 "$HOME" "$HOME/.local" "$HOME/.local/share"
chmod 775 "$PIPX_HOME"

perms_audit_out="$(check_pipx_home_perms audit)"
if [[ "$perms_audit_out" == *"Insecure write permissions"* && -n "$(find "$PIPX_HOME" -maxdepth 0 -perm /022 -print -quit)" ]]; then
    pass_case "check_pipx_home_perms audit flags g+w PIPX_HOME without mutating"
else
    fail_case "check_pipx_home_perms audit failed: $perms_audit_out"
fi

perms_repair_out="$(check_pipx_home_perms repair)"
perms_recheck_out="$(check_pipx_home_perms audit)"
if [[ -z "$(find "$PIPX_HOME" -maxdepth 0 -perm /022 -print -quit)" && "$perms_recheck_out" == *"[OK]"* ]]; then
    pass_case "check_pipx_home_perms repair strips g+w,o+w and re-audits clean"
else
    fail_case "check_pipx_home_perms repair did not clear g+w,o+w: $perms_repair_out | $perms_recheck_out"
fi
HOME="$HOME_SAVE"

# 8. Option 10 (_run_full_audit) touches .scr_dirty on FIX_MODE=true and skips on FIX_MODE=false
opt10_cache="$tmpdir/opt10_cache"
opt10_pkg="$tmpdir/opt10_pkg"
mkdir -p "$opt10_cache" "$opt10_pkg/test"
cat >"$opt10_pkg/test/final_audit.sh" <<'FA'
run_audit() { :; }
FA
(
    export PKG_PATH="$opt10_pkg" XDG_CACHE_HOME="$opt10_cache"
    unset _4NDR0_COMMON_VIEW_SOURCED
    # shellcheck source=/dev/null
    source "$SUITE_DIR/view/common_view.sh"
    export FIX_MODE="false"
    _run_full_audit
    [[ ! -e "$opt10_cache/.scr_dirty" ]]
    export FIX_MODE="true"
    _run_full_audit
    [[ -e "$opt10_cache/.scr_dirty" ]]
)
if [[ $? -eq 0 ]]; then
    pass_case "Option 10 (_run_full_audit) touches .scr_dirty only when FIX_MODE=true"
else
    fail_case "Option 10 (_run_full_audit) .scr_dirty behavior failed"
fi

# 9. ensure_dir() creates directories without g+w/o+w even under umask 0002
awk '
    /^ensure_dir\(\)[[:space:]]*\{/ { capture=1 }
    capture { print }
    capture && /^}$/ { exit }
' "$SUITE_DIR/common.sh" >"$tmpdir/ensure_dir_unit.sh"
grep -q '^ensure_dir()' "$tmpdir/ensure_dir_unit.sh"
log_info() { printf '[INFO] %s\n' "$*"; }
# shellcheck source=/dev/null
source "$tmpdir/ensure_dir_unit.sh"
umask_target="$tmpdir/umask_pipx/nested"
(
    umask 0002
    ensure_dir "$umask_target" >/dev/null
)
if [[ -d "$umask_target" && -z "$(find "$tmpdir/umask_pipx" -perm /022 -print -quit)" ]]; then
    pass_case "ensure_dir creates directories without g+w/o+w under umask 0002"
else
    fail_case "ensure_dir allowed g+w/o+w under umask 0002"
fi

printf '\nDead-shim & ghost-delegation runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
