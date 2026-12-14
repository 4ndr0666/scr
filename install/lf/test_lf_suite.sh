#!/usr/bin/env bash
set -euo pipefail

TARGET_DIR="${1:?Usage: test_lf_suite.sh <dir_with_lf_files>}"
PASS=0
FAIL=0

pass() {
    printf '  [PASS] %s\n' "$1"
    ((++PASS))
}

fail() {
    printf '  [FAIL] %s -- %s\n' "$1" "$2"
    ((++FAIL))
}

TMP_ROOT="$(mktemp -d)"
trap 'rm -rf -- "$TMP_ROOT"' EXIT

MOCK_BIN="$TMP_ROOT/bin"
mkdir -p "$MOCK_BIN"
LOG_FILE="$TMP_ROOT/mock.log"

# Mock kitten
cat > "$MOCK_BIN/kitten" <<'EOF'
#!/bin/sh
printf 'kitten %s\n' "$*" >> "$MOCK_LOG"
exit 0
EOF
chmod +x "$MOCK_BIN/kitten"

# Mock bat
cat > "$MOCK_BIN/bat" <<'EOF'
#!/bin/sh
printf 'bat %s\n' "$*" >> "$MOCK_LOG"
exit 0
EOF
chmod +x "$MOCK_BIN/bat"

# Mock lynx
cat > "$MOCK_BIN/lynx" <<'EOF'
#!/bin/sh
printf 'lynx %s\n' "$*" >> "$MOCK_LOG"
exit 0
EOF
chmod +x "$MOCK_BIN/lynx"

# Mock gpg
cat > "$MOCK_BIN/gpg" <<'EOF'
#!/bin/sh
printf 'gpg %s\n' "$*" >> "$MOCK_LOG"
exit 0
EOF
chmod +x "$MOCK_BIN/gpg"

# Mock lf
cat > "$MOCK_BIN/lf" <<'EOF'
#!/bin/sh
printf 'lf %s\n' "$*" >> "$MOCK_LOG"
exit 0
EOF
chmod +x "$MOCK_BIN/lf"

# Mock mediainfo
cat > "$MOCK_BIN/mediainfo" <<'EOF'
#!/bin/sh
printf 'mediainfo %s\n' "$*" >> "$MOCK_LOG"
exit 0
EOF
chmod +x "$MOCK_BIN/mediainfo"

# Mock file (controlled mime responses)
cat > "$MOCK_BIN/file" <<'EOF'
#!/bin/sh
for last; do :; done
case "$last" in
    *.png) echo "image/png" ;;
    *.html) echo "text/html" ;;
    *.txt) echo "text/plain" ;;
    *.gpg) echo "application/pgp-encrypted" ;;
    *.mp4) echo "video/mp4" ;;
    *) echo "application/octet-stream" ;;
esac
EOF
chmod +x "$MOCK_BIN/file"

# Mock ffmpegthumbnailer
cat > "$MOCK_BIN/ffmpegthumbnailer" <<'EOF'
#!/bin/sh
printf 'ffmpegthumbnailer %s\n' "$*" >> "$MOCK_LOG"
out=""
while [ $# -gt 0 ]; do
    if [ "$1" = "-o" ]; then
        shift
        out="$1"
    fi
    shift
done
[ -n "$out" ] && : > "$out"
exit 0
EOF
chmod +x "$MOCK_BIN/ffmpegthumbnailer"

# Test fixtures
FIX="$TMP_ROOT/fixtures"
mkdir -p "$FIX"
: > "$FIX/sample.png"
: > "$FIX/sample.html"
: > "$FIX/sample.txt"
: > "$FIX/secret.gpg"
: > "$FIX/clip.mp4"

# --- T1: scope Wayland+Kitty image preview + cleaner ---
: > "$LOG_FILE"
set +e
PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" WAYLAND_DISPLAY="wayland-1" KITTY_WINDOW_ID="1" LF_KITTY_TTY="/dev/null" \
    XDG_CACHE_HOME="$TMP_ROOT/cache1" sh "$TARGET_DIR/scope" "$FIX/sample.png" 80 40 42 1 >/dev/null 2>&1
rc_scope=$?
PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" WAYLAND_DISPLAY="wayland-1" KITTY_WINDOW_ID="1" LF_KITTY_TTY="/dev/null" \
    sh "$TARGET_DIR/cleaner" >/dev/null 2>&1
rc_clean=$?
set -e
if [ "$rc_scope" -ne 0 ] && [ "$rc_clean" -eq 0 ] \
   && grep -q 'kitten icat.*--place 80x40@42x1' "$LOG_FILE" \
   && grep -q 'kitten icat --clear' "$LOG_FILE"; then
    pass "T1_kitty_wayland_image_and_cleaner"
else
    fail "T1_kitty_wayland_image_and_cleaner" "scope_rc=$rc_scope clean_rc=$rc_clean log=$(tr '\n' ';' < "$LOG_FILE")"
fi

# --- T2: scope width ($2) used for bat and lynx, NOT x-offset ($4) ---
: > "$LOG_FILE"
set +e
PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" sh "$TARGET_DIR/scope" "$FIX/sample.html" 80 40 42 1 >/dev/null 2>&1
PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" sh "$TARGET_DIR/scope" "$FIX/sample.txt" 80 40 42 1 >/dev/null 2>&1
set -e
if grep -q 'lynx -width=80' "$LOG_FILE" && grep -q 'bat .*--terminal-width 78' "$LOG_FILE"; then
    pass "T2_scope_width_uses_arg2"
else
    fail "T2_scope_width_uses_arg2" "log=$(tr '\n' ';' < "$LOG_FILE")"
fi

# --- T3: scope does NOT run gpg -d on hover ---
: > "$LOG_FILE"
set +e
PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" sh "$TARGET_DIR/scope" "$FIX/secret.gpg" 80 40 42 1 >/dev/null 2>&1
set -e
if ! grep -q 'gpg -d' "$LOG_FILE"; then
    pass "T3_scope_no_gpg_decrypt_on_hover"
else
    fail "T3_scope_no_gpg_decrypt_on_hover" "invoked gpg -d on hover"
fi

# --- T4: scope creates missing XDG_CACHE_HOME/lf automatically ---
: > "$LOG_FILE"
NEW_CACHE="$TMP_ROOT/nonexistent_cache_dir"
set +e
PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" WAYLAND_DISPLAY="wayland-1" KITTY_WINDOW_ID="1" LF_KITTY_TTY="/dev/null" \
    XDG_CACHE_HOME="$NEW_CACHE" sh "$TARGET_DIR/scope" "$FIX/clip.mp4" 80 40 42 1 >/dev/null 2>&1
set -e
if [ -d "$NEW_CACHE/lf" ] && grep -q 'kitten icat' "$LOG_FILE"; then
    pass "T4_scope_creates_xdg_cache_dir"
else
    fail "T4_scope_creates_xdg_cache_dir" "cache_dir_exists=$([ -d "$NEW_CACHE/lf" ] && echo yes || echo no)"
fi

# --- T5: lfub runs cleanly without ueberzug/FIFO errors ---
: > "$LOG_FILE"
set +e
PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" WAYLAND_DISPLAY="wayland-1" KITTY_WINDOW_ID="1" LF_KITTY_TTY="/dev/null" \
    sh "$TARGET_DIR/lfub" --version >/dev/null 2>&1
rc_lfub=$?
set -e
if [ "$rc_lfub" -eq 0 ] && grep -q '^lf --version$' "$LOG_FILE" && ! grep -q 'ueberzug layer' "$TARGET_DIR/lfub"; then
    pass "T5_lfub_clean_kitty_shim"
else
    fail "T5_lfub_clean_kitty_shim" "rc=$rc_lfub log=$(tr '\n' ';' < "$LOG_FILE")"
fi

# --- T6: lfrc nsxiv remote commands include $id ---
if grep -q 'send \$id select' "$TARGET_DIR/lfrc" \
   && grep -q 'send \$id toggle' "$TARGET_DIR/lfrc" \
   && ! grep -q 'send select ' "$TARGET_DIR/lfrc" \
   && ! grep -q 'send toggle"' "$TARGET_DIR/lfrc"; then
    pass "T6_lfrc_nsxiv_includes_client_id"
else
    fail "T6_lfrc_nsxiv_includes_client_id" "missing \$id in lf -remote select/toggle"
fi

# --- T7: lfrc delete & extract survive empty Enter under sh -eu and support .tar.zst ---
python3 - "$TARGET_DIR/lfrc" "$TMP_ROOT/extract_body.sh" "$TMP_ROOT/delete_body.sh" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
for name, out in [("extract", sys.argv[2]), ("delete", sys.argv[3])]:
    m = re.search(rf'cmd {name} \$\{{\{{(.*?)\n\}}\}}', text, re.S)
    if not m:
        sys.exit(f"missing cmd {name}")
    open(out, "w").write(m.group(1) + "\n")
PY
set +e
TERM=xterm fx="$FIX/sample.txt" sh -eu "$TMP_ROOT/delete_body.sh" <<< "" >/dev/null 2>&1
rc_del=$?
TERM=xterm fx="$FIX/sample.txt" sh -eu "$TMP_ROOT/extract_body.sh" <<< "" >/dev/null 2>&1
rc_ext=$?
set -e
if [ "$rc_del" -eq 0 ] && [ "$rc_ext" -eq 0 ] && grep -q '\*\.tar\.zst' "$TMP_ROOT/extract_body.sh"; then
    pass "T7_lfrc_delete_extract_safe_empty_enter_and_zst"
else
    fail "T7_lfrc_delete_extract_safe_empty_enter_and_zst" "rc_del=$rc_del rc_ext=$rc_ext"
fi

# --- T8: lfrc fzf_select survives Esc (rc=130) and escapes quotes/backslashes ---
if grep -q 'cmd fzf_select' "$TARGET_DIR/lfrc" && ! grep -q 'map <c-f> \$lf -remote' "$TARGET_DIR/lfrc"; then
    python3 - "$TARGET_DIR/lfrc" "$TMP_ROOT/fzf_body.sh" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
m = re.search(r'cmd fzf_select \$\{\{(.*?)\n\}\}', text, re.S)
if not m:
    sys.exit("missing cmd fzf_select")
open(sys.argv[2], "w").write(m.group(1) + "\n")
PY
    cat > "$MOCK_BIN/fzf" <<'EOF'
#!/bin/sh
exit 130
EOF
    chmod +x "$MOCK_BIN/fzf"
    set +e
    PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" id=99 sh -eu "$TMP_ROOT/fzf_body.sh" >/dev/null 2>&1
    rc_esc=$?
    set -e
    cat > "$MOCK_BIN/fzf" <<'EOF'
#!/bin/sh
printf 'weird"name\\file.txt\n'
EOF
    chmod +x "$MOCK_BIN/fzf"
    : > "$LOG_FILE"
    set +e
    PATH="$MOCK_BIN:$PATH" MOCK_LOG="$LOG_FILE" id=99 sh -eu "$TMP_ROOT/fzf_body.sh" >/dev/null 2>&1
    rc_esc2=$?
    set -e
    if [ "$rc_esc" -eq 0 ] && [ "$rc_esc2" -eq 0 ] && grep -q 'weird\\"name\\\\file\.txt' "$LOG_FILE"; then
        pass "T8_lfrc_fzf_esc_and_escaping"
    else
        fail "T8_lfrc_fzf_esc_and_escaping" "rc_esc=$rc_esc rc_esc2=$rc_esc2 log=$(cat "$LOG_FILE")"
    fi
else
    fail "T8_lfrc_fzf_esc_and_escaping" "raw map <c-f> \$lf -remote still present"
fi

# --- T9: lfrc bulkrename cleans tempfiles on EDITOR failure & setbg is not broken stub ---
python3 - "$TARGET_DIR/lfrc" "$TMP_ROOT/bulkrename_body.sh" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
m = re.search(r'cmd bulkrename \$\{\{(.*?)\n\}\}', text, re.S)
if not m:
    sys.exit("missing cmd bulkrename")
open(sys.argv[2], "w").write(m.group(1) + "\n")
PY
BR_TMP="$TMP_ROOT/br_tmp"
mkdir -p "$BR_TMP"
set +e
TMPDIR="$BR_TMP" EDITOR=false fs="" id=99 sh -eu "$TMP_ROOT/bulkrename_body.sh" >/dev/null 2>&1
set -e
leaked="$(find "$BR_TMP" -mindepth 1 | wc -l)"
if [ "$leaked" -eq 0 ] && ! grep -q '^cmd setbg "\$1"$' "$TARGET_DIR/lfrc"; then
    pass "T9_lfrc_bulkrename_cleanup_and_setbg"
else
    fail "T9_lfrc_bulkrename_cleanup_and_setbg" "leaked_tmpfiles=$leaked"
fi

# --- T10: bookmarks.py graphical copy includes -r ---
if grep -q "\['cp', '-r', '--update=none-fail'\]" "$TARGET_DIR/bookmarks.py"; then
    pass "T10_bookmarks_graphical_cp_recursive"
else
    fail "T10_bookmarks_graphical_cp_recursive" "missing -r in graphical cp"
fi

# --- T11: shortcuts wrapper uses XDG_CONFIG_HOME + python3 -I and works ---
XDG_TEST="$TMP_ROOT/xdg_cfg"
mkdir -p "$XDG_TEST/4ndr0tools/lf" "$XDG_TEST/zsh"
cp "$TARGET_DIR/bookmarks.py" "$TARGET_DIR/shortcuts.py" "$XDG_TEST/4ndr0tools/lf/"
printf 'd\t%s\n' "$FIX" > "$XDG_TEST/zsh/bm-dirs"
printf 'f\t%s/sample.txt\n' "$FIX" > "$XDG_TEST/zsh/bm-files"
set +e
XDG_CONFIG_HOME="$XDG_TEST" sh "$TARGET_DIR/shortcuts" >/dev/null 2>&1
rc_sc=$?
set -e
if [ "$rc_sc" -eq 0 ] \
   && grep -q 'python3 -I' "$TARGET_DIR/shortcuts" \
   && grep -q 'XDG_CONFIG_HOME' "$TARGET_DIR/shortcuts" \
   && [ -f "$XDG_TEST/zsh/lf-shortcutrc" ] \
   && grep -q 'map Zdd<enter> cd' "$XDG_TEST/zsh/lf-shortcutrc"; then
    pass "T11_shortcuts_isolated_xdg"
else
    fail "T11_shortcuts_isolated_xdg" "rc=$rc_sc"
fi

printf '\nSUMMARY: %d/%d PASS, %d FAIL\n' "$PASS" "$((PASS + FAIL))" "$FAIL"
[ "$FAIL" -eq 0 ]
