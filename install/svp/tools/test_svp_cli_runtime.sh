#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd -P)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd -P)"
SVP_CLI="${SCRIPT_DIR}/svp-cli"
MKPLAYLIST="${REPO_ROOT}/media/mkplaylist/mkplaylist"
MKCADDY="${REPO_ROOT}/install/caddy/mkcaddy.sh"

TMP_ROOT="$(mktemp -d)"
trap 'chmod -R u+rwx "$TMP_ROOT" 2>/dev/null || true; rm -rf "$TMP_ROOT"' EXIT

pass=0
fail=0
pass_case() { printf '[PASS] %s\n' "$1"; ((++pass)); }
fail_case() { printf '[FAIL] %s\n' "$1"; ((++fail)); }

make_env() {
    local dir="$1"
    mkdir -p "$dir/cfg" "$dir/data" "$dir/cache" "$dir/bin"
}

# 1. SVP_HOST normalization (bare IP + trailing slash -> single /r/play) & explicit curl timeouts
t1="$TMP_ROOT/t1"
make_env "$t1"
cat > "$t1/bin/curl" <<CURL_MOCK
#!/usr/bin/env sh
printf '%s\n' "\$*" >> "$t1/curl.args"
exit 0
CURL_MOCK
chmod +x "$t1/bin/curl"
set +e
PATH="$t1/bin:$PATH" XDG_CONFIG_HOME="$t1/cfg" XDG_DATA_HOME="$t1/data" XDG_CACHE_HOME="$t1/cache" \
    SVP_HOST="192.0.2.211/" bash "$SVP_CLI" play "http://192.0.2.91:3000/playlist.m3u" >/dev/null 2>&1
rc1=$?
set -e
if [[ "$rc1" -eq 0 ]] \
   && grep -q -- '--connect-timeout' "$t1/curl.args" \
   && grep -q -- '--max-time' "$t1/curl.args" \
   && grep -q 'http://192.0.2.211/r/play' "$t1/curl.args" \
   && ! grep -q '//r/play' "$t1/curl.args"; then
    pass_case "SVP_HOST normalized without //r/ drift and curl enforces explicit timeouts"
else
    fail_case "SVP_HOST normalization or curl timeout check failed (rc=$rc1)"
fi

# 2. Invalid SVP_CADDY_PORT fails closed
t2="$TMP_ROOT/t2"
make_env "$t2"
port_ok=1
for bad_port in 0 70000 abc -5; do
    set +e
    XDG_CONFIG_HOME="$t2/cfg" XDG_DATA_HOME="$t2/data" XDG_CACHE_HOME="$t2/cache" \
        SVP_CADDY_PORT="$bad_port" bash "$SVP_CLI" --version >/dev/null 2>&1
    rc_p=$?
    set -e
    if [[ "$rc_p" -eq 0 ]]; then port_ok=0; fi
done
if [[ "$port_ok" -eq 1 ]]; then
    pass_case "invalid SVP_CADDY_PORT values (0, 70000, abc, -5) fail closed"
else
    fail_case "invalid SVP_CADDY_PORT was accepted"
fi

# 3. upload fails closed on missing files and sets .m3u / .m3u8 MIME types
t3="$TMP_ROOT/t3"
make_env "$t3"
printf '#EXTM3U\n' > "$t3/test.m3u"
printf '#EXTM3U\n' > "$t3/live.m3u8"
cat > "$t3/bin/curl" <<CURL_MOCK
#!/usr/bin/env sh
printf '%s\n' "\$*" >> "$t3/curl.args"
exit 0
CURL_MOCK
chmod +x "$t3/bin/curl"
set +e
PATH="$t3/bin:$PATH" XDG_CONFIG_HOME="$t3/cfg" XDG_DATA_HOME="$t3/data" XDG_CACHE_HOME="$t3/cache" \
    bash "$SVP_CLI" upload "$t3/test.m3u" "$t3/live.m3u8" >/dev/null 2>&1
rc3_ok=$?
PATH="$t3/bin:$PATH" XDG_CONFIG_HOME="$t3/cfg" XDG_DATA_HOME="$t3/data" XDG_CACHE_HOME="$t3/cache" \
    bash "$SVP_CLI" upload "$t3/does-not-exist.mp4" >/dev/null 2>&1
rc3_miss=$?
set -e
if [[ "$rc3_ok" -eq 0 ]] && [[ "$rc3_miss" -ne 0 ]] \
   && grep -q 'type=audio/x-mpegurl' "$t3/curl.args" \
   && grep -q 'type=application/vnd.apple.mpegurl' "$t3/curl.args"; then
    pass_case "upload tags .m3u/.m3u8 MIME types and fails closed on missing files"
else
    fail_case "upload MIME or missing-file check failed (ok=$rc3_ok miss=$rc3_miss)"
fi

# 4. conf pull & nerd dump preserve existing local snapshots on network failure (atomic staging)
t4="$TMP_ROOT/t4"
make_env "$t4"
mkdir -p "$t4/cfg/svp"
printf 'cache=yes\n# sentinel-mpv\n' > "$t4/cfg/svp/mpv.conf"
printf '{"sentinel":"nerd"}\n' > "$t4/cfg/svp/nerd-settings.json"
cat > "$t4/bin/curl" <<'CURL_MOCK'
#!/usr/bin/env sh
exit 28
CURL_MOCK
chmod +x "$t4/bin/curl"
set +e
PATH="$t4/bin:$PATH" XDG_CONFIG_HOME="$t4/cfg" XDG_DATA_HOME="$t4/data" XDG_CACHE_HOME="$t4/cache" \
    bash "$SVP_CLI" conf pull >/dev/null 2>&1
rc4_conf=$?
PATH="$t4/bin:$PATH" XDG_CONFIG_HOME="$t4/cfg" XDG_DATA_HOME="$t4/data" XDG_CACHE_HOME="$t4/cache" \
    bash "$SVP_CLI" nerd dump >/dev/null 2>&1
rc4_nerd=$?
set -e
if [[ "$rc4_conf" -ne 0 ]] && [[ "$rc4_nerd" -ne 0 ]] \
   && grep -q 'sentinel-mpv' "$t4/cfg/svp/mpv.conf" \
   && grep -q 'sentinel' "$t4/cfg/svp/nerd-settings.json"; then
    pass_case "conf pull and nerd dump preserve existing snapshots on curl failure"
else
    fail_case "conf pull or nerd dump clobbered local snapshot on failure (conf=$rc4_conf nerd=$rc4_nerd)"
fi

# 5. cast-local single-file fallback: escapes '{', adds hide + *.m3u8 MIME, runs caddy validate, python3 -I, detect_lan_ip fallback
t5="$TMP_ROOT/t5"
make_env "$t5"
mkdir -p "$t5/cwd" "$t5/media{braces}"
printf 'raise RuntimeError("HIJACKED")\n' > "$t5/cwd/urllib.py"
printf 'video' > "$t5/media{braces}/clip 01.mp4"
cat > "$t5/bin/ip" <<'IP_MOCK'
#!/usr/bin/env sh
exit 1
IP_MOCK
cat > "$t5/bin/caddy" <<CADDY_MOCK
#!/usr/bin/env sh
printf '%s\n' "\$*" >> "$t5/caddy.args"
case "\${1:-}" in
    validate) exit 0 ;;
    run) sleep 30 ;;
    *) exit 0 ;;
esac
CADDY_MOCK
cat > "$t5/bin/curl" <<'CURL_MOCK'
#!/usr/bin/env sh
exit 0
CURL_MOCK
chmod +x "$t5/bin/ip" "$t5/bin/caddy" "$t5/bin/curl"
set +e
(cd "$t5/cwd" && PATH="$t5/bin:$PATH" XDG_CONFIG_HOME="$t5/cfg" XDG_DATA_HOME="$t5/data" XDG_CACHE_HOME="$t5/cache" \
    SVP_CADDY_PORT=3051 bash "$SVP_CLI" cast-local "$t5/media{braces}/clip 01.mp4") >/dev/null 2>&1
rc5=$?
set -e
t5_pid="$(cat "$t5/cache/svp/caddy-3051.pid" 2>/dev/null || true)"
if [[ -n "$t5_pid" ]]; then kill "$t5_pid" 2>/dev/null || true; fi
t5_cfg="$t5/cache/svp/caddy-3051.Caddyfile"
if [[ "$rc5" -eq 0 ]] && [[ -f "$t5_cfg" ]] \
   && grep -q '^validate ' "$t5/caddy.args" \
   && grep -q '\\{braces}' "$t5_cfg" \
   && grep -q 'hide .git .env .DS_Store' "$t5_cfg" \
   && grep -q 'Content-Type "application/vnd.apple.mpegurl"' "$t5_cfg"; then
    pass_case "cast-local quotes '{', validates Caddyfile, emits hide+m3u8 MIME, uses python3 -I & LAN fallback"
else
    fail_case "cast-local single-file hardening check failed (rc=$rc5)"
fi

# 6. cast-local single-file fallback removes PID file on health-check failure
t6="$TMP_ROOT/t6"
make_env "$t6"
printf 'video' > "$t6/sample.mp4"
cat > "$t6/bin/caddy" <<'CADDY_MOCK'
#!/usr/bin/env sh
case "${1:-}" in
    validate) exit 0 ;;
    run) sleep 30 ;;
    *) exit 0 ;;
esac
CADDY_MOCK
cat > "$t6/bin/curl" <<'CURL_MOCK'
#!/usr/bin/env sh
exit 7
CURL_MOCK
chmod +x "$t6/bin/caddy" "$t6/bin/curl"
set +e
PATH="$t6/bin:$PATH" XDG_CONFIG_HOME="$t6/cfg" XDG_DATA_HOME="$t6/data" XDG_CACHE_HOME="$t6/cache" \
    SVP_CADDY_PORT=3052 bash "$SVP_CLI" cast-local "$t6/sample.mp4" >/dev/null 2>&1
rc6=$?
set -e
if [[ "$rc6" -ne 0 ]] && [[ ! -e "$t6/cache/svp/caddy-3052.pid" ]]; then
    pass_case "cast-local cleans up Caddy PID file on health-check failure"
else
    fail_case "cast-local health-check failure left stale PID (rc=$rc6)"
fi

# 7. status ignores recycled non-caddy PID and stop subcommand clears PID file
t7="$TMP_ROOT/t7"
make_env "$t7"
mkdir -p "$t7/cache/svp"
printf '%s\n' "$$" > "$t7/cache/svp/caddy-3053.pid"
cat > "$t7/bin/curl" <<'CURL_MOCK'
#!/usr/bin/env sh
exit 7
CURL_MOCK
chmod +x "$t7/bin/curl"
set +e
t7_status="$(PATH="$t7/bin:$PATH" XDG_CONFIG_HOME="$t7/cfg" XDG_DATA_HOME="$t7/data" XDG_CACHE_HOME="$t7/cache" \
    SVP_CADDY_PORT=3053 bash "$SVP_CLI" status 2>/dev/null)"
rc7_st=$?
PATH="$t7/bin:$PATH" XDG_CONFIG_HOME="$t7/cfg" XDG_DATA_HOME="$t7/data" XDG_CACHE_HOME="$t7/cache" \
    SVP_CADDY_PORT=3053 bash "$SVP_CLI" stop >/dev/null 2>&1
rc7_stop=$?
set -e
if [[ "$rc7_st" -eq 0 ]] && [[ "$rc7_stop" -eq 0 ]] \
   && [[ "$t7_status" == *"caddy_pid=none"* ]] \
   && [[ ! -e "$t7/cache/svp/caddy-3053.pid" ]]; then
    pass_case "status filters non-caddy recycled PID and stop clears PID cache"
else
    fail_case "status/stop check failed (st=$rc7_st stop=$rc7_stop out=$t7_status)"
fi

# 8. js snippet uses normalized SVP_HOST and python3 -I (immune to CWD json.py)
t8="$TMP_ROOT/t8"
make_env "$t8"
mkdir -p "$t8/cwd" "$t8/cfg/svp"
printf 'raise RuntimeError("HIJACKED")\n' > "$t8/cwd/json.py"
printf '{"main.setup.frc.enabled":"1"}\n' > "$t8/cfg/svp/nerd-settings.json"
set +e
(cd "$t8/cwd" && XDG_CONFIG_HOME="$t8/cfg" XDG_DATA_HOME="$t8/data" XDG_CACHE_HOME="$t8/cache" \
    SVP_HOST="192.0.2.222/" bash "$SVP_CLI" js) >/dev/null 2>&1
rc8=$?
set -e
if [[ "$rc8" -eq 0 ]] && grep -q 'on http://192.0.2.222/' "$t8/cfg/svp/svp-nerd-injector.js"; then
    pass_case "js snippet reflects normalized SVP_HOST and uses python3 -I safely"
else
    fail_case "js snippet check failed (rc=$rc8)"
fi

# 9. usage() documents cast-mpv, cast-clip, status, stop
t9="$TMP_ROOT/t9"
make_env "$t9"
t9_help="$(XDG_CONFIG_HOME="$t9/cfg" XDG_DATA_HOME="$t9/data" XDG_CACHE_HOME="$t9/cache" bash "$SVP_CLI" --help)"
if [[ "$t9_help" == *"cast-mpv"* ]] \
   && [[ "$t9_help" == *"cast-clip"* ]] \
   && [[ "$t9_help" == *"status"* ]] \
   && [[ "$t9_help" == *"stop"* ]]; then
    pass_case "usage() documents cast-mpv, cast-clip, status, and stop"
else
    fail_case "usage() missing one or more subcommands"
fi

# 10. Cross-script contract parity across mkcaddy.sh, mkplaylist, and svp-cli
t10="$TMP_ROOT/t10"
make_env "$t10"
mkdir -p "$t10/mkc" "$t10/mkp"
touch "$t10/mkp/movie.mp4"
sh "$MKCADDY" -n -V -p svp-gateway -u 192.0.2.211:80 -W "ParityPass123!" "$t10/mkc" >/dev/null 2>&1
SVP_HOST="http://192.0.2.211" sh "$MKPLAYLIST" -n -V -c "$t10/mkp" >/dev/null 2>&1
# shellcheck disable=SC2016
if grep -q '^:3000 {' "$t10/mkc/Caddyfile" \
   && grep -q '^:3000 {' "$t10/mkp/Caddyfile" \
   && grep -q 'handle /r/\*' "$t10/mkc/Caddyfile" \
   && grep -q 'handle /r/\*' "$t10/mkp/Caddyfile" \
   && grep -q 'Content-Type "application/vnd.apple.mpegurl"' "$t10/mkc/Caddyfile" \
   && grep -q 'Content-Type "application/vnd.apple.mpegurl"' "$t10/mkp/Caddyfile" \
   && grep -q 'caddy-\${CADDY_PORT}\.pid' "$SVP_CLI" \
   && grep -q 'caddy-\${_port_num}\.pid' "$MKPLAYLIST" \
   && grep -q 'caddy-\${_port_num}\.pid' "$MKCADDY"; then
    pass_case "cross-script contract parity verified (port :3000, /r/*, *.m3u8 MIME, shared svp PID cache)"
else
    fail_case "cross-script contract parity check failed"
fi

printf 'svp-cli v3.3.0 runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
