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

# Case 2: Missing optional tools (docker/conda), no-Gemfile bundle, unreadable/unsearchable
# dirs, and read-only __pycache__ parents skip cleanly (rc=0) while full-gamut caches are cleaned.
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
    "$c2/home/unreadable_overlay" \
    "$c2/home/unsearchable_dir/inner" \
    "$c2/home/ro_parent/__pycache__"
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
    "$c2/home/proj/__pycache__/a.pyc" \
    "$c2/home/ro_parent/__pycache__/b.pyc"
if (( EUID != 0 )); then
    command chmod 000 "$c2/home/unreadable_overlay"
    command chmod 0400 "$c2/home/unsearchable_dir"
    command chmod 0555 "$c2/home/ro_parent/__pycache__" "$c2/home/ro_parent"
fi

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
    pass_case "missing optional tools, unsearchable dirs, and ro __pycache__ skip cleanly: rc=0"
else
    fail_case "missing optional tools/unsearchable/ro __pycache__: expected rc=0, got rc=$rc2"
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
   && ! -e "$c2/home/proj/__pycache__" \
   && ! -e "$c2/home/ro_parent/__pycache__" ]]; then
    pass_case "full-gamut caches and user-owned read-only __pycache__ dynamically pruned"
else
    fail_case "one or more full-gamut cache dirs survived prune"
fi
if (( EUID != 0 )); then
    ro_mode="$(stat -c '%a' -- "$c2/home/ro_parent" 2>/dev/null || true)"
    if [[ "$ro_mode" == "555" ]]; then
        pass_case "read-only parent mode restored after dynamic __pycache__ prune (mode=$ro_mode)"
    else
        fail_case "read-only parent mode not restored: expected 555, got ${ro_mode:-empty}"
    fi
fi

# Case 3: Intelligent NVM multi-version pruning preserves default, custom aliases,
# and latest patch of top N stable majors while pruning stale minors/alphas and warning on stale default.
c3="$tmp_root/c3"
nvm3="$c3/home/.local/share/nvm"
command mkdir -p "$c3/pkg" "$c3/bin" "$c3/work" "$nvm3/alias" \
    "$nvm3/versions/node/v20.20.2/bin" \
    "$nvm3/versions/node/v22.11.0/bin" \
    "$nvm3/versions/node/v22.23.5/bin" \
    "$nvm3/versions/node/v24.21.0/bin" \
    "$nvm3/versions/node/v24.22.1/bin" \
    "$nvm3/versions/node/v26.14.0/bin" \
    "$nvm3/versions/node/v26.15.0/bin" \
    "$nvm3/versions/node/v27.0.0-alpha.0.2.0/bin"
printf '22.11.0\n' >"$nvm3/alias/default"
printf 'v20.20.2\n' >"$nvm3/alias/work"

cat >"$c3/pkg/common.sh" <<'COMMON3'
#!/usr/bin/env bash
# 4ndr0service suite sentinel (canonical resolver contract, v1.5.1)
run_bounded() { shift 2; "$@"; }
COMMON3
command cp "$source_file" "$c3/pkg/prunesys"
command chmod +x "$c3/pkg/prunesys"

set +e
out3="$(cd "$c3/work" && HOME="$c3/home" XDG_CACHE_HOME="$c3/home/.cache" XDG_DATA_HOME="$c3/home/.local/share" \
    NVM_DIR="$nvm3" PRUNESYS_NVM_KEEP_MAJORS=2 PATH="$c3/bin:/usr/bin:/bin" \
    command bash "$c3/pkg/prunesys" 2>&1)"
rc3=$?
set -e

if [[ "$rc3" -eq 0 \
   && -d "$nvm3/versions/node/v26.15.0" \
   && -d "$nvm3/versions/node/v24.22.1" \
   && -d "$nvm3/versions/node/v22.11.0" \
   && -d "$nvm3/versions/node/v20.20.2" \
   && ! -e "$nvm3/versions/node/v22.23.5" \
   && ! -e "$nvm3/versions/node/v24.21.0" \
   && ! -e "$nvm3/versions/node/v26.14.0" \
   && ! -e "$nvm3/versions/node/v27.0.0-alpha.0.2.0" ]]; then
    pass_case "NVM multi-version prune keeps default/aliases/top-2 majors and removes stale builds"
else
    fail_case "NVM multi-version prune mismatch (rc=$rc3)"
fi

if [[ "$out3" == *"nvm alias default v26.15.0"* ]]; then
    pass_case "NVM stale default alias warning emitted"
else
    fail_case "NVM stale default alias warning missing"
fi

# Case 4: When config.json pins .node_version matching default alias, do not emit stale-default warning.
c4="$tmp_root/c4"
nvm4="$c4/home/.local/share/nvm"
command mkdir -p "$c4/pkg" "$c4/bin" "$c4/work" "$c4/home/.config/4ndr0service" "$nvm4/alias" \
    "$nvm4/versions/node/v22.11.0/bin" \
    "$nvm4/versions/node/v26.15.0/bin"
printf '22.11.0\n' >"$nvm4/alias/default"
printf '{"node_version":"22.11.0"}\n' >"$c4/home/.config/4ndr0service/config.json"
cat >"$c4/pkg/common.sh" <<'COMMON4'
#!/usr/bin/env bash
# 4ndr0service suite sentinel (canonical resolver contract, v1.5.1)
export CONFIG_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/4ndr0service/config.json"
run_bounded() { shift 2; "$@"; }
COMMON4
command cp "$source_file" "$c4/pkg/prunesys"
command chmod +x "$c4/pkg/prunesys"

set +e
out4="$(cd "$c4/work" && HOME="$c4/home" XDG_CONFIG_HOME="$c4/home/.config" \
    XDG_CACHE_HOME="$c4/home/.cache" XDG_DATA_HOME="$c4/home/.local/share" \
    NVM_DIR="$nvm4" PRUNESYS_NVM_KEEP_MAJORS=2 PATH="$c4/bin:/usr/bin:/bin" \
    command bash "$c4/pkg/prunesys" 2>&1)"
rc4=$?
set -e

if [[ "$rc4" -eq 0 && -d "$nvm4/versions/node/v22.11.0" && "$out4" != *"is behind latest installed"* ]]; then
    pass_case "NVM default matching config.json .node_version suppresses false stale-default warning"
else
    fail_case "NVM default matching config.json .node_version still warned or failed (rc=$rc4)"
fi

printf 'GUPv5.3.1 prunesys runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
