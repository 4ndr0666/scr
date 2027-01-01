/*
 * braveclean.c — High-performance browser sanitizer
 * Version: 2.2.3 (Hardened process detection, root/profile cache split, WAL safety)
 *
 * CHANGELOG (2.2.2 → 2.2.3) — each item verified by test_braveclean.py:
 * - FIXED: Live browser detection blind spot. Expanded PROCS[] with verified
 *   exact / 15-char-truncated Linux /proc/<pid>/comm names (firefox-bin,
 *   firefox-esr, chromium-browse, brave-browser, thorium-browser) and added a
 *   fail-closed pre-flight Chromium <root>/SingletonLock PID check so a live
 *   browser aborts with EXIT_UNSAFE (2) before modifying any file.
 * - FIXED: Chromium root-level vs. profile-level cache layout. Split targets
 *   into ROOT_STANDARD_TRASH (GrShaderCache, ShaderCache), ROOT_DEEP_TRASH
 *   (GraphiteDawnCache, Crash Reports, component_crx_cache,
 *   extensions_crx_cache, Greaselion, Local Traces), PROFILE_STANDARD_TRASH
 *   (Cache, GPUCache, Code Cache, Service Worker, DawnGraphiteCache,
 *   DawnWebGPUCache, ShaderCache, GrShaderCache), and PROFILE_DEEP_TRASH.
 *   Verified Default/Profile* entries via lstat() + S_ISDIR before descending.
 * - FIXED: Fail-open pkill handling & unwaited SIGKILL. Replaced system(3)
 *   with fork()/execvp() (honoring PATH without shell overhead/injection),
 *   checked rc < 0 || rc > 1 on both SIGTERM and SIGKILL, and added a
 *   post-SIGKILL verification poll that aborts with EXIT_UNSAFE if a target
 *   process survives.
 * - FIXED: SQLite WAL checkpoint verification, header guard, and accounting.
 *   Added 16-byte "SQLite format 3\0" magic-header validation, switched to
 *   sqlite3_open_v2(SQLITE_OPEN_READWRITE) + sqlite3_busy_timeout(5000),
 *   verified sqlite3_wal_checkpoint_v2(SQLITE_CHECKPOINT_TRUNCATE) frame
 *   counts and sqlite3_close() == SQLITE_OK before removing -wal/-shm, checked
 *   snprintf() bounds on PATH_MAX + 5 sidecar buffers, and included -wal/-shm
 *   sizes in both before and after accounting.
 * - FIXED: Symlink safety (lstat in nuke_dir), root-mode target UID/GID
 *   resolution + privilege drop before Phase 3, stanza-buffered profiles.ini
 *   parsing (Path= before IsRelative=0), ~/.cache/mozilla XDG wipe, and stdin
 *   line draining after fgets() prompts.
 * - FIXED: Corrected v2.2.2 changelog comment — <errno.h> is retained (needed
 *   by xnanosleep() for EINTR, SingletonLock for EPERM/ENOENT, and strtol).
 *
 * CHANGELOG (2.2.1 → 2.2.2):
 * - FIXED: proc_running() fail-closed on pgrep errors; WAL checkpointed before
 *   sidecar removal; extensionless Chromium DB allow-list; root Guest Profile
 *   clearing; timeout(1) wrapper; xnanosleep() EINTR resume; help text parity.
 *
 * Dependencies: libsqlite3; external commands pgrep, pkill, timeout (all
 * required, run aborts if pgrep is unusable) and notify-send (optional).
 *
 * Build: make    (or: cc -Wall -Wextra -Werror -std=c99 -D_DEFAULT_SOURCE \
 *                     -D_POSIX_C_SOURCE=200809L -D_XOPEN_SOURCE=500 -O3 \
 *                     braveclean.c -o braveclean -lsqlite3)
 */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dirent.h>
#include <unistd.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <ftw.h>
#include <sqlite3.h>
#include <time.h>
#include <errno.h>
#include <limits.h>

#ifndef PATH_MAX
#define PATH_MAX 4096
#endif

/* ─── DYNAMIC ANSI COLORS ─────────────────────────────────────────────────── */

static const char *
get_color(const char *ansi_code)
{
    if (isatty(STDOUT_FILENO)) return ansi_code;
    return "";
}

#define RED    get_color("\033[31m")
#define GREEN  get_color("\033[32m")
#define YELLOW get_color("\033[33m")
#define CYAN   get_color("\033[36m")
#define RESET  get_color("\033[0m")

/* ─── GLOBAL STATE ────────────────────────────────────────────────────────── */

static int   g_deep_clean     = 0;   /* --deep-clean flag                    */
static long  g_total_saved_kb = 0;   /* aggregate space reclaimed across run */
static uid_t g_target_uid     = 0;   /* UID owning HOME (used by pgrep/pkill)*/
static gid_t g_target_gid     = 0;   /* GID owning HOME (used on root drop)  */

/* ─── CONSTANTS ───────────────────────────────────────────────────────────── */

#define POLL_MS      200    /* poll interval in milliseconds                 */
#define WAIT_CYCLES   10    /* 10 × 200 ms = 2 s SIGTERM/SIGKILL wait window */
#define CMD_TIMEOUT  "10"   /* seconds before a helper command is killed     */
#define EXIT_UNSAFE    2    /* exit code: cannot safely proceed, 0 modified  */

/* ─── UTILS ───────────────────────────────────────────────────────────────── */

static void
log_info(const char *msg, const char *detail)
{
    if (detail)
        printf("%s[+] %s: %s%s\n", GREEN, msg, detail, RESET);
    else
        printf("%s[+] %s%s\n", GREEN, msg, RESET);
}

static void
log_warn(const char *msg, const char *detail)
{
    fprintf(stderr, "%s[!] %s: %s%s\n", YELLOW, msg, detail ? detail : "", RESET);
}

/*
 * xnanosleep — precision sleep.
 * Accepts total nanoseconds; splits into tv_sec + tv_nsec correctly for
 * values >= 1,000,000,000 ns. Resumes on EINTR until full interval elapses.
 */
static void
xnanosleep(long nsec)
{
    struct timespec req, rem;
    req.tv_sec  = nsec / 1000000000L;
    req.tv_nsec = nsec % 1000000000L;
    while (nanosleep(&req, &rem) == -1 && errno == EINTR)
        req = rem;
}

/*
 * safe_path_join — bounded path concatenation.
 * Returns 0 on success, -1 on overflow.
 */
static int
safe_path_join(char *dst, size_t size, const char *dir, const char *file)
{
    size_t dlen = strlen(dir);
    size_t flen = strlen(file);

    if (dlen + flen + 2 > size)
        return -1;

    int n = snprintf(dst, size, "%s/%s", dir, file);
    return (n < 0 || (size_t)n >= size) ? -1 : 0;
}

/*
 * read_yes_no — read a single confirmation line and drain any trailing bytes
 * on stdin so excess input cannot auto-answer a subsequent prompt.
 * Returns 1 if input starts with 'y' or 'Y', 0 otherwise.
 */
static int
read_yes_no(void)
{
    char ans[8];
    if (!fgets(ans, sizeof(ans), stdin))
        return 0;

    if (strchr(ans, '\n') == NULL) {
        int ch;
        while ((ch = getchar()) != '\n' && ch != EOF)
            ;
    }
    return (ans[0] == 'y' || ans[0] == 'Y') ? 1 : 0;
}

/*
 * run_cmd — fork/execvp helper honoring PATH with stdout/stderr redirected to
 * /dev/null (no shell overhead or metacharacter interpretation).
 * Returns exit status (0..255) on normal exit, or -1 if fork/wait failed or
 * the child was terminated by a signal.
 */
static int
run_cmd(char *const argv[])
{
    pid_t pid = fork();
    if (pid < 0)
        return -1;

    if (pid == 0) {
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) {
            (void)dup2(devnull, STDOUT_FILENO);
            (void)dup2(devnull, STDERR_FILENO);
            if (devnull > STDERR_FILENO)
                close(devnull);
        }
        execvp(argv[0], argv);
        _exit(127);
    }

    int st = 0;
    pid_t w;
    do {
        w = waitpid(pid, &st, 0);
    } while (w == -1 && errno == EINTR);

    if (w == -1 || !WIFEXITED(st))
        return -1;
    return WEXITSTATUS(st);
}

/* ─── USAGE ───────────────────────────────────────────────────────────────── */

static void
usage(const char *argv0)
{
    printf("Usage: %s [-d|--deep-clean] [-h|--help]\n\n", argv0);
    printf("  Always removed (Chromium root): GrShaderCache, ShaderCache.\n");
    printf("  Always removed (per profile):   Cache, GPUCache, Code Cache,\n");
    printf("                                  Service Worker, DawnGraphiteCache,\n");
    printf("                                  DawnWebGPUCache, ShaderCache,\n");
    printf("                                  GrShaderCache, plus ~/.cache entries.\n\n");
    printf("  -d, --deep-clean    Also remove (root & profile): DawnCache,\n");
    printf("                      GraphiteDawnCache, component_crx_cache,\n");
    printf("                      extensions_crx_cache, Crash Reports,\n");
    printf("                      Greaselion, Local Traces.\n");
    printf("  -h, --help          Display this help message and exit.\n\n");
    printf("Cleans browser SQLite databases and cache directories for Brave,\n");
    printf("Chromium, Chrome, Thorium, Firefox, Icecat, Seamonkey, and Aurora.\n");
}

/* ─── ROOT GUARD ──────────────────────────────────────────────────────────── */

static void
check_root(void)
{
    if (geteuid() != 0) return;

    fprintf(stderr,
        "%s[!] Warning:%s Running as root can corrupt user browser profile ownership.\n"
        "Continue anyway? [y/N]: ",
        YELLOW, RESET);

    if (!read_yes_no()) {
        printf("Aborted.\n");
        exit(1);
    }
}

/* ─── FILESYSTEM DESTRUCTION ──────────────────────────────────────────────── */

static int
unlink_cb(const char *fpath, const struct stat *sb, int typeflag, struct FTW *ftwbuf)
{
    (void)sb; (void)typeflag; (void)ftwbuf;
    int rv = remove(fpath);
    if (rv) perror(fpath);
    return rv;
}

/*
 * nuke_dir — recursive rm -rf via nftw(3).
 * Uses lstat(2) so broken symlinks are removed and valid symlinks are unlinked
 * directly via FTW_PHYS without dereferencing the target.
 */
static void
nuke_dir(const char *path)
{
    struct stat st;
    if (lstat(path, &st) == -1) return;

    if (nftw(path, unlink_cb, 64, FTW_DEPTH | FTW_PHYS) == -1)
        log_warn("Failed to incinerate", path);
    else
        printf("%s[X] Incinerated: %s%s\n", RED, path, RESET);
}

/*
 * clear_dir_contents — remove everything inside path but keep the directory
 * itself.  Mirrors Bash: find "Guest Profile" -mindepth 1 -delete
 */
static void
clear_dir_contents(const char *path)
{
    DIR *dp = opendir(path);
    if (!dp) return;

    struct dirent *e;
    char child[PATH_MAX];

    while ((e = readdir(dp))) {
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0)
            continue;
        if (safe_path_join(child, sizeof(child), path, e->d_name) == 0)
            nuke_dir(child);
    }
    closedir(dp);
    printf("%s[C] Cleared contents: %s%s\n", CYAN, path, RESET);
}

/* ─── SQLITE OPTIMIZATION ─────────────────────────────────────────────────── */

static long
file_size_or_zero(const char *path)
{
    struct stat st;
    if (stat(path, &st) == 0)
        return (long)st.st_size;
    return 0;
}

/*
 * is_sqlite_file — verify the 16-byte SQLite 3 magic header before opening so
 * non-SQLite or corrupt files are skipped without creating or mutating files.
 */
static int
is_sqlite_file(const char *path)
{
    static const unsigned char SQLITE_MAGIC[16] = "SQLite format 3";
    unsigned char hdr[16];

    FILE *fp = fopen(path, "rb");
    if (!fp) return 0;

    size_t n = fread(hdr, 1, sizeof(hdr), fp);
    fclose(fp);

    return (n == sizeof(hdr) && memcmp(hdr, SQLITE_MAGIC, sizeof(hdr)) == 0);
}

/*
 * optimize_db — vacuum a single SQLite database with verified WAL checkpoint.
 *
 * 1. Validates 16-byte SQLite 3 magic header.
 * 2. Accounts for db + -wal + -shm sizes before and after.
 * 3. Opens read-write without creating files + 5000 ms busy timeout.
 * 4. Runs sqlite3_wal_checkpoint_v2(TRUNCATE) and verifies every WAL frame
 *    was checkpointed before continuing; if blocked/incomplete, aborts this
 *    DB cleanly leaving -wal/-shm intact.
 * 5. Removes -wal/-shm only after PRAGMA chain AND sqlite3_close() succeed.
 */
static long
optimize_db(const char *dbpath)
{
    /* Buffers are PATH_MAX + 5 so "-wal"/"-shm" (4 bytes) + NUL always fit. */
    char wal_path[PATH_MAX + 5], shm_path[PATH_MAX + 5];
    int wn = snprintf(wal_path, sizeof(wal_path), "%s-wal", dbpath);
    int sn = snprintf(shm_path, sizeof(shm_path), "%s-shm", dbpath);
    if (wn < 0 || (size_t)wn >= sizeof(wal_path) ||
        sn < 0 || (size_t)sn >= sizeof(shm_path)) {
        log_warn("Path too long for WAL sidecars", dbpath);
        return 0;
    }

    if (!is_sqlite_file(dbpath)) {
        log_warn("Skipping non-SQLite file", dbpath);
        return 0;
    }

    /* --- Size before (main DB + WAL + SHM) --- */
    long before = file_size_or_zero(dbpath)
                + file_size_or_zero(wal_path)
                + file_size_or_zero(shm_path);

    /* --- Open read-write (never create) and set busy timeout --- */
    sqlite3 *db = NULL;
    int rc = sqlite3_open_v2(dbpath, &db, SQLITE_OPEN_READWRITE, NULL);
    if (rc != SQLITE_OK) {
        log_warn("Cannot open DB", dbpath);
        if (db) sqlite3_close(db);
        return 0;
    }

    sqlite3_busy_timeout(db, 5000);

    /* Force lazy pager/WAL attachment before checkpointing; otherwise
     * sqlite3_wal_checkpoint_v2() on an untouched handle is a no-op (-1,-1). */
    rc = sqlite3_exec(db, "PRAGMA schema_version;", NULL, NULL, NULL);
    if (rc != SQLITE_OK) {
        log_warn("Cannot read DB header/pager (DB busy or corrupt)", dbpath);
        sqlite3_close(db);
        return 0;
    }

    /* --- Verified WAL checkpoint --- */
    int log_frames = 0, ckpt_frames = 0;
    rc = sqlite3_wal_checkpoint_v2(db, "main", SQLITE_CHECKPOINT_TRUNCATE,
                                   &log_frames, &ckpt_frames);
    if (rc != SQLITE_OK || (log_frames > 0 && ckpt_frames < log_frames)) {
        log_warn("WAL checkpoint incomplete (DB busy/locked); leaving sidecars intact",
                 dbpath);
        sqlite3_close(db);
        return 0;
    }

    /*
     * PRAGMA chain:
     *   journal_mode=DELETE — collapses WAL back to rollback journal.
     *   VACUUM              — defragments and rewrites the database file.
     *   REINDEX             — rebuilds all indices.
     *   optimize            — runs SQLite's internal statistics pass.
     */
    const char *sql =
        "PRAGMA journal_mode=DELETE;"
        "VACUUM;"
        "REINDEX;"
        "PRAGMA optimize;";

    char *err_msg = NULL;
    rc = sqlite3_exec(db, sql, 0, 0, &err_msg);
    if (rc != SQLITE_OK) {
        log_warn("PRAGMA chain failed", err_msg ? err_msg : dbpath);
        sqlite3_free(err_msg);
    }

    int close_rc = sqlite3_close(db);
    if (close_rc != SQLITE_OK)
        log_warn("sqlite3_close failed; leaving sidecars intact", dbpath);

    /* Sidecars are safe to drop only once SQLite has checkpointed & closed cleanly. */
    if (rc == SQLITE_OK && close_rc == SQLITE_OK) {
        remove(wal_path);   /* EAFP: silent on ENOENT */
        remove(shm_path);
    } else {
        return 0;
    }

    /* --- Size after (main DB + WAL + SHM) --- */
    long after = file_size_or_zero(dbpath)
               + file_size_or_zero(wal_path)
               + file_size_or_zero(shm_path);

    long saved_kb = (before - after) / 1024;

    /* --- Per-database delta report --- */
    const char *fname = strrchr(dbpath, '/');
    fname = fname ? fname + 1 : dbpath;

    if (saved_kb > 0)
        printf("%s[V] Vacuumed:%s %-48s %s-%ld KB%s\n",
               CYAN, RESET, fname, YELLOW, saved_kb, RESET);
    else if (saved_kb < 0)
        printf("%s[V] Vacuumed:%s %-48s %s+%ld KB (grew)%s\n",
               CYAN, RESET, fname, RED, -saved_kb, RESET);
    else
        printf("%s[V] Vacuumed:%s %-48s ∘\n",
               CYAN, RESET, fname);

    return saved_kb;
}

/*
 * scan_and_vacuum — walk a directory and optimize every *.sqlite file.
 * Strict *.sqlite targeting (V1 canonical protocol).
 * Accumulates saved KB into g_total_saved_kb.
 */
static void
scan_and_vacuum(const char *dir)
{
    DIR *dp = opendir(dir);
    if (!dp) return;

    struct dirent *e;
    char path[PATH_MAX];

    while ((e = readdir(dp))) {
#ifdef DT_REG
        if (e->d_type != DT_REG && e->d_type != DT_UNKNOWN) continue;
#endif
        size_t len = strlen(e->d_name);
        if (len > 7 && strcmp(e->d_name + len - 7, ".sqlite") == 0) {
            if (safe_path_join(path, sizeof(path), dir, e->d_name) == 0) {
                struct stat st;
                if (lstat(path, &st) == 0 && S_ISREG(st.st_mode)) {
                    long kb = optimize_db(path);
                    g_total_saved_kb += kb;
                }
            }
        }
    }
    closedir(dp);
}

/* ─── PROCESS TERMINATION (Graceful SIGTERM → SIGKILL) ───────────────────── */

/*
 * proc_running — returns 1 if a target-user process named `name` exists,
 * 0 if pgrep reports no match (exit 1). Any other outcome (pgrep missing,
 * timeout, killed by signal) aborts with EXIT_UNSAFE (2).
 */
static int
proc_running(const char *name)
{
    char uid_buf[32];
    snprintf(uid_buf, sizeof(uid_buf), "%lu", (unsigned long)g_target_uid);

    char *argv[] = {
        "timeout", CMD_TIMEOUT,
        "pgrep", "-u", uid_buf, "-x", (char *)name,
        NULL
    };

    int code = run_cmd(argv);
    if (code == 0) return 1;
    if (code == 1) return 0;

    fprintf(stderr,
            "%s[!] Cannot determine whether '%s' is running "
            "(pgrep/timeout status %d). Aborting; nothing was modified.%s\n",
            YELLOW, name, code, RESET);
    exit(EXIT_UNSAFE);
}

static void
terminate_proc(const char *name)
{
    if (!proc_running(name)) return;

    printf("%s[~] Terminating:%s %s\n", YELLOW, RESET, name);

    char uid_buf[32];
    snprintf(uid_buf, sizeof(uid_buf), "%lu", (unsigned long)g_target_uid);

    /* SIGTERM (pkill exit 1 = nothing left to signal, which is fine) */
    char *term_argv[] = {
        "timeout", CMD_TIMEOUT,
        "pkill", "-TERM", "-u", uid_buf, "-x", (char *)name,
        NULL
    };
    int rc = run_cmd(term_argv);
    if (rc < 0 || rc > 1) {
        fprintf(stderr,
                "%s[!] Cannot terminate '%s' (pkill status %d). "
                "Aborting; nothing was modified.%s\n", YELLOW, name, rc, RESET);
        exit(EXIT_UNSAFE);
    }

    /* Poll for graceful exit */
    int cycles = 0;
    while (proc_running(name)) {
        if (cycles >= WAIT_CYCLES) {
            printf("\n%s[?] %s is still running. Kill forcefully? [y/N]: %s",
                   YELLOW, name, RESET);
            fflush(stdout);

            if (!read_yes_no()) {
                printf("Please close %s manually and re-run.\n", name);
                exit(1);
            }

            char *kill_argv[] = {
                "timeout", CMD_TIMEOUT,
                "pkill", "-KILL", "-u", uid_buf, "-x", (char *)name,
                NULL
            };
            rc = run_cmd(kill_argv);
            if (rc < 0 || rc > 1) {
                fprintf(stderr,
                        "%s[!] pkill -KILL failed for '%s' (status %d). Aborting; "
                        "nothing was modified.%s\n", YELLOW, name, rc, RESET);
                exit(EXIT_UNSAFE);
            }

            /* Verify SIGKILL actually cleared the process and its locks */
            int kill_cycles = 0;
            while (proc_running(name)) {
                if (kill_cycles >= WAIT_CYCLES) {
                    fprintf(stderr,
                            "\n%s[!] '%s' survived SIGKILL (possibly uninterruptible state). "
                            "Aborting; nothing was modified.%s\n",
                            YELLOW, name, RESET);
                    exit(EXIT_UNSAFE);
                }
                printf(".");
                fflush(stdout);
                xnanosleep((long)POLL_MS * 1000000L);
                kill_cycles++;
            }
            break;
        }
        printf(".");
        fflush(stdout);
        xnanosleep((long)POLL_MS * 1000000L);
        cycles++;
    }
    printf("\n");
}

/* ─── FIREFOX INTELLIGENCE ────────────────────────────────────────────────── */

static void
process_firefox_profile(const char *ff_root, const char *path_val, int is_relative)
{
    char full_path[PATH_MAX];
    int join_ok;

    if (is_relative)
        join_ok = safe_path_join(full_path, sizeof(full_path), ff_root, path_val);
    else
        join_ok = (snprintf(full_path, sizeof(full_path), "%s", path_val) < PATH_MAX)
                  ? 0 : -1;

    if (join_ok != 0) return;

    log_info("Processing Profile", full_path);
    scan_and_vacuum(full_path);

    char cache_path[PATH_MAX];
    if (safe_path_join(cache_path, sizeof(cache_path), full_path, "cache2") == 0)
        nuke_dir(cache_path);
}

/*
 * handle_firefox — parse profiles.ini and clean every detected profile.
 *
 * Accumulates Path= and IsRelative= per [Section] stanza and flushes on the
 * next '[' header or EOF so key order within a stanza (Path= before
 * IsRelative=0 or vice versa) always resolves accurately.
 */
static void
handle_firefox(const char *home, const char *rel_path, const char *label)
{
    char ff_root[PATH_MAX];
    if (safe_path_join(ff_root, sizeof(ff_root), home, rel_path) != 0) return;

    char ini_path[PATH_MAX];
    if (safe_path_join(ini_path, sizeof(ini_path), ff_root, "profiles.ini") != 0) return;

    FILE *fp = fopen(ini_path, "r");
    if (!fp) return;

    log_info("Detected", label);

    char line[1024];
    char pending_path[PATH_MAX] = {0};
    int  has_path    = 0;
    int  is_relative = 1;

    while (fgets(line, sizeof(line), fp)) {
        line[strcspn(line, "\r\n")] = 0;

        if (line[0] == '[') {
            if (has_path)
                process_firefox_profile(ff_root, pending_path, is_relative);
            has_path = 0;
            is_relative = 1;
            pending_path[0] = '\0';
        } else if (strncmp(line, "IsRelative=", 11) == 0) {
            is_relative = atoi(line + 11);
        } else if (strncmp(line, "Path=", 5) == 0) {
            int n = snprintf(pending_path, sizeof(pending_path), "%s", line + 5);
            if (n > 0 && (size_t)n < sizeof(pending_path))
                has_path = 1;
        }
    }

    if (has_path)
        process_firefox_profile(ff_root, pending_path, is_relative);

    fclose(fp);
}

/* ─── CHROMIUM ENGINE ─────────────────────────────────────────────────────── */

struct chromium_variant {
    const char *name;
    const char *rel_path;
    int         is_brave;
};

static const struct chromium_variant CHROMIUM_VARIANTS[] = {
    { "Brave (Stable)",         ".config/BraveSoftware/Brave-Browser",      1 },
    { "Brave (Beta)",           ".config/BraveSoftware/Brave-Browser-Beta", 1 },
    { "Brave (Dev)",            ".config/BraveSoftware/Brave-Browser-Dev",  1 },
    { "Chromium",               ".config/chromium",                         0 },
    { "Chromium Beta",          ".config/chromium-beta",                    0 },
    { "Chromium Dev",           ".config/chromium-dev",                     0 },
    { "Google Chrome",          ".config/google-chrome",                    0 },
    { "Google Chrome Beta",     ".config/google-chrome-beta",               0 },
    { "Google Chrome Unstable", ".config/google-chrome-unstable",           0 },
    { "Thorium",                ".config/thorium",                          0 },
    { NULL, NULL, 0 }
};

/*
 * Root-level Chromium cache targets (live directly under <user-data-root>/).
 */
static const char *ROOT_STANDARD_TRASH[] = {
    "GrShaderCache",
    "ShaderCache",
    NULL
};

static const char *ROOT_DEEP_TRASH[] = {
    "GraphiteDawnCache",
    "Crash Reports",
    "component_crx_cache",
    "extensions_crx_cache",
    "Greaselion",
    "Local Traces",
    NULL
};

/*
 * Profile-level Chromium cache targets (live under <root>/<Default|Profile*>/).
 * Retains ShaderCache/GrShaderCache for legacy profile-level superset parity.
 */
static const char *PROFILE_STANDARD_TRASH[] = {
    "Cache",
    "GPUCache",
    "Code Cache",
    "Service Worker",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "ShaderCache",
    "GrShaderCache",
    NULL
};

static const char *PROFILE_DEEP_TRASH[] = {
    "DawnCache",
    "GraphiteDawnCache",
    "component_crx_cache",
    "extensions_crx_cache",
    "Crash Reports",
    "Greaselion",
    "Local Traces",
    NULL
};

/*
 * Extensionless SQLite databases inside each Chromium profile directory.
 */
static const char *CHROMIUM_DBS[] = {
    "History",
    "Favicons",
    "Top Sites",
    "Shortcuts",
    "Web Data",
    "Login Data",
    "Affiliation Database",
    "Network Action Predictor",
    "Network/Cookies",
    NULL
};

/*
 * check_singleton_lock — fail-closed secondary guard for Chromium roots.
 * Inspects <root>/SingletonLock (symlink target "<hostname>-<pid>"). If the
 * recorded PID is alive (kill(pid, 0) == 0 or EPERM), aborts with EXIT_UNSAFE
 * before any file is modified.
 */
static void
check_singleton_lock(const char *home, const struct chromium_variant *v)
{
    char root[PATH_MAX];
    char lock_path[PATH_MAX];
    char target[PATH_MAX];

    if (safe_path_join(root, sizeof(root), home, v->rel_path) != 0) return;
    if (safe_path_join(lock_path, sizeof(lock_path), root, "SingletonLock") != 0) return;

    ssize_t len = readlink(lock_path, target, sizeof(target) - 1);
    if (len <= 0) return;
    target[len] = '\0';

    const char *dash = strrchr(target, '-');
    if (!dash || dash[1] == '\0') return;

    errno = 0;
    char *endptr = NULL;
    long pid = strtol(dash + 1, &endptr, 10);
    if (errno != 0 || endptr == dash + 1 || *endptr != '\0' || pid <= 0 || pid > INT_MAX)
        return;

    if (kill((pid_t)pid, 0) == 0 || errno == EPERM) {
        fprintf(stderr,
                "%s[!] Live browser lock detected for %s (%s -> PID %ld). "
                "Aborting; nothing was modified.%s\n",
                YELLOW, v->name, lock_path, pid, RESET);
        exit(EXIT_UNSAFE);
    }
}

/*
 * vacuum_chromium_dbs — optimize each present CHROMIUM_DBS entry in a profile.
 */
static void
vacuum_chromium_dbs(const char *prof_path)
{
    for (int i = 0; CHROMIUM_DBS[i]; i++) {
        char db[PATH_MAX];
        struct stat st;
        if (safe_path_join(db, sizeof(db), prof_path, CHROMIUM_DBS[i]) != 0)
            continue;
        if (lstat(db, &st) == 0 && S_ISREG(st.st_mode))
            g_total_saved_kb += optimize_db(db);
    }
}

/*
 * handle_chromium_variant — clean a Chromium-family browser installation.
 */
static void
handle_chromium_variant(const char *home, const struct chromium_variant *v)
{
    char root[PATH_MAX];
    if (safe_path_join(root, sizeof(root), home, v->rel_path) != 0) return;

    DIR *dp = opendir(root);
    if (!dp) return;

    log_info("Detected Engine", v->name);

    /* Root-level standard cache targets */
    for (int i = 0; ROOT_STANDARD_TRASH[i]; i++) {
        char garbage[PATH_MAX];
        if (safe_path_join(garbage, sizeof(garbage), root, ROOT_STANDARD_TRASH[i]) == 0)
            nuke_dir(garbage);
    }

    /* Root-level deep cache targets */
    if (g_deep_clean) {
        for (int i = 0; ROOT_DEEP_TRASH[i]; i++) {
            char garbage[PATH_MAX];
            if (safe_path_join(garbage, sizeof(garbage), root, ROOT_DEEP_TRASH[i]) == 0)
                nuke_dir(garbage);
        }
    }

    struct dirent *e;
    while ((e = readdir(dp))) {
        if (strcmp(e->d_name, "Default") != 0 &&
            strncmp(e->d_name, "Profile", 7) != 0)
            continue;

        char prof_path[PATH_MAX];
        if (safe_path_join(prof_path, sizeof(prof_path), root, e->d_name) != 0)
            continue;

        struct stat pst;
        if (lstat(prof_path, &pst) != 0 || !S_ISDIR(pst.st_mode))
            continue;

        log_info("Processing Profile", e->d_name);
        scan_and_vacuum(prof_path);
        vacuum_chromium_dbs(prof_path);

        /* Profile-level standard cache targets (always) */
        for (int i = 0; PROFILE_STANDARD_TRASH[i]; i++) {
            char garbage[PATH_MAX];
            if (safe_path_join(garbage, sizeof(garbage),
                               prof_path, PROFILE_STANDARD_TRASH[i]) == 0)
                nuke_dir(garbage);
        }

        /* Profile-level opt-in extended deep targets */
        if (g_deep_clean) {
            for (int i = 0; PROFILE_DEEP_TRASH[i]; i++) {
                char garbage[PATH_MAX];
                if (safe_path_join(garbage, sizeof(garbage),
                                   prof_path, PROFILE_DEEP_TRASH[i]) == 0)
                    nuke_dir(garbage);
            }
        }

        /* Brave-specific: per-profile Guest Profile (legacy location) */
        if (v->is_brave) {
            char guest[PATH_MAX];
            if (safe_path_join(guest, sizeof(guest),
                               prof_path, "Guest Profile") == 0) {
                struct stat st;
                if (lstat(guest, &st) == 0 && S_ISDIR(st.st_mode))
                    clear_dir_contents(guest);
            }
        }
    }
    closedir(dp);

    /* Brave-specific: Guest Profile at the user-data root (keep the dir) */
    if (v->is_brave) {
        char guest[PATH_MAX];
        if (safe_path_join(guest, sizeof(guest), root, "Guest Profile") == 0) {
            struct stat st;
            if (lstat(guest, &st) == 0 && S_ISDIR(st.st_mode))
                clear_dir_contents(guest);
        }
    }
}

/* ─── XDG CACHE WIPE ──────────────────────────────────────────────────────── */

static void
clean_xdg_caches(const char *home)
{
    static const char *xdg_targets[] = {
        ".cache/chromium",
        ".cache/google-chrome",
        ".cache/BraveSoftware",
        ".cache/brave-cache",   /* --disk-cache-dir override observed in env */
        ".cache/thorium",
        ".cache/mozilla",
        NULL
    };

    printf("%s[~] Wiping XDG caches...%s\n", YELLOW, RESET);

    for (int i = 0; xdg_targets[i]; i++) {
        char path[PATH_MAX];
        if (safe_path_join(path, sizeof(path), home, xdg_targets[i]) == 0)
            nuke_dir(path);
    }
}

/* ─── DESKTOP NOTIFICATION ────────────────────────────────────────────────── */

static void
notify_done(void)
{
    char *argv[] = {
        "timeout", "5",
        "notify-send", "BraveClean",
        "Your browser profiles have been cleaned!",
        NULL
    };

    if (run_cmd(argv) == 0)
        return;

    printf("\n%sCleanup complete! Your browser profiles are now cleaner.%s\n",
           GREEN, RESET);
}

/* ─── ENTRY POINT ─────────────────────────────────────────────────────────── */

int
main(int argc, char *argv[])
{
    /* --- Argument parsing --- */
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-d") == 0 ||
            strcmp(argv[i], "--deep-clean") == 0) {
            g_deep_clean = 1;
        } else if (strcmp(argv[i], "-h") == 0 ||
                   strcmp(argv[i], "--help") == 0) {
            usage(argv[0]);
            return 0;
        } else {
            fprintf(stderr, "Unknown option: %s\n\n", argv[i]);
            usage(argv[0]);
            return 1;
        }
    }

    /* --- Root guard --- */
    check_root();

    const char *home = getenv("HOME");
    if (!home || home[0] == '\0') {
        fprintf(stderr, "[!] HOME environment variable not set. Aborting.\n");
        return 1;
    }

    /* Resolve target UID/GID (handles root running against a user's HOME) */
    g_target_uid = getuid();
    g_target_gid = getgid();
    if (geteuid() == 0) {
        struct stat hst;
        if (stat(home, &hst) == 0) {
            g_target_uid = hst.st_uid;
            g_target_gid = hst.st_gid;
        }
    }

    printf("%s[4NDR0666OS] Browser Necromancer Initialized%s", RED, RESET);
    if (g_deep_clean)
        printf("%s [DEEP CLEAN MODE]%s", YELLOW, RESET);
    printf("\n");

    /* --- Phase 1: Terminate browser processes (graceful SIGTERM→SIGKILL) --- */
    static const char *procs[] = {
        "firefox", "firefox-bin", "firefox-esr",
        "icecat", "seamonkey", "aurora",
        "chrome", "chromium", "chromium-browse",
        "brave", "brave-browser",
        "thorium", "thorium-browser",
        NULL
    };
    for (int i = 0; procs[i]; i++)
        terminate_proc(procs[i]);

    /* --- Phase 1.5: Fail-closed Chromium SingletonLock pre-flight --- */
    for (int i = 0; CHROMIUM_VARIANTS[i].name; i++)
        check_singleton_lock(home, &CHROMIUM_VARIANTS[i]);

    /* --- Drop privileges to HOME owner before mutating profiles --- */
    if (geteuid() == 0 && g_target_uid != 0) {
        if (setgid(g_target_gid) != 0 || setuid(g_target_uid) != 0) {
            fprintf(stderr,
                    "%s[!] Failed to drop privileges to UID %lu:%lu. "
                    "Aborting; nothing was modified.%s\n",
                    YELLOW, (unsigned long)g_target_uid,
                    (unsigned long)g_target_gid, RESET);
            return EXIT_UNSAFE;
        }
    }

    /* --- Phase 2: WAL flush window (2 s precision sleep) --- */
    xnanosleep(2000000000L);

    /* --- Phase 3: Chromium-family browsers --- */
    for (int i = 0; CHROMIUM_VARIANTS[i].name; i++)
        handle_chromium_variant(home, &CHROMIUM_VARIANTS[i]);

    /* --- Phase 4: Firefox-family browsers --- */
    handle_firefox(home, ".mozilla/firefox",   "Firefox");
    handle_firefox(home, ".mozilla/icecat",    "Icecat");
    handle_firefox(home, ".mozilla/seamonkey", "Seamonkey");
    handle_firefox(home, ".mozilla/aurora",    "Aurora");

    /* --- Phase 5: XDG cache wipe --- */
    clean_xdg_caches(home);

    /* --- Phase 6: Summary --- */
    printf("\n%s[4NDR0666OS] System Sanitized.%s\n", RED, RESET);
    if (g_total_saved_kb > 0)
        printf("%s[=] Total space reclaimed: %ld KB (%ld MB)%s\n",
               GREEN, g_total_saved_kb,
               g_total_saved_kb / 1024, RESET);
    else
        printf("%s[=] No measurable space reclaimed.%s\n", YELLOW, RESET);

    /* --- Phase 7: Desktop notification --- */
    notify_done();

    return 0;
}