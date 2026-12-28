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

# Extract _run_canonical_ghost_clean() from service/optimize_python.sh
awk '
    /^_run_canonical_ghost_clean\(\)[[:space:]]*\{/ { capture=1 }
    capture { print }
    capture && /^}$/ { exit }
' "$SUITE_DIR/service/optimize_python.sh" >"$tmpdir/ghost_unit.sh"
grep -q '^_run_canonical_ghost_clean()' "$tmpdir/ghost_unit.sh"

log_warn() { printf '[WARN] %s\n' "$*"; }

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
if [[ ! -e "$BIN_DIR/register-python-argcomplete" && ! -e "$PIPX_BIN_DIR/stale-tool" ]]; then
    pass_case "repair mode removed dead pyenv shims in both BIN_DIR and PIPX_BIN_DIR"
else
    fail_case "repair mode left dead pyenv shim behind"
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

printf '\nDead-shim & ghost-delegation runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
