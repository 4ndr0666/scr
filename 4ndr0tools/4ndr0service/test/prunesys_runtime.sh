#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'

# ── SUITE DIR RESOLUTION (GAP-F FIX) ──────────────────────────────────────────
_TEST_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd -P)"
if [[ -n "${GUP_REPO_ROOT:-}" && -f "$GUP_REPO_ROOT/4ndr0tools/4ndr0service/common.sh" ]]; then
    SUITE_DIR="$GUP_REPO_ROOT/4ndr0tools/4ndr0service"
else
    SUITE_DIR="$(dirname -- "$_TEST_DIR")"
fi
source_file="$SUITE_DIR/prunesys"
tmp_root="$(mktemp -d)"
trap 'chmod -R u+rwx "$tmp_root" 2>/dev/null || true; rm -rf "$tmp_root"' EXIT

pass=0
fail=0
pass_case() { printf '[PASS] %s\n' "$1"; ((pass++)) || true; }
fail_case() { printf '[FAIL] %s\n' "$1"; ((fail++)) || true; }

# Case 1: Installed tool failure propagates rc=1
c1="$tmp_root/c1"
command mkdir -p "$c1/pkg" "$c1/home" "$c1/bin"
cat >"$c1/bin/yarn" <<'STUB'
#!/usr/bin/env bash
exit 0
STUB
command chmod +x "$c1/bin/yarn"
cat >"$c1/pkg/common.sh" <<'COMMON1'
#!/usr/bin/env bash
# 4ndr0service suite sentinel (canonical resolver contract, v1.5.1)
run_bounded() {
    if [[ "$2" == "Yarn cache" ]]; then
        return 73
    fi
    return 0
}
COMMON1
command cp "$source_file" "$c1/pkg/prunesys"
command chmod +x "$c1/pkg/prunesys"

set +e
HOME="$c1/home" XDG_CACHE_HOME="$c1/home/.cache" XDG_DATA_HOME="$c1/home/.local/share" \
    GOPATH="$c1/home/go" PATH="$c1/bin:/usr/bin:/bin" \
    command bash "$c1/pkg/prunesys" >/dev/null 2>&1
rc1=$?
set -e
if [[ "$rc1" -eq 1 ]]; then
    pass_case "bounded prune failure propagates: rc=$rc1"
else
    fail_case "bounded prune failure propagates: expected rc=1, got rc=$rc1"
fi

# Case 2: Missing optional tools (docker/conda) & no-Gemfile bundle skip cleanly (rc=0)
# and XDG/NVM/Rustup/Bun/Pyenv/Thumbnails caches are cleaned.
c2="$tmp_root/c2"
command mkdir -p "$c2/pkg" "$c2/bin" "$c2/work" \
    "$c2/home/.local/share/nvm/.cache" \
    "$c2/home/.local/share/rustup/tmp" \
    "$c2/home/.local/share/rustup/downloads" \
    "$c2/home/.local/share/pyenv/cache" \
    "$c2/home/.bun/install/cache" \
    "$c2/home/.cache/uv" \
    "$c2/home/.cache/node-gyp" \
    "$c2/home/.cache/electron" \
    "$c2/home/.cache/gem" \
    "$c2/home/.cache/thumbnails" \
    "$c2/home/proj/__pycache__" \
    "$c2/home/unreadable_overlay"
command touch \
    "$c2/home/.local/share/nvm/.cache/x" \
    "$c2/home/.local/share/rustup/tmp/x" \
    "$c2/home/.local/share/rustup/downloads/x" \
    "$c2/home/.local/share/pyenv/cache/x" \
    "$c2/home/.bun/install/cache/x" \
    "$c2/home/.cache/uv/x" \
    "$c2/home/.cache/node-gyp/x" \
    "$c2/home/.cache/electron/x" \
    "$c2/home/.cache/gem/x" \
    "$c2/home/.cache/thumbnails/x" \
    "$c2/home/proj/__pycache__/a.pyc"
if (( EUID != 0 )); then command chmod 000 "$c2/home/unreadable_overlay"; fi

# Stub bundle that returns 10 when invoked without Gemfile
cat >"$c2/bin/bundle" <<'STUB'
#!/usr/bin/env bash
exit 10
STUB
command chmod +x "$c2/bin/bundle"

cat >"$c2/pkg/common.sh" <<'COMMON2'
#!/usr/bin/env bash
# 4ndr0service suite sentinel (canonical resolver contract, v1.5.1)
run_bounded() { shift 2; "$@"; }
COMMON2
command cp "$source_file" "$c2/pkg/prunesys"
command chmod +x "$c2/pkg/prunesys"

set +e
(cd "$c2/work" && HOME="$c2/home" XDG_CACHE_HOME="$c2/home/.cache" XDG_DATA_HOME="$c2/home/.local/share" \
    CARGO_HOME="$c2/home/.local/share/cargo" RUSTUP_HOME="$c2/home/.local/share/rustup" \
    NVM_DIR="$c2/home/.local/share/nvm" PYENV_ROOT="$c2/home/.local/share/pyenv" \
    BUN_INSTALL="$c2/home/.bun" GOPATH="$c2/home/go" PATH="$c2/bin:/usr/bin:/bin" \
    command bash "$c2/pkg/prunesys" >/dev/null 2>&1)
rc2=$?
set -e
if [[ "$rc2" -eq 0 ]]; then
    pass_case "missing optional tools and no-Gemfile bundle skip cleanly: rc=0"
else
    fail_case "missing optional tools and no-Gemfile bundle: expected rc=0, got rc=$rc2"
fi

if [[ ! -e "$c2/home/.local/share/nvm/.cache" \
   && ! -e "$c2/home/.local/share/rustup/tmp" \
   && ! -e "$c2/home/.local/share/rustup/downloads" \
   && ! -e "$c2/home/.local/share/pyenv/cache" \
   && ! -e "$c2/home/.bun/install/cache" \
   && ! -e "$c2/home/.cache/uv" \
   && ! -e "$c2/home/.cache/node-gyp" \
   && ! -e "$c2/home/.cache/electron" \
   && ! -e "$c2/home/.cache/gem" \
   && ! -e "$c2/home/.cache/thumbnails" \
   && ! -e "$c2/home/proj/__pycache__" ]]; then
    pass_case "full-gamut caches (nvm/rustup/bun/pyenv/uv/node-gyp/electron/gem/thumbnails) pruned"
else
    fail_case "one or more full-gamut cache dirs survived prune"
fi

printf 'GUPv5.3.1 prunesys runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
