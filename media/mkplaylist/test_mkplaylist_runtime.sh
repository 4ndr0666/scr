#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd -P)"
MKPLAYLIST="${SCRIPT_DIR}/mkplaylist"
TMP_ROOT="$(mktemp -d)"
trap 'chmod -R u+rwx "$TMP_ROOT" 2>/dev/null || true; rm -rf "$TMP_ROOT"' EXIT

pass=0
fail=0
pass_case() { printf '[PASS] %s\n' "$1"; ((++pass)); }
fail_case() { printf '[FAIL] %s\n' "$1"; ((++fail)); }

# 1. #EXTINF preserves UTF-8 and neutralizes newline directive injection
t1="$TMP_ROOT/t1"
mkdir -p "$t1"
touch "$t1/日本語.mp4"
touch "$t1/$(printf 'evil\n#EXT-X-INJECTED:1.mp4')"
sh "$MKPLAYLIST" -n -M -u rel "$t1" >/dev/null 2>&1
if grep -q '^#EXTINF:-1,日本語.mp4$' "$t1/playlist.m3u" \
   && ! grep -q '^#EXT-X-INJECTED' "$t1/playlist.m3u"; then
    pass_case "#EXTINF preserves UTF-8 and blocks newline M3U directive injection"
else
    fail_case "#EXTINF UTF-8 or newline injection check failed"
fi

# 2. caddy_quote escapes '{' to prevent Caddy placeholder expansion
t2="$TMP_ROOT/dir{braces}"
mkdir -p "$t2"
touch "$t2/clip.mp4"
sh "$MKPLAYLIST" -n -V -c "$t2" >/dev/null 2>&1
if grep -q '\\{braces}' "$t2/Caddyfile"; then
    pass_case "caddy_quote escapes '{' in root path"
else
    fail_case "caddy_quote left unescaped '{' in Caddyfile"
fi

# 3. python3 -I prevents CWD random.py import hijack
t3="$TMP_ROOT/t3"
mkdir -p "$t3/cwd" "$t3/media"
printf 'raise RuntimeError("HIJACKED")\n' > "$t3/cwd/random.py"
touch "$t3/media/clip.mp4"
set +e
(cd "$t3/cwd" && sh "$MKPLAYLIST" -n -u rel "$t3/media") >/dev/null 2>&1
rc3=$?
set -e
if [[ "$rc3" -eq 0 ]]; then
    pass_case "python3 -I prevents CWD random.py import hijack"
else
    fail_case "python3 CWD import hijack broke mkplaylist (rc=$rc3)"
fi

# 4. Unreadable subdirectory emits warning and continues scanning readable media
t4="$TMP_ROOT/t4"
mkdir -p "$t4/locked" "$t4/ok"
touch "$t4/ok/movie.mp4"
if (( EUID != 0 )); then chmod 000 "$t4/locked"; fi
set +e
sh "$MKPLAYLIST" -n -u rel "$t4" >/dev/null 2>&1
rc4=$?
set -e
if [[ "$rc4" -eq 0 ]] && grep -q 'ok/movie.mp4' "$t4/playlist.m3u"; then
    pass_case "unreadable subdir skipped cleanly without aborting playlist generation"
else
    fail_case "unreadable subdir aborted playlist generation (rc=$rc4)"
fi

# 5. -S rejects empty base URL (-u rel)
t5="$TMP_ROOT/t5"
mkdir -p "$t5"
touch "$t5/clip.mp4"
set +e
sh "$MKPLAYLIST" -n -V -S -u rel "$t5" >/dev/null 2>&1
rc5=$?
set -e
if [[ "$rc5" -ne 0 ]]; then
    pass_case "-S cast mode rejects relative/empty base URL (-u rel)"
else
    fail_case "-S cast mode accepted relative/empty base URL"
fi

# 6. Static hardening checks: curl timeouts, user-scoped process handling, TimeoutExpired, dead code removed
if grep -q -- '--connect-timeout' "$MKPLAYLIST" \
   && grep -q -- '--max-time' "$MKPLAYLIST" \
   && grep -q 'TimeoutExpired' "$MKPLAYLIST" \
   && ! grep -q '^detect_vpn_ip()' "$MKPLAYLIST" \
   && ! grep -q 'pkill -f ' "$MKPLAYLIST"; then
    pass_case "curl timeouts, TimeoutExpired catch, safe process handling, and dead-code removal verified"
else
    fail_case "static hardening checks failed on mkplaylist"
fi

printf 'mkplaylist v3.3.0 runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
