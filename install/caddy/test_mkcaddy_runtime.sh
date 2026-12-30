#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd -P)"
MKCADDY="${SCRIPT_DIR}/mkcaddy.sh"
MD_CADDYFILE="${SCRIPT_DIR}/md_viewer/Caddyfile"
TMP_ROOT="$(mktemp -d)"
trap 'chmod -R u+rwx "$TMP_ROOT" 2>/dev/null || true; rm -rf "$TMP_ROOT"' EXIT

pass=0
fail=0
pass_case() { printf '[PASS] %s\n' "$1"; ((++pass)); }
fail_case() { printf '[FAIL] %s\n' "$1"; ((++fail)); }

# 1. Password rotation under set -C succeeds atomically
t1="$TMP_ROOT/t1"
mkdir -p "$t1"
# shellcheck disable=SC2016
printf '$2b$12$aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n' > "$t1/.svp_auth.hash"
set +e
sh "$MKCADDY" -n -V -p svp-gateway -W "RotatedPass123!" "$t1" >/dev/null 2>&1
rc1=$?
set -e
if [[ "$rc1" -eq 0 ]] && [[ -f "$t1/Caddyfile" ]]; then
    pass_case "password rotation succeeds under set -C (rc=0)"
else
    fail_case "password rotation failed under set -C (rc=$rc1)"
fi

# 2. Fail closed when no bcrypt hasher exists (never emit hardcoded fallback hash)
t2="$TMP_ROOT/t2"
mkdir -p "$t2/bin" "$t2/out"
for cmd in sh rm mkdir cat cp mv ln cmp chmod tr awk sed grep printf mktemp dirname basename head tail; do
    if p="$(command -v "$cmd" 2>/dev/null)"; then ln -sf "$p" "$t2/bin/$cmd"; fi
done
set +e
PATH="$t2/bin" CADDY_BIN="nonexistent-caddy" PYTHON_BIN="nonexistent-python" \
    sh "$MKCADDY" -n -V -p svp-gateway -W "TestPass123!" "$t2/out" >/dev/null 2>&1
rc2=$?
set -e
if [[ "$rc2" -ne 0 ]] && [[ ! -f "$t2/out/Caddyfile" ]]; then
    pass_case "missing bcrypt hasher fails closed instead of emitting static dummy hash"
else
    fail_case "missing bcrypt hasher did not fail closed (rc=$rc2)"
fi

# 3. Directive injection rejected in -i, -w, -z
t3="$TMP_ROOT/t3"
mkdir -p "$t3"
inj_ok=1
for flag in -i -w -z; do
    set +e
    sh "$MKCADDY" -n -V -p file-browser "$flag" $'index.html }\nrespond "pwn" 200 {' "$t3" >/dev/null 2>&1
    rc_inj=$?
    set -e
    if [[ "$rc_inj" -eq 0 ]]; then inj_ok=0; fi
done
if [[ "$inj_ok" -eq 1 ]]; then
    pass_case "Caddyfile directive injection rejected in -i, -w, -z"
else
    fail_case "Caddyfile directive injection accepted in -i/-w/-z"
fi

# 4. Isolated Python (-I): planted json.py in CWD cannot hijack m3u-streamer
t4="$TMP_ROOT/t4"
mkdir -p "$t4/cwd" "$t4/media"
printf 'raise RuntimeError("HIJACKED")\n' > "$t4/cwd/json.py"
set +e
(cd "$t4/cwd" && sh "$MKCADDY" -n -V -p m3u-streamer -r "$t4/media" "$t4/media/Caddyfile") >/dev/null 2>&1
rc4=$?
set -e
if [[ "$rc4" -eq 0 ]]; then
    pass_case "python3 -I prevents CWD json.py import hijack"
else
    fail_case "python3 CWD import hijack broke m3u-streamer (rc=$rc4)"
fi

# 5. Bracketed IPv6 upstream extracts ::1 cleanly (not '[')
t5="$TMP_ROOT/t5"
mkdir -p "$t5"
set +e
sh "$MKCADDY" -n -V -p svp-gateway -u '[::1]:80' -W "Ipv6Pass123!" "$t5" >/dev/null 2>&1
rc5=$?
set -e
if [[ "$rc5" -eq 0 ]] && grep -q 'remote_ip ::1 ' "$t5/Caddyfile" && ! grep -q 'remote_ip \[ ' "$t5/Caddyfile"; then
    pass_case "bracketed IPv6 upstream extracts ::1 cleanly"
else
    fail_case "bracketed IPv6 upstream handling broken (rc=$rc5)"
fi

# 6. Relative -L log path rejected
t6="$TMP_ROOT/t6"
mkdir -p "$t6"
set +e
sh "$MKCADDY" -n -V -p file-browser -L "relative/access.log" "$t6" >/dev/null 2>&1
rc6=$?
set -e
if [[ "$rc6" -ne 0 ]]; then
    pass_case "relative -L log destination rejected"
else
    fail_case "relative -L log destination was accepted"
fi

# 7. Embedded WebUI error handling + dead symbols removed
if ! grep -q 'catch (e) {}' "$MKCADDY" \
   && ! grep -q '^require_module()' "$MKCADDY" \
   && ! grep -q 'SET_HIDE=' "$MKCADDY" \
   && ! grep -q 'TARGET_RAW=' "$MKCADDY" \
   && ! grep -q '7fK9Z3xQ8mP2vN1wR4yT6uO5eH0jL8cB9nV2mX4zC6vB8nM0qW2eRe' "$MKCADDY"; then
    pass_case "silent catches, dead symbols, and hardcoded fallback hash removed"
else
    fail_case "silent catches, dead symbols, or hardcoded fallback hash still present"
fi

# 8. md_viewer/Caddyfile hardened to spec
# shellcheck disable=SC2016
if grep -q 'admin off' "$MD_CADDYFILE" \
   && grep -q 'bind 127.0.0.1' "$MD_CADDYFILE" \
   && grep -q 'hide ' "$MD_CADDYFILE" \
   && grep -q 'charset=utf-8' "$MD_CADDYFILE" \
   && grep -q 'trimSuffix `/`' "$MD_CADDYFILE"; then
    pass_case "md_viewer/Caddyfile hardened (admin off, loopback bind, hide, utf-8, safe readme)"
else
    fail_case "md_viewer/Caddyfile missing one or more hardening invariants"
fi

# 9. svp-gateway defaults to :3000, deploys custom WebUI by default, proxies /r/*, no :8090/:8080 drift
t9="$TMP_ROOT/t9"
mkdir -p "$t9"
set +e
sh "$MKCADDY" -n -V -p svp-gateway -W "GatewayPass123!" "$t9" >/dev/null 2>&1
rc9=$?
set -e
if [[ "$rc9" -eq 0 ]] \
   && grep -q '^:3000 {' "$t9/Caddyfile" \
   && grep -q 'handle /r/\*' "$t9/Caddyfile" \
   && [[ -f "$t9/svp-ui/index.html" ]] \
   && ! grep -q 'quickCastPort(8080' "$t9/svp-ui/index.html" \
   && ! grep -q ':8090/playlist.m3u' "$t9/svp-ui/index.html"; then
    pass_case "svp-gateway defaults to :3000, serves custom WebUI, proxies /r/*, zero port drift"
else
    fail_case "svp-gateway :3000/WebUI contract check failed (rc=$rc9)"
fi

# 10. -N opts out of custom WebUI to proxy native Apple TV WebUI
t10="$TMP_ROOT/t10"
mkdir -p "$t10"
set +e
sh "$MKCADDY" -n -V -N -p svp-gateway -W "NativePass123!" "$t10" >/dev/null 2>&1
rc10=$?
set -e
if [[ "$rc10" -eq 0 ]] && [[ ! -f "$t10/svp-ui/index.html" ]]; then
    pass_case "-N skips custom WebUI deployment and proxies native SVPlayer WebUI"
else
    fail_case "-N did not skip custom WebUI deployment (rc=$rc10)"
fi

# 11. dispatch_caddy run #2 idempotency under set -C (noclobber)
t11="$TMP_ROOT/t11"
mkdir -p "$t11/bin" "$t11/out" "$t11/cache/svp"
cat > "$t11/bin/caddy" <<'CADDY_MOCK'
#!/usr/bin/env sh
case "${1:-}" in
    validate) exit 0 ;;
    run) sleep 30 ;;
    *) exit 0 ;;
esac
CADDY_MOCK
cat > "$t11/bin/curl" <<'CURL_MOCK'
#!/usr/bin/env sh
printf '200'
CURL_MOCK
chmod +x "$t11/bin/caddy" "$t11/bin/curl"
printf 'stale-log\n' > "$t11/cache/svp/caddy-3011.log"
printf 'stale-cfg\n' > "$t11/cache/svp/caddy-3011.cfg"
set +e
PATH="$t11/bin:$PATH" XDG_CACHE_HOME="$t11/cache" CADDY_BIN="$t11/bin/caddy" \
    sh "$MKCADDY" -n -V -R -p file-browser -a :3011 "$t11/out" >/dev/null 2>&1
rc11_a=$?
PATH="$t11/bin:$PATH" XDG_CACHE_HOME="$t11/cache" CADDY_BIN="$t11/bin/caddy" \
    sh "$MKCADDY" -n -V -R -p file-browser -a :3011 "$t11/out" >/dev/null 2>&1
rc11_b=$?
set -e
t11_pid="$(cat "$t11/cache/svp/caddy-3011.pid" 2>/dev/null || true)"
if [[ -n "$t11_pid" ]]; then kill "$t11_pid" 2>/dev/null || true; fi
if [[ "$rc11_a" -eq 0 ]] && [[ "$rc11_b" -eq 0 ]] && [[ -n "$t11_pid" ]] && grep -q 'Caddyfile' "$t11/cache/svp/caddy-3011.cfg"; then
    pass_case "dispatch_caddy run #2 succeeds under set -C without noclobber failure"
else
    fail_case "dispatch_caddy run #2 failed under set -C (rc1=$rc11_a rc2=$rc11_b)"
fi

# 12. dispatch_caddy probes SITE_BIND host and cleans up zombie PID on health-check failure
t12="$TMP_ROOT/t12"
mkdir -p "$t12/bin" "$t12/out" "$t12/cache/svp"
cat > "$t12/bin/caddy" <<'CADDY_MOCK'
#!/usr/bin/env sh
case "${1:-}" in
    validate) exit 0 ;;
    run) sleep 30 ;;
    *) exit 0 ;;
esac
CADDY_MOCK
cat > "$t12/bin/curl" <<CURL_MOCK
#!/usr/bin/env sh
for arg in "\$@"; do
    case "\$arg" in
        http://*) printf '%s\n' "\$arg" >> "$t12/urls.log" ;;
    esac
done
printf '000'
CURL_MOCK
chmod +x "$t12/bin/caddy" "$t12/bin/curl"
set +e
PATH="$t12/bin:$PATH" XDG_CACHE_HOME="$t12/cache" CADDY_BIN="$t12/bin/caddy" \
    sh "$MKCADDY" -n -V -R -p file-browser -a :3012 -b 192.0.2.55 "$t12/out" >/dev/null 2>&1
rc12=$?
set -e
if [[ "$rc12" -ne 0 ]] \
   && grep -q 'http://192.0.2.55:3012/' "$t12/urls.log" \
   && [[ ! -e "$t12/cache/svp/caddy-3012.pid" ]]; then
    pass_case "dispatch_caddy probes SITE_BIND IP and removes PID file on health-check failure"
else
    fail_case "dispatch_caddy bind-aware probe or failure cleanup failed (rc=$rc12)"
fi

# 13. svp-gateway @atv_media includes extended media globs, .m3u/.m3u8 MIME headers, and deduplicated remote_ip
t13="$TMP_ROOT/t13"
mkdir -p "$t13"
set +e
sh "$MKCADDY" -n -V -p svp-gateway -u 127.0.0.1:80 -W "MimePass123!" "$t13" >/dev/null 2>&1
rc13=$?
set -e
t13_rip_line="$(grep 'remote_ip ' "$t13/Caddyfile" || true)"
t13_dup_count="$(printf '%s\n' "$t13_rip_line" | tr ' ' '\n' | grep -c '^127\.0\.0\.1$' || true)"
if [[ "$rc13" -eq 0 ]] \
   && grep -q 'Content-Type "audio/x-mpegurl; charset=utf-8"' "$t13/Caddyfile" \
   && grep -q 'Content-Type "application/vnd.apple.mpegurl"' "$t13/Caddyfile" \
   && grep -q '\*.webm' "$t13/Caddyfile" \
   && grep -q '\*.vtt' "$t13/Caddyfile" \
   && [[ "$t13_dup_count" -eq 1 ]]; then
    pass_case "svp-gateway emits .m3u/.m3u8 MIME headers, extended media globs, and deduplicated remote_ip"
else
    fail_case "svp-gateway MIME/glob/dedup check failed (rc=$rc13 dup=$t13_dup_count)"
fi

printf 'mkcaddy v3.4.0 runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
