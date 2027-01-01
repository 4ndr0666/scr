#!/usr/bin/env python3
"""
test_braveclean.py — Regression & Hardening Verification Suite for braveclean v2.2.3.

Usage:
  python3 test_braveclean.py [./braveclean]
"""

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BINARY = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "./braveclean")


def make_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def install_passthrough_stubs(bin_dir: Path, pgrep_script: str, pkill_script: str) -> None:
    """Install PATH-injected timeout, pgrep, pkill, and notify-send stubs."""
    # Real timeout passthrough (drops duration arg and execs target directly so
    # signals/exit codes from stubbed pgrep/pkill propagate cleanly).
    make_executable(
        bin_dir / "timeout",
        "#!/bin/sh\nshift\nexec \"$@\"\n",
    )
    make_executable(bin_dir / "pgrep", pgrep_script)
    make_executable(bin_dir / "pkill", pkill_script)
    make_executable(bin_dir / "notify-send", "#!/bin/sh\nexit 0\n")


def make_sqlite_db(path: Path, wal: bool = False, bloat: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    if wal:
        con.execute("PRAGMA journal_mode=WAL;")
    con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, payload TEXT);")
    if bloat:
        big = "X" * 4096
        con.executemany("INSERT INTO items (payload) VALUES (?);", [(big,) for _ in range(80)])
        con.commit()
        con.execute("DELETE FROM items WHERE id > 5;")
        con.commit()
    else:
        con.execute("INSERT INTO items (payload) VALUES ('keep-me');")
        con.commit()
    con.close()


class BraveCleanTestSuite(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="braveclean_test_"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.stubs = self.tmp / "stubs"
        self.stubs.mkdir()
        install_passthrough_stubs(
            self.stubs,
            pgrep_script="#!/bin/sh\nexit 1\n",
            pkill_script="#!/bin/sh\nexit 1\n",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_bc(self, args=None, stdin_text="", extra_env=None, omit_home=False):
        env = os.environ.copy()
        env["PATH"] = f"{self.stubs}:{env.get('PATH', '')}"
        if omit_home:
            env.pop("HOME", None)
        else:
            env["HOME"] = str(self.home)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [BINARY] + (args or []),
            input=stdin_text,
            text=True,
            capture_output=True,
            env=env,
            timeout=30,
        )

    def test_01_cli_contracts(self):
        r_help = self.run_bc(["--help"])
        self.assertEqual(r_help.returncode, 0)
        self.assertIn("Chromium root", r_help.stdout)
        self.assertIn("DawnGraphiteCache", r_help.stdout)
        self.assertIn("DawnWebGPUCache", r_help.stdout)

        r_bad = self.run_bc(["--bogus-flag"])
        self.assertEqual(r_bad.returncode, 1)

        r_nohome = self.run_bc([], omit_home=True)
        self.assertEqual(r_nohome.returncode, 1)

    def test_02_expanded_comm_detection_and_termination(self):
        log_file = self.tmp / "calls.log"
        state_dir = self.tmp / "live_procs"
        state_dir.mkdir()
        targets = ["thorium-browser", "brave-browser", "firefox-bin", "chromium-browse", "firefox-esr"]
        for name in targets:
            (state_dir / name).write_text("alive")

        install_passthrough_stubs(
            self.stubs,
            pgrep_script=(
                "#!/bin/sh\n"
                f"NAME=\"$4\"\n"
                f"[ -f \"{state_dir}/$NAME\" ] && exit 0 || exit 1\n"
            ),
            pkill_script=(
                "#!/bin/sh\n"
                f"SIG=\"$1\"; NAME=\"$5\"\n"
                f"echo \"$SIG:$NAME\" >> \"{log_file}\"\n"
                f"rm -f \"{state_dir}/$NAME\"\n"
                "exit 0\n"
            ),
        )
        res = self.run_bc()
        self.assertEqual(res.returncode, 0, res.stderr)
        logged = log_file.read_text(encoding="utf-8")
        for name in targets:
            self.assertIn(f"-TERM:{name}", logged)

    def test_03_pgrep_error_fails_closed_zero_modifications(self):
        sentinel = self.home / ".config/thorium/GrShaderCache/keep.bin"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text("untouched")

        install_passthrough_stubs(
            self.stubs,
            pgrep_script="#!/bin/sh\nexit 127\n",
            pkill_script="#!/bin/sh\nexit 1\n",
        )
        res = self.run_bc()
        self.assertEqual(res.returncode, 2)
        self.assertTrue(sentinel.exists(), "Files must not be modified on EXIT_UNSAFE")

    def test_04_live_singleton_lock_aborts_before_any_modification(self):
        # Put an earlier browser (Brave) with a cache AND Thorium with a live SingletonLock
        brave_cache = self.home / ".config/BraveSoftware/Brave-Browser/Default/Cache/keep"
        brave_cache.parent.mkdir(parents=True)
        brave_cache.write_text("must-survive")

        thorium_root = self.home / ".config/thorium"
        thorium_root.mkdir(parents=True)
        os.symlink(f"theworkpc-{os.getpid()}", thorium_root / "SingletonLock")

        res = self.run_bc()
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("Live browser lock detected", res.stderr)
        self.assertTrue(brave_cache.exists(), "Pre-flight SingletonLock must prevent earlier roots from being modified")

        # Stale SingletonLock (dead PID) must NOT block
        (thorium_root / "SingletonLock").unlink()
        os.symlink("theworkpc-99999999", thorium_root / "SingletonLock")
        res2 = self.run_bc()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertFalse(brave_cache.exists())

    def test_05_signal_killed_pkill_aborts_exit_unsafe(self):
        sentinel = self.home / ".config/thorium/GrShaderCache/keep.bin"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text("untouched")

        install_passthrough_stubs(
            self.stubs,
            pgrep_script="#!/bin/sh\n[ \"$4\" = \"thorium-browser\" ] && exit 0 || exit 1\n",
            pkill_script="#!/bin/sh\nkill -9 $$\n",
        )
        res = self.run_bc()
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertTrue(sentinel.exists(), "Signal-killed pkill must fail closed with zero modifications")

    def test_06_post_sigkill_survivor_aborts_exit_unsafe(self):
        sentinel = self.home / ".config/thorium/GrShaderCache/keep.bin"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text("untouched")

        install_passthrough_stubs(
            self.stubs,
            pgrep_script="#!/bin/sh\n[ \"$4\" = \"thorium-browser\" ] && exit 0 || exit 1\n",
            pkill_script="#!/bin/sh\nexit 0\n",
        )
        res = self.run_bc(stdin_text="y\n")
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("survived SIGKILL", res.stderr)
        self.assertTrue(sentinel.exists(), "SIGKILL survivor must abort with zero modifications")

    def test_07_stdin_drain_prevents_auto_answer(self):
        # Two stubborn processes: brave-browser (answer 'yyyyyyyyyyyyyyyy\n' -> killed),
        # then thorium-browser (answer 'n\n' -> user abort exit 1, NOT auto-killed).
        state_dir = self.tmp / "stubborn"
        state_dir.mkdir()
        (state_dir / "brave-browser").write_text("alive")
        (state_dir / "thorium-browser").write_text("alive")

        install_passthrough_stubs(
            self.stubs,
            pgrep_script=(
                "#!/bin/sh\n"
                f"[ -f \"{state_dir}/$4\" ] && exit 0 || exit 1\n"
            ),
            pkill_script=(
                "#!/bin/sh\n"
                f"if [ \"$1\" = \"-KILL\" ]; then rm -f \"{state_dir}/$5\"; fi\n"
                "exit 0\n"
            ),
        )
        res = self.run_bc(stdin_text="yyyyyyyyyyyyyyyy\nn\n")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertTrue((state_dir / "thorium-browser").exists(), "Excess 'y' bytes must be drained so second prompt reads 'n'")

    def test_08_chromium_root_vs_profile_caches_and_deep_clean(self):
        root = self.home / ".config/BraveSoftware/Brave-Browser"
        prof = root / "Default"
        guest_root = root / "Guest Profile"
        (guest_root / "junk.txt").parent.mkdir(parents=True)
        (guest_root / "junk.txt").write_text("bye")

        # Non-directory entry matching Profile* must be skipped safely
        (root / "ProfileFakeFile").write_text("not-a-dir")

        root_std = ["GrShaderCache", "ShaderCache"]
        root_deep = ["GraphiteDawnCache", "Crash Reports", "component_crx_cache",
                     "extensions_crx_cache", "Greaselion", "Local Traces"]
        prof_std = ["Cache", "GPUCache", "Code Cache", "Service Worker",
                    "DawnGraphiteCache", "DawnWebGPUCache"]
        prof_deep = ["DawnCache", "GraphiteDawnCache"]

        for d in root_std + root_deep:
            p = root / d / "f"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
        for d in prof_std + prof_deep:
            p = prof / d / "f"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")

        # Standard run
        res = self.run_bc()
        self.assertEqual(res.returncode, 0, res.stderr)
        for d in root_std:
            self.assertFalse((root / d).exists(), f"Root standard {d} should be removed")
        for d in prof_std:
            self.assertFalse((prof / d).exists(), f"Profile standard {d} should be removed")
        for d in root_deep:
            self.assertTrue((root / d).exists(), f"Root deep {d} should remain without -d")
        for d in prof_deep:
            self.assertTrue((prof / d).exists(), f"Profile deep {d} should remain without -d")
        self.assertTrue(guest_root.is_dir(), "Guest Profile directory itself must be kept")
        self.assertFalse((guest_root / "junk.txt").exists(), "Guest Profile contents must be cleared")
        self.assertTrue((root / "ProfileFakeFile").exists())

        # Deep-clean run
        res2 = self.run_bc(["--deep-clean"])
        self.assertEqual(res2.returncode, 0, res2.stderr)
        for d in root_deep:
            self.assertFalse((root / d).exists(), f"Root deep {d} should be removed with -d")
        for d in prof_deep:
            self.assertFalse((prof / d).exists(), f"Profile deep {d} should be removed with -d")

    def test_09_locked_wal_db_preserves_sidecars_and_committed_data(self):
        db = self.home / ".config/thorium/Default/History"
        make_sqlite_db(db, wal=True, bloat=False)

        # Pin an older WAL read snapshot FIRST so subsequent WAL frames cannot be
        # checkpointed past con_lock's read mark (ckpt_frames < log_frames / BUSY).
        con_lock = sqlite3.connect(str(db), isolation_level=None)
        con_lock.execute("BEGIN;")
        con_lock.execute("SELECT count(*) FROM items;").fetchone()

        con_commit = sqlite3.connect(str(db))
        con_commit.execute("PRAGMA wal_autocheckpoint=0;")
        con_commit.execute("INSERT INTO items (payload) VALUES ('wal-only-committed');")
        con_commit.commit()
        con_commit.close()

        wal_file = Path(str(db) + "-wal")
        self.assertTrue(wal_file.exists() and wal_file.stat().st_size > 0)

        try:
            res = self.run_bc()
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("WAL checkpoint incomplete", res.stderr)
            self.assertTrue(wal_file.exists(), "WAL sidecar must remain intact when checkpoint is blocked")
        finally:
            con_lock.close()

        # Verify committed WAL row survived intact
        verify = sqlite3.connect(str(db))
        rows = [r[0] for r in verify.execute("SELECT payload FROM items;").fetchall()]
        verify.close()
        self.assertIn("wal-only-committed", rows)

    def test_10_wal_fold_accounting_and_non_sqlite_header_guard(self):
        prof = self.home / ".config/thorium/Default"
        db = prof / "History"
        make_sqlite_db(db, wal=True, bloat=True)

        # Non-SQLite file placed at a CHROMIUM_DBS path
        fake_db = prof / "Web Data"
        fake_db.write_text("NOT A SQLITE DATABASE AT ALL")

        res = self.run_bc()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("(grew)", res.stdout, "WAL fold accounting must not falsely report +KB (grew)")
        self.assertIn("Skipping non-SQLite file", res.stderr)
        self.assertEqual(fake_db.read_text(), "NOT A SQLITE DATABASE AT ALL")
        self.assertFalse(Path(str(db) + "-wal").exists())
        self.assertFalse(Path(str(db) + "-shm").exists())

    def test_11_firefox_ini_path_before_isrelative_and_xdg_mozilla(self):
        abs_prof = self.tmp / "custom_ff_profile"
        make_sqlite_db(abs_prof / "places.sqlite", wal=True, bloat=True)
        (abs_prof / "cache2" / "entry").parent.mkdir(parents=True)
        (abs_prof / "cache2" / "entry").write_text("cached")

        ff_root = self.home / ".mozilla/firefox"
        ff_root.mkdir(parents=True)
        (ff_root / "profiles.ini").write_text(
            "[Profile0]\n"
            "Name=custom\n"
            f"Path={abs_prof}\n"
            "IsRelative=0\n",
            encoding="utf-8",
        )

        xdg_moz = self.home / ".cache/mozilla/firefox/junk"
        xdg_moz.parent.mkdir(parents=True)
        xdg_moz.write_text("trash")

        res = self.run_bc()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse((abs_prof / "cache2").exists(), "Absolute profile cache2 must be cleaned when Path= precedes IsRelative=0")
        self.assertFalse((self.home / ".cache/mozilla").exists(), "~/.cache/mozilla must be wiped")

    def test_12_symlink_safety_no_external_deletion(self):
        external_dir = self.tmp / "do_not_delete"
        external_dir.mkdir()
        external_file = external_dir / "precious.txt"
        external_file.write_text("safe")

        gpu_cache = self.home / ".config/thorium/Default/GPUCache"
        gpu_cache.mkdir(parents=True)
        os.symlink(external_dir, gpu_cache / "escape_link")

        shader_cache = self.home / ".config/thorium/ShaderCache"
        shader_cache.mkdir(parents=True)
        os.symlink(self.tmp / "does_not_exist_target", shader_cache / "broken_link")

        res = self.run_bc()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(gpu_cache.exists())
        self.assertFalse(shader_cache.exists())
        self.assertTrue(external_file.exists(), "External symlink target must NEVER be deleted")

    def test_13_multi_run_idempotency_and_integrity_check(self):
        db = self.home / ".config/thorium/Default/History"
        make_sqlite_db(db, wal=True, bloat=True)

        r1 = self.run_bc()
        r2 = self.run_bc()
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertFalse(Path(str(db) + "-wal").exists())
        self.assertFalse(Path(str(db) + "-shm").exists())

        con = sqlite3.connect(str(db))
        ic = con.execute("PRAGMA integrity_check;").fetchone()[0]
        con.close()
        self.assertEqual(ic, "ok")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(BraveCleanTestSuite)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)