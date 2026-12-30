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

# 7. Unified :3000 gateway Caddyfile includes /r/* proxy and custom WebUI route
t7="$TMP_ROOT/t7"
mkdir -p "$t7"
touch "$t7/video.mp4"
sh "$MKPLAYLIST" -n -V -c -a :3000 -I 192.168.1.211 "$t7" >/dev/null 2>&1
if grep -q '^:3000 {' "$t7/Caddyfile" \
   && grep -q 'handle /r/\*' "$t7/Caddyfile" \
   && grep -q 'reverse_proxy 192.168.1.211:80' "$t7/Caddyfile" \
   && grep -q 'handle / {' "$t7/Caddyfile"; then
    pass_case "unified :3000 Caddyfile includes /r/* Apple TV proxy and / custom WebUI route"
else
    fail_case "unified :3000 Caddyfile missing /r/* proxy or / WebUI route"
fi

# 8. -m chunks large directories into non-dotfile playlist.m3u + playlist.part-NN.m3u
t8="$TMP_ROOT/t8"
mkdir -p "$t8"
for i in 1 2 3 4 5; do touch "$t8/clip0${i}.mp4"; done
sh "$MKPLAYLIST" -n -m 2 -u rel "$t8" >/dev/null 2>&1
if [[ -f "$t8/playlist.m3u" ]] \
   && [[ ! -e "$t8/playlist.part-02.m3u" ]] \
   && [[ "$(grep -c '^\./' "$t8/playlist.m3u")" -eq 2 ]]; then
    pass_case "-m caps playlist.m3u to bounded entries with zero playlist.part-*.m3u clutter"
else
    fail_case "-m playlist cap check failed"
fi

# 9. mpv-playlistmanager .m3u ingestion: multi-dir symlinks, dir expansion, missing warn, remote passthrough, zero media-dir clutter
t9="$TMP_ROOT/t9"
mkdir -p "$t9/dirA" "$t9/dirB" "$t9/dirC" "$t9/cache"
printf 'a' > "$t9/dirA/clip.mp4"
printf 'sub' > "$t9/dirA/clip.srt"
printf 'b' > "$t9/dirB/clip.mp4"
printf 'c' > "$t9/dirC/from_dir.mkv"
cat > "$t9/mpv_saved.m3u" <<M3U_EOF
#EXTM3U
#EXTINF:123,First Clip
$t9/dirA/clip.mp4
$t9/dirB/clip.mp4
$t9/dirC
$t9/missing_file.mp4
http://example.invalid/live.m3u8
M3U_EOF
t9_err="$t9/run.err"
t9_out="$(XDG_CACHE_HOME="$t9/cache" sh "$MKPLAYLIST" -n -V -c -a 3000 -b 127.0.0.1 -u http://192.168.1.91:3000 -m 10 "$t9/mpv_saved.m3u" 2>"$t9_err")"
t9_stage="$(dirname "$(printf '%s\n' "$t9_out" | head -n 1)")"
if [[ -f "$t9_stage/playlist.m3u" ]] \
   && [[ -f "$t9_stage/Caddyfile" ]] \
   && [[ -L "$t9_stage/0001_clip.mp4" ]] \
   && [[ -L "$t9_stage/0001_clip.srt" ]] \
   && [[ -L "$t9_stage/0002_clip.mp4" ]] \
   && [[ -L "$t9_stage/0003_from_dir.mkv" ]] \
   && grep -q '0001_clip.mp4' "$t9_stage/playlist.m3u" \
   && grep -q '0002_clip.mp4' "$t9_stage/playlist.m3u" \
   && grep -q '0003_from_dir.mkv' "$t9_stage/playlist.m3u" \
   && grep -q 'http://example.invalid/live.m3u8' "$t9_stage/playlist.m3u" \
   && grep -q 'Skipped 1 missing' "$t9_err" \
   && grep -q 'type=audio/x-mpegurl' "$MKPLAYLIST"; then
    pass_case "mpv-playlistmanager .m3u stages multi-dir symlinks + sidecar subs, expands dirs, warns on missing, preserves remote URLs"
else
    fail_case "mpv-playlistmanager .m3u ingestion check failed"
fi

# 10. SVP_HOST and SVP_CADDY_PORT env alignment + *.m3u8 MIME header
t10="$TMP_ROOT/t10"
mkdir -p "$t10"
touch "$t10/stream.mp4"
set +e
SVP_HOST="http://192.0.2.211" SVP_CADDY_PORT="3456" \
    sh "$MKPLAYLIST" -n -V -c "$t10" >/dev/null 2>&1
rc10=$?
set -e
if [[ "$rc10" -eq 0 ]] \
   && grep -q '^:3456 {' "$t10/Caddyfile" \
   && grep -q 'reverse_proxy 192.0.2.211:80' "$t10/Caddyfile" \
   && grep -q 'Content-Type "application/vnd.apple.mpegurl"' "$t10/Caddyfile"; then
    pass_case "SVP_HOST/SVP_CADDY_PORT env defaults and *.m3u8 MIME header applied"
else
    fail_case "SVP_HOST/SVP_CADDY_PORT or *.m3u8 MIME check failed (rc=$rc10)"
fi

# 11. -S bind-aware health-check probes -b IP and cleans up PID on failure
t11="$TMP_ROOT/t11"
mkdir -p "$t11/bin" "$t11/media" "$t11/cache/svp"
touch "$t11/media/clip.mp4"
cat > "$t11/bin/caddy" <<'CADDY_MOCK'
#!/usr/bin/env sh
case "${1:-}" in
    adapt|validate) exit 0 ;;
    run) sleep 30 ;;
    *) exit 0 ;;
esac
CADDY_MOCK
cat > "$t11/bin/curl" <<CURL_MOCK
#!/usr/bin/env sh
for arg in "\$@"; do
    case "\$arg" in
        http://*) printf '%s\n' "\$arg" >> "$t11/urls.log" ;;
    esac
done
exit 7
CURL_MOCK
chmod +x "$t11/bin/caddy" "$t11/bin/curl"
set +e
PATH="$t11/bin:$PATH" XDG_CACHE_HOME="$t11/cache" CADDY_BIN="$t11/bin/caddy" \
    sh "$MKPLAYLIST" -n -V -S -a :3021 -b 192.0.2.66 -u http://192.0.2.66:3021 "$t11/media" >/dev/null 2>&1
rc11=$?
set -e
if [[ "$rc11" -ne 0 ]] \
   && grep -q 'http://192.0.2.66:3021/playlist.m3u' "$t11/urls.log" \
   && [[ ! -e "$t11/cache/svp/caddy-3021.pid" ]]; then
    pass_case "-S probes -b bind IP and removes PID file on health-check failure"
else
    fail_case "-S bind-aware health-check or failure cleanup failed (rc=$rc11)"
fi

printf 'mkplaylist v3.4.0 runtime proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
