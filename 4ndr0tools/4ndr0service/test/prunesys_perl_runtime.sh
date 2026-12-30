#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'

# ── SUITE DIR RESOLUTION ──────────────────────────────────────────────────────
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

# Helper to scaffold an isolated prunesys package + mock bin + sysroot
setup_env() {
    local dir="$1"
    command mkdir -p "$dir/pkg" "$dir/bin" "$dir/home" \
        "$dir/root/usr/lib/perl5/5.44/core_perl" \
        "$dir/root/usr/share/perl5/site_perl" \
        "$dir/root/usr/bin/site_perl" \
        "$dir/root/usr/share/man/man1" \
        "$dir/root/usr/share/man/man3"
    cat >"$dir/pkg/common.sh" <<'COMMON'
#!/usr/bin/env bash
# 4ndr0service suite sentinel (canonical resolver contract, v1.5.1)
run_bounded() { shift 2; "$@"; }
COMMON
    command cp "$source_file" "$dir/pkg/prunesys"
    command chmod +x "$dir/pkg/prunesys"

    # Default mock perl reporting 5.44 archlib inside sysroot
    cat >"$dir/bin/perl" <<EOF
#!/usr/bin/env bash
printf '%s/usr/lib/perl5/5.44/core_perl' "$dir/root"
EOF
    command chmod +x "$dir/bin/perl"

    # Default mock mandb recording invocations
    cat >"$dir/bin/mandb" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >>"$dir/mandb.calls"
exit 0
EOF
    command chmod +x "$dir/bin/mandb"

    # Default mock paru so Wayland rebuild hint resolves concrete helper
    cat >"$dir/bin/paru" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
    command chmod +x "$dir/bin/paru"
}

write_mock_pacman() {
    local dir="$1"
    local owned_map_file="$2"
    local qi_file="${3:-}"
    local force_qqo_err="${4:-}"
    cat >"$dir/bin/pacman" <<EOF
#!/usr/bin/env bash
set -euo pipefail
mode="\$1"
shift
[[ "\${1:-}" == "--" ]] && shift
case "\$mode" in
    -Qqo)
        if [[ -n "$force_qqo_err" ]]; then
            printf '%s\n' "$force_qqo_err" >&2
            exit 1
        fi
        target="\$1"
        found=0
        if [[ -f "$owned_map_file" ]]; then
            while IFS='|' read -r p pkg; do
                [[ -n "\$p" ]] || continue
                if [[ "\$p" == "\$target" ]]; then
                    printf '%s\n' "\$pkg"
                    found=1
                fi
            done <"$owned_map_file"
        fi
        if (( found == 0 )); then
            printf 'error: No package owns %s\n' "\$target" >&2
            exit 1
        fi
        exit 0
        ;;
    -Qo)
        any_missing=0
        for target in "\$@"; do
            matched=""
            if [[ -f "$owned_map_file" ]]; then
                while IFS='|' read -r p pkg; do
                    [[ -n "\$p" ]] || continue
                    if [[ "\$p" == "\$target" ]]; then
                        matched="\$pkg"
                        break
                    fi
                done <"$owned_map_file"
            fi
            if [[ -n "\$matched" ]]; then
                printf '%s is owned by %s\n' "\$target" "\$matched"
            else
                printf 'error: No package owns %s\n' "\$target" >&2
                any_missing=1
            fi
        done
        exit "\$any_missing"
        ;;
    -Qi)
        pkg="\$1"
        if [[ -n "$qi_file" && -f "$qi_file" ]]; then
            awk -v p="\$pkg" '
                \$0 == "### " p { show=1; next }
                /^### / { show=0 }
                show { print }
            ' "$qi_file"
            exit 0
        fi
        exit 1
        ;;
    *)
        printf 'error: unsupported mock pacman mode %s\n' "\$mode" >&2
        exit 2
        ;;
esac
EOF
    command chmod +x "$dir/bin/pacman"
}

run_prunesys_perl() {
    local dir="$1"
    shift
    HOME="$dir/home" \
    PRUNESYS_PERL_ROOT="$dir/root" \
    PATH="$dir/bin:/usr/bin:/bin" \
    command bash "$dir/pkg/prunesys" --perl-only "$@"
}

# ── CASE 1: Missing pacman or /usr/lib/perl5 skips cleanly (rc=0) ─────────────
c1="$tmp_root/c1"
setup_env "$c1"
command rm -rf "$c1/root/usr/lib/perl5"
set +e
out1="$(run_prunesys_perl "$c1" 2>&1)"
rc1=$?
set -e
if (( rc1 == 0 )); then
    pass_case "missing /usr/lib/perl5 or pacman skips cleanly (rc=0)"
else
    fail_case "missing /usr/lib/perl5 skip failed (rc=$rc1): $out1"
fi

# ── CASE 2: Fail-closed on unexpected archlib ─────────────────────────────────
c2="$tmp_root/c2"
setup_env "$c2"
write_mock_pacman "$c2" "$c2/owned.map"
cat >"$c2/bin/perl" <<EOF
#!/usr/bin/env bash
printf '%s/opt/custom-perl/5.44' "$c2/root"
EOF
command chmod +x "$c2/bin/perl"
set +e
out2="$(run_prunesys_perl "$c2" 2>&1)"
rc2=$?
set -e
if (( rc2 == 1 )) && [[ "$out2" == *"unexpected active Perl archlib"* ]]; then
    pass_case "unexpected archlib fails closed (rc=1)"
else
    fail_case "unexpected archlib did not fail closed (rc=$rc2): $out2"
fi

# ── CASE 3: Package-owned stale dir HOLD (perl-opengl + required pkg) ─────────
c3="$tmp_root/c3"
setup_env "$c3"
command mkdir -p "$c3/root/usr/lib/perl5/5.42/vendor_perl"
command touch "$c3/root/usr/lib/perl5/5.42/vendor_perl/OpenGL.pm"
cat >"$c3/owned.map" <<EOF
$c3/root/usr/lib/perl5/5.42|perl-opengl
$c3/root/usr/lib/perl5/5.42|perl-required-dep
EOF
cat >"$c3/qi.txt" <<'EOF'
### perl-opengl
Name            : perl-opengl
Version         : 0.7004-2
Install Reason  : Explicitly installed
Required By     : None
Optional For    : None
### perl-required-dep
Name            : perl-required-dep
Version         : 1.0-1
Install Reason  : Installed as a dependency for another package
Required By     : some-app
Optional For    : None
EOF
write_mock_pacman "$c3" "$c3/owned.map" "$c3/qi.txt"
set +e
out3="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c3" --apply 2>&1)"
rc3=$?
set -e
if (( rc3 == 0 )) \
   && [[ -d "$c3/root/usr/lib/perl5/5.42" ]] \
   && [[ "$out3" == *"[HOLD]"*"perl-opengl"* ]] \
   && [[ "$out3" == *"Install Reason: Explicitly installed"* ]] \
   && [[ "$out3" == *"env -u WAYLAND_DISPLAY paru -S --rebuild perl-opengl"* ]] \
   && [[ "$out3" == *"sudo pacman -Rns perl-opengl"* ]] \
   && [[ "$out3" == *"env -u WAYLAND_DISPLAY paru -S --rebuild perl-required-dep"* ]] \
   && [[ "$out3" != *"sudo pacman -Rns perl-required-dep"* ]]; then
    pass_case "package-owned stale dir HOLDs, prints Wayland rebuild + conditional pacman -Rns, leaves dir untouched"
else
    fail_case "package-owned stale dir HOLD mismatch (rc=$rc3): $out3"
fi

# ── CASE 4: Pacman DB/lock error on -Qqo fails closed ─────────────────────────
c4="$tmp_root/c4"
setup_env "$c4"
command mkdir -p "$c4/root/usr/lib/perl5/5.42/core_perl"
command touch "$c4/root/usr/lib/perl5/5.42/core_perl/perllocal.pod"
write_mock_pacman "$c4" "$c4/owned.map" "" "error: failed to initialize alpm library"
set +e
out4="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c4" --apply 2>&1)"
rc4=$?
set -e
if (( rc4 == 1 )) && [[ -d "$c4/root/usr/lib/perl5/5.42" ]]; then
    pass_case "pacman DB/lock error on -Qqo fails closed and preserves stale dir"
else
    fail_case "pacman DB/lock error did not fail closed (rc=$rc4): $out4"
fi

# ── CASE 5: Dry-run default zero-mutation guarantee & zero mandb calls ────────
c5="$tmp_root/c5"
setup_env "$c5"
write_mock_pacman "$c5" "$c5/owned.map"
command mkdir -p \
    "$c5/root/usr/lib/perl5/5.42/site_perl/auto/Text/Unidecode" \
    "$c5/root/usr/lib/perl5/5.42/core_perl" \
    "$c5/root/usr/share/perl5/site_perl/Text/Unidecode"
command touch \
    "$c5/root/usr/lib/perl5/5.42/core_perl/perllocal.pod" \
    "$c5/root/usr/share/perl5/site_perl/Text/Unidecode.pm" \
    "$c5/root/usr/share/perl5/site_perl/Text/Unidecode/x00.pm" \
    "$c5/root/usr/bin/site_perl/youtube-viewer" \
    "$c5/root/usr/share/man/man1/youtube-viewer.1p" \
    "$c5/root/usr/share/man/man3/Text::Unidecode.3pm"
cat >"$c5/root/usr/lib/perl5/5.42/site_perl/auto/Text/Unidecode/.packlist" <<EOF
$c5/root/usr/share/perl5/site_perl/Text/Unidecode.pm
$c5/root/usr/share/perl5/site_perl/Text/Unidecode/x00.pm
$c5/root/usr/bin/site_perl/youtube-viewer
$c5/root/usr/share/man/man1/youtube-viewer.1p
$c5/root/usr/share/man/man3/Text::Unidecode.3pm
EOF
set +e
out5="$(run_prunesys_perl "$c5" 2>&1)"
rc5=$?
set -e
if (( rc5 == 0 )) \
   && [[ -d "$c5/root/usr/lib/perl5/5.42" ]] \
   && [[ -f "$c5/root/usr/share/perl5/site_perl/Text/Unidecode.pm" ]] \
   && [[ -f "$c5/root/usr/share/man/man1/youtube-viewer.1p" ]] \
   && [[ ! -e "$c5/mandb.calls" ]] \
   && [[ "$out5" == *"[DRY-RUN]"* ]]; then
    pass_case "dry-run default performs zero filesystem writes and zero mandb calls"
else
    fail_case "dry-run zero-mutation check failed (rc=$rc5): $out5"
fi

# ── CASE 6: Manifest-before-delete, partial-failure retention, idempotent retry ─
c6="$tmp_root/c6"
setup_env "$c6"
write_mock_pacman "$c6" "$c6/owned.map"
command mkdir -p \
    "$c6/root/usr/lib/perl5/5.42/site_perl/auto/Text/Unidecode" \
    "$c6/root/usr/lib/perl5/5.42/core_perl" \
    "$c6/root/usr/share/perl5/site_perl/Text/Unidecode"
command touch \
    "$c6/root/usr/lib/perl5/5.42/core_perl/perllocal.pod" \
    "$c6/root/usr/share/perl5/site_perl/Text/Unidecode.pm" \
    "$c6/root/usr/share/perl5/site_perl/Text/Unidecode/x00.pm" \
    "$c6/root/usr/share/man/man1/youtube-viewer.1p"
cat >"$c6/root/usr/lib/perl5/5.42/site_perl/auto/Text/Unidecode/.packlist" <<EOF
$c6/root/usr/share/perl5/site_perl/Text/Unidecode.pm
$c6/root/usr/share/perl5/site_perl/Text/Unidecode/x00.pm
$c6/root/usr/share/man/man1/youtube-viewer.1p
EOF

if (( EUID != 0 )); then
    # Force partial unlink failure on x00.pm by locking its parent read-only
    command chmod 0555 "$c6/root/usr/share/perl5/site_perl/Text/Unidecode"
    set +e
    out6a="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c6" --apply 2>&1)"
    rc6a=$?
    set -e
    if (( rc6a == 1 )) \
       && [[ -d "$c6/root/usr/lib/perl5/5.42" ]] \
       && [[ -f "$c6/root/usr/share/perl5/site_perl/Text/Unidecode/x00.pm" ]] \
       && [[ ! -e "$c6/root/usr/share/perl5/site_perl/Text/Unidecode.pm" ]]; then
        pass_case "partial unlink failure retains stale dir for idempotent retry"
    else
        fail_case "partial unlink failure did not retain stale dir (rc=$rc6a): $out6a"
    fi
    # Unlock and retry (run #2)
    command chmod 0755 "$c6/root/usr/share/perl5/site_perl/Text/Unidecode"
    command rm -f "$c6/mandb.calls"
fi

set +e
out6b="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c6" --apply 2>&1)"
rc6b=$?
set -e
if (( rc6b == 0 )) \
   && [[ ! -e "$c6/root/usr/lib/perl5/5.42" ]] \
   && [[ ! -e "$c6/root/usr/share/perl5/site_perl/Text/Unidecode/x00.pm" ]] \
   && [[ ! -e "$c6/root/usr/share/perl5/site_perl/Text" ]] \
   && [[ -d "$c6/root/usr/share/perl5/site_perl" ]] \
   && [[ -d "$c6/root/usr/bin/site_perl" ]]; then
    pass_case "idempotent retry completes manifest-before-delete, removes stale dir, prunes empty subdirs, preserves top-level site_perl"
else
    fail_case "idempotent retry failed (rc=$rc6b): $out6b"
fi

# Run #3: completely idempotent with 0 mandb calls
command rm -f "$c6/mandb.calls"
set +e
out6c="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c6" --apply 2>&1)"
rc6c=$?
set -e
if (( rc6c == 0 )) && [[ ! -e "$c6/mandb.calls" ]]; then
    pass_case "subsequent apply run is idempotent with 0 mandb calls when 0 manpages removed"
else
    fail_case "subsequent apply run failed or invoked mandb unnecessarily (rc=$rc6c): $out6c"
fi

# ── CASE 7: Path confinement rejects .., out-of-scope, wrong man ext, symlink escape ─
for kind in dotdot etc_passwd wrong_man_ext man_nested symlink_escape; do
    c7="$tmp_root/c7_${kind}"
    setup_env "$c7"
    write_mock_pacman "$c7" "$c7/owned.map"
    command mkdir -p "$c7/root/usr/lib/perl5/5.42/site_perl/auto/Evil" "$c7/root/etc"
    command touch "$c7/root/etc/passwd" "$c7/root/usr/share/man/man1/ls.1.gz"
    command mkdir -p "$c7/root/usr/share/man/man1/sub"
    command touch "$c7/root/usr/share/man/man1/sub/foo.1p"
    case "$kind" in
        dotdot)
            printf '%s/usr/share/perl5/site_perl/../../etc/passwd\n' "$c7/root" \
                >"$c7/root/usr/lib/perl5/5.42/site_perl/auto/Evil/.packlist"
            ;;
        etc_passwd)
            printf '/etc/passwd\n' \
                >"$c7/root/usr/lib/perl5/5.42/site_perl/auto/Evil/.packlist"
            ;;
        wrong_man_ext)
            printf '%s/usr/share/man/man1/ls.1.gz\n' "$c7/root" \
                >"$c7/root/usr/lib/perl5/5.42/site_perl/auto/Evil/.packlist"
            ;;
        man_nested)
            printf '%s/usr/share/man/man1/sub/foo.1p\n' "$c7/root" \
                >"$c7/root/usr/lib/perl5/5.42/site_perl/auto/Evil/.packlist"
            ;;
        symlink_escape)
            command ln -s "$c7/root/etc" "$c7/root/usr/share/perl5/site_perl/esc"
            printf '%s/usr/share/perl5/site_perl/esc/passwd\n' "$c7/root" \
                >"$c7/root/usr/lib/perl5/5.42/site_perl/auto/Evil/.packlist"
            ;;
    esac
    set +e
    out7="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c7" --apply 2>&1)"
    rc7=$?
    set -e
    if (( rc7 == 1 )) \
       && [[ -d "$c7/root/usr/lib/perl5/5.42" ]] \
       && [[ -f "$c7/root/etc/passwd" ]] \
       && [[ -f "$c7/root/usr/share/man/man1/ls.1.gz" ]] \
       && [[ -f "$c7/root/usr/share/man/man1/sub/foo.1p" ]]; then
        pass_case "path confinement rejected ${kind} and blocked stale dir deletion"
    else
        fail_case "path confinement failed on ${kind} (rc=$rc7): $out7"
    fi
done

# ── CASE 8: Non-metadata payload HOLD vs PRUNESYS_PERL_FORCE_STALE=1 ──────────
c8="$tmp_root/c8"
setup_env "$c8"
write_mock_pacman "$c8" "$c8/owned.map"
command mkdir -p "$c8/root/usr/lib/perl5/5.42/vendor_perl"
command touch "$c8/root/usr/lib/perl5/5.42/vendor_perl/stray.so"

set +e
out8a="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c8" --apply 2>&1)"
rc8a=$?
set -e
if (( rc8a == 0 )) && [[ -d "$c8/root/usr/lib/perl5/5.42" ]] && [[ "$out8a" == *"PRUNESYS_PERL_FORCE_STALE=1"* ]]; then
    pass_case "non-metadata payload HOLDs stale dir and reports PRUNESYS_PERL_FORCE_STALE=1"
else
    fail_case "non-metadata payload HOLD failed (rc=$rc8a): $out8a"
fi

set +e
out8b="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 PRUNESYS_PERL_FORCE_STALE=1 run_prunesys_perl "$c8" --apply 2>&1)"
rc8b=$?
set -e
if (( rc8b == 0 )) && [[ ! -e "$c8/root/usr/lib/perl5/5.42" ]] && [[ ! -e "$c8/mandb.calls" ]]; then
    pass_case "PRUNESYS_PERL_FORCE_STALE=1 overrides non-metadata HOLD and skips mandb when 0 manpages removed"
else
    fail_case "PRUNESYS_PERL_FORCE_STALE=1 override failed (rc=$rc8b): $out8b"
fi

# ── CASE 9: Already-deleted stale dir orphan sweep & gating ───────────────────
c9="$tmp_root/c9"
setup_env "$c9"
command mkdir -p \
    "$c9/root/usr/lib/perl5/5.44/site_perl/auto/ActiveMod" \
    "$c9/root/usr/share/perl5/site_perl/ActiveMod" \
    "$c9/root/usr/share/perl5/site_perl/OrphanMod"
command touch \
    "$c9/root/usr/share/perl5/site_perl/ActiveMod/Keep.pm" \
    "$c9/root/usr/share/perl5/site_perl/PkgOwned.pm" \
    "$c9/root/usr/share/perl5/site_perl/OrphanMod/Stale.pm" \
    "$c9/root/usr/bin/site_perl/orphan-tool" \
    "$c9/root/usr/share/man/man1/orphan-tool.1p" \
    "$c9/root/usr/share/man/man3/OrphanMod::Stale.3pm"
printf '%s/usr/share/perl5/site_perl/ActiveMod/Keep.pm\n' "$c9/root" \
    >"$c9/root/usr/lib/perl5/5.44/site_perl/auto/ActiveMod/.packlist"
printf '%s/usr/share/perl5/site_perl/PkgOwned.pm|perl-pkg-owned 1.0-1\n' "$c9/root" >"$c9/owned.map"
write_mock_pacman "$c9" "$c9/owned.map"

# 9a: Report-only by default even in --apply
set +e
out9a="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c9" --apply 2>&1)"
rc9a=$?
set -e
if (( rc9a == 0 )) \
   && [[ -f "$c9/root/usr/share/perl5/site_perl/OrphanMod/Stale.pm" ]] \
   && [[ "$out9a" == *"PRUNESYS_PERL_PURGE_SITE_ORPHANS=1"* ]] \
   && [[ ! -e "$c9/mandb.calls" ]]; then
    pass_case "orphan sweep is report-only by default and preserves unowned site_perl files"
else
    fail_case "orphan report-only check failed (rc=$rc9a): $out9a"
fi

# 9b: Purge blocked while a stale dir is held
command mkdir -p "$c9/root/usr/lib/perl5/5.42/vendor_perl"
command touch "$c9/root/usr/lib/perl5/5.42/vendor_perl/stray.so"
set +e
out9b="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 PRUNESYS_PERL_PURGE_SITE_ORPHANS=1 run_prunesys_perl "$c9" --apply 2>&1)"
rc9b=$?
set -e
if (( rc9b == 0 )) \
   && [[ -f "$c9/root/usr/share/perl5/site_perl/OrphanMod/Stale.pm" ]] \
   && [[ "$out9b" == *"Blocking orphan purge"* ]]; then
    pass_case "orphan purge blocked while a stale ABI dir remains held"
else
    fail_case "orphan purge was not blocked by held stale dir (rc=$rc9b): $out9b"
fi

# 9c: Clear held stale dir, then purge orphans cleanly + conditional mandb -q
command rm -rf "$c9/root/usr/lib/perl5/5.42"
set +e
out9c="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 PRUNESYS_PERL_PURGE_SITE_ORPHANS=1 run_prunesys_perl "$c9" --apply 2>&1)"
rc9c=$?
set -e
mandb_count=0
if [[ -f "$c9/mandb.calls" ]]; then
    mandb_count="$(wc -l <"$c9/mandb.calls" | tr -d '[:space:]')"
fi
if (( rc9c == 0 )) \
   && [[ -f "$c9/root/usr/share/perl5/site_perl/ActiveMod/Keep.pm" ]] \
   && [[ -f "$c9/root/usr/share/perl5/site_perl/PkgOwned.pm" ]] \
   && [[ ! -e "$c9/root/usr/share/perl5/site_perl/OrphanMod/Stale.pm" ]] \
   && [[ ! -e "$c9/root/usr/share/perl5/site_perl/OrphanMod" ]] \
   && [[ ! -e "$c9/root/usr/bin/site_perl/orphan-tool" ]] \
   && [[ ! -e "$c9/root/usr/share/man/man1/orphan-tool.1p" ]] \
   && [[ ! -e "$c9/root/usr/share/man/man3/OrphanMod::Stale.3pm" ]] \
   && [[ -d "$c9/root/usr/share/perl5/site_perl" ]] \
   && [[ -d "$c9/root/usr/bin/site_perl" ]] \
   && [[ "$mandb_count" == "1" ]]; then
    pass_case "gated orphan purge removes only unowned orphans, preserves active-ABI & pacman-owned files, prunes empty subdirs, and invokes mandb -q once"
else
    fail_case "gated orphan purge failed (rc=$rc9c, mandb=$mandb_count): $out9c"
fi

# ── CASE 10: Non-root apply fails closed without explicit test override ───────
if (( EUID != 0 )); then
    c10="$tmp_root/c10"
    setup_env "$c10"
    write_mock_pacman "$c10" "$c10/owned.map"
    command mkdir -p "$c10/root/usr/lib/perl5/5.42/core_perl"
    command touch "$c10/root/usr/lib/perl5/5.42/core_perl/perllocal.pod"
    set +e
    out10="$(run_prunesys_perl "$c10" --apply 2>&1)"
    rc10=$?
    set -e
    if (( rc10 == 1 )) && [[ -d "$c10/root/usr/lib/perl5/5.42" ]] && [[ "$out10" == *"requires root privileges"* ]]; then
        pass_case "non-root apply mode fails closed and preserves stale dir"
    else
        fail_case "non-root apply mode did not fail closed (rc=$rc10): $out10"
    fi
fi

# ── CASE 11: Pacman-owned manifest target preserved & blocks stale dir deletion ─
c11="$tmp_root/c11"
setup_env "$c11"
command mkdir -p "$c11/root/usr/lib/perl5/5.42/site_perl/auto/Mixed"
command touch "$c11/root/usr/share/perl5/site_perl/OwnedByPacman.pm"
printf '%s/usr/share/perl5/site_perl/OwnedByPacman.pm\n' "$c11/root" \
    >"$c11/root/usr/lib/perl5/5.42/site_perl/auto/Mixed/.packlist"
printf '%s/usr/share/perl5/site_perl/OwnedByPacman.pm|perl-some-pkg 2.0-1\n' "$c11/root" >"$c11/owned.map"
write_mock_pacman "$c11" "$c11/owned.map"
set +e
out11="$(PRUNESYS_PERL_ALLOW_NONROOT_TEST=1 run_prunesys_perl "$c11" --apply 2>&1)"
rc11=$?
set -e
if (( rc11 == 0 )) \
   && [[ -d "$c11/root/usr/lib/perl5/5.42" ]] \
   && [[ -f "$c11/root/usr/share/perl5/site_perl/OwnedByPacman.pm" ]] \
   && [[ "$out11" == *"Preserving pacman-owned manifest target"* ]]; then
    pass_case "pacman-owned manifest target preserved and blocks stale dir deletion"
else
    fail_case "pacman-owned manifest target protection failed (rc=$rc11): $out11"
fi

printf 'prunesys Perl stale-ABI & CPAN sanitation proof: %d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
