#!/usr/bin/env python3
"""Comprehensive stdlib unittest regression suite for cflagctl."""

import base64
import hashlib
import importlib.machinery
import importlib.util
import argparse
import io
import json
import os
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

CFLAGCTL_PATH = Path(__file__).resolve().with_name("cflagctl")


def _load_cflagctl():
    loader = importlib.machinery.SourceFileLoader("cflagctl_mod", str(CFLAGCTL_PATH))
    spec = importlib.util.spec_from_loader("cflagctl_mod", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cflagctl = _load_cflagctl()

SAMPLE_CATALOG = {
    "supportedFeatures": [
        {
            "internal_name": "enable-single-toggle",
            "name": "Single Toggle Flag",
            "description": "A boolean flag without explicit options.",
        },
        {
            "internal_name": "enable-gpu-rasterization",
            "name": "GPU Rasterization",
            "description": "Use GPU to rasterize web content.",
            "options": [
                {"internal_name": "enable-gpu-rasterization@0", "description": "Default"},
                {"internal_name": "enable-gpu-rasterization@1", "description": "Enabled"},
                {"internal_name": "enable-gpu-rasterization@2", "description": "Disabled"},
            ],
        },
        {
            "internal_name": "ambig-flag",
            "name": "Ambiguous Labels Flag",
            "description": "Has duplicate option descriptions.",
            "options": [
                {"internal_name": "ambig-flag@0", "description": "Default"},
                {"internal_name": "ambig-flag@1", "description": "Custom"},
                {"internal_name": "ambig-flag@2", "description": "custom"},
            ],
        },
        {
            "internal_name": "numeric-label-flag",
            "name": "Numeric Label Flag",
            "description": "Has numeric option label.",
            "options": [
                {"internal_name": "numeric-label-flag@0", "description": "Default"},
                {"internal_name": "numeric-label-flag@1", "description": "2"},
                {"internal_name": "numeric-label-flag@2", "description": "4"},
            ],
        },
    ],
    "unsupportedFeatures": [
        {
            "internal_name": "mac-only-flag",
            "name": "Mac Only",
            "description": "Not supported on Linux.",
        }
    ],
}


# ─── MOCK RFC 6455 LOOPBACK WEBSOCKET SERVER ─────────────────────────────────

class MockWSServer:
    """Minimal loopback RFC 6455 WebSocket server for CDPClient framing tests."""

    def __init__(self, handler, family=socket.AF_INET, host="127.0.0.1"):
        self.handler = handler
        self.family = family
        self.host = host
        self.sock = socket.socket(family, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(4)
        self.sock.settimeout(5.0)
        self.received_pongs: list[bytes] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def ws_url(self) -> str:
        host_part = f"[{self.host}]" if ":" in self.host else self.host
        return f"ws://{host_part}:{self.port}/devtools/browser/test"

    def close(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    @staticmethod
    def build_server_frame(opcode: int, payload: bytes, fin: bool = True) -> bytes:
        b0 = (0x80 if fin else 0x00) | (opcode & 0x0F)
        n = len(payload)
        if n < 126:
            hdr = bytes([b0, n])
        elif n < 65536:
            hdr = bytes([b0, 126]) + struct.pack("!H", n)
        else:
            hdr = bytes([b0, 127]) + struct.pack("!Q", n)
        return hdr + payload

    @staticmethod
    def read_client_frame(conn: socket.socket) -> tuple[int, bytes]:
        def _exact(n: int) -> bytes:
            buf = bytearray()
            while len(buf) < n:
                chunk = conn.recv(n - len(buf))
                if not chunk:
                    raise EOFError("client closed")
                buf.extend(chunk)
            return bytes(buf)

        b0, b1 = _exact(2)
        opcode = b0 & 0x0F
        masked = (b1 >> 7) & 1
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack("!H", _exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _exact(8))[0]
        mask = _exact(4) if masked else None
        data = _exact(length)
        if mask:
            data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        return opcode, data

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            conn.settimeout(5.0)
            try:
                raw = b""
                while b"\r\n\r\n" not in raw:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                req_text = raw.decode("latin1")
                ws_key = ""
                for line in req_text.splitlines()[1:]:
                    if line.lower().startswith("sec-websocket-key:"):
                        ws_key = line.split(":", 1)[1].strip()
                accept = base64.b64encode(
                    hashlib.sha1((ws_key + cflagctl._WS_GUID).encode("ascii")).digest()
                ).decode("ascii")
                resp = (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                )
                conn.sendall(resp.encode("ascii"))
                self.handler(self, conn)
            except OSError:
                pass
            finally:
                conn.close()


# ─── 1. CDPClient RFC 6455 TESTS ─────────────────────────────────────────────

class TestCDPClient(unittest.TestCase):
    def test_small_medium_large_fragmented_and_ping_interleave(self):
        small_val = "ok"
        medium_val = "M" * 4000  # 126..65535B
        large_val = "L" * 70000  # >65535B

        def handler(srv: MockWSServer, conn: socket.socket):
            # 1) Small frame
            op, data = srv.read_client_frame(conn)
            req = json.loads(data.decode("utf-8"))
            msg = json.dumps({"id": req["id"], "result": {"v": small_val}}).encode("utf-8")
            conn.sendall(srv.build_server_frame(0x1, msg, fin=True))

            # 2) Medium frame
            op, data = srv.read_client_frame(conn)
            req = json.loads(data.decode("utf-8"))
            msg = json.dumps({"id": req["id"], "result": {"v": medium_val}}).encode("utf-8")
            conn.sendall(srv.build_server_frame(0x1, msg, fin=True))

            # 3) Large (>65535B) frame
            op, data = srv.read_client_frame(conn)
            req = json.loads(data.decode("utf-8"))
            msg = json.dumps({"id": req["id"], "result": {"v": large_val}}).encode("utf-8")
            conn.sendall(srv.build_server_frame(0x1, msg, fin=True))

            # 4) Fragmented text frame with Ping interleaved mid-fragment
            op, data = srv.read_client_frame(conn)
            req = json.loads(data.decode("utf-8"))
            msg = json.dumps({"id": req["id"], "result": {"v": "frag-complete"}}).encode("utf-8")
            mid = len(msg) // 2
            conn.sendall(srv.build_server_frame(0x1, msg[:mid], fin=False))
            conn.sendall(srv.build_server_frame(0x9, b"ping-body", fin=True))
            # Expect Pong before sending final continuation frame
            p_op, p_data = srv.read_client_frame(conn)
            if p_op == 0xA:
                srv.received_pongs.append(p_data)
            conn.sendall(srv.build_server_frame(0x0, msg[mid:], fin=True))

        srv = MockWSServer(handler)
        try:
            with cflagctl.CDPClient(srv.ws_url, timeout=5.0) as client:
                self.assertEqual(client.call("Test.small")["v"], small_val)
                self.assertEqual(client.call("Test.medium")["v"], medium_val)
                self.assertEqual(client.call("Test.large")["v"], large_val)
                self.assertEqual(client.call("Test.frag")["v"], "frag-complete")
            self.assertEqual(srv.received_pongs, [b"ping-body"])
        finally:
            srv.close()

    def test_ipv6_bracketed_url(self):
        try:
            srv = MockWSServer(
                lambda s, c: (
                    c.sendall(
                        s.build_server_frame(
                            0x1,
                            json.dumps(
                                {
                                    "id": json.loads(s.read_client_frame(c)[1])["id"],
                                    "result": {"ip": "v6"},
                                }
                            ).encode("utf-8"),
                        )
                    )
                ),
                family=socket.AF_INET6,
                host="::1",
            )
        except OSError:
            self.skipTest("IPv6 loopback ::1 unavailable in sandbox")
        try:
            self.assertTrue(srv.ws_url.startswith("ws://[::1]:"))
            with cflagctl.CDPClient(srv.ws_url, timeout=5.0) as client:
                self.assertEqual(client.call("Test.v6")["ip"], "v6")
        finally:
            srv.close()

    def test_wait_event_timeout_enforced(self):
        def handler(srv: MockWSServer, conn: socket.socket):
            time.sleep(1.5)

        srv = MockWSServer(handler)
        try:
            with cflagctl.CDPClient(srv.ws_url, timeout=10.0) as client:
                t0 = time.monotonic()
                with self.assertRaises(TimeoutError):
                    client.wait_event("Page.loadEventFired", timeout=0.2)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 1.0)
        finally:
            srv.close()

    def test_invalid_ws_url_rejected(self):
        with self.assertRaises(ValueError):
            cflagctl.CDPClient("http://127.0.0.1:9222/foo")


# ─── 2. INDEXING, RESOLUTION, STALE & APPLY ──────────────────────────────────

class TestIndexAndResolution(unittest.TestCase):
    def setUp(self):
        self.by_name, self.by_raw, self.unsupported = cflagctl.build_index(SAMPLE_CATALOG)

    def test_single_toggle_flag(self):
        feat = self.by_name["enable-single-toggle"]
        for val in ("Enabled", "enable", "1", "@1", "true", "on"):
            self.assertEqual(cflagctl.resolve_desired(feat, val), ("enable-single-toggle", "Enabled"))
        for val in ("Default", "disabled", "0", "@0", "false", "off"):
            self.assertEqual(cflagctl.resolve_desired(feat, val), (None, "Default"))
        with self.assertRaises(ValueError):
            cflagctl.resolve_desired(feat, "@2")

    def test_multi_option_flag(self):
        feat = self.by_name["enable-gpu-rasterization"]
        self.assertEqual(cflagctl.resolve_desired(feat, "@0"), (None, "Default"))
        self.assertEqual(cflagctl.resolve_desired(feat, "default"), (None, "Default"))
        self.assertEqual(
            cflagctl.resolve_desired(feat, "@2"),
            ("enable-gpu-rasterization@2", "Disabled"),
        )
        self.assertEqual(
            cflagctl.resolve_desired(feat, "enabled"),
            ("enable-gpu-rasterization@1", "Enabled"),
        )
        with self.assertRaises(ValueError):
            cflagctl.resolve_desired(feat, "@3")
        with self.assertRaises(ValueError):
            cflagctl.resolve_desired(feat, "Enab")  # no substring match

    def test_ambiguous_label_rejected_index_accepted(self):
        feat = self.by_name["ambig-flag"]
        with self.assertRaises(ValueError):
            cflagctl.resolve_desired(feat, "custom")
        self.assertEqual(cflagctl.resolve_desired(feat, "@2"), ("ambig-flag@2", "custom"))

    def test_current_labs_map_stale_and_unsupported(self):
        ls = {
            "browser": {
                "enabled_labs_experiments": [
                    "enable-single-toggle",
                    "enable-gpu-rasterization@1",
                    "mac-only-flag@1",
                    "expired-old-flag@1",
                    "enable-gpu-rasterization@9",
                ]
            }
        }
        active, stale = cflagctl.current_labs_map(ls, self.by_raw, self.unsupported)
        self.assertIn("enable-single-toggle", active)
        self.assertIn("enable-gpu-rasterization", active)
        self.assertIn("mac-only-flag@1 [UNSUPPORTED]", stale)
        self.assertIn("expired-old-flag@1 [STALE/EXPIRED]", stale)
        self.assertIn("enable-gpu-rasterization@9 [STALE/EXPIRED]", stale)

    def test_apply_changes_stale_modes_and_replace_default(self):
        ls = {
            "browser": {
                "enabled_labs_experiments": [
                    "enable-gpu-rasterization@1",
                    "expired-flag@1",
                ]
            }
        }
        # Default preserves stale
        new_list, summary = cflagctl.apply_changes(
            ls, self.by_name, {"enable-single-toggle": "Enabled"}, by_raw=self.by_raw
        )
        self.assertIn("expired-flag@1", new_list)
        self.assertIn("enable-single-toggle", new_list)
        self.assertEqual(len(summary), 1)

        # --prune-stale removes stale
        new_list, summary = cflagctl.apply_changes(
            ls, self.by_name, {}, prune_stale=True, by_raw=self.by_raw
        )
        self.assertEqual(new_list, ["enable-gpu-rasterization@1"])
        self.assertEqual(len(summary), 1)

        # --replace with explicit Default records removal in summary
        new_list, summary = cflagctl.apply_changes(
            ls,
            self.by_name,
            {"enable-gpu-rasterization": "Default"},
            replace_all=True,
            by_raw=self.by_raw,
        )
        self.assertEqual(new_list, [])
        self.assertEqual(len(summary), 2)


# ─── 3. PARSE CONF FILES ─────────────────────────────────────────────────────

class TestParseConfFiles(unittest.TestCase):
    def test_comments_quotes_duplicates_and_malformed(self):
        with tempfile.TemporaryDirectory() as td:
            conf = Path(td) / "thorium-flags.conf"
            conf.write_text(
                "# Header comment\n"
                "\n"
                '--ozone-platform=wayland --window-name="My Browser"\n'
                "--disable-features=FeatA\n"
                "--disable-features=FeatB\n"
                "--broken-quote='unterminated\n",
                encoding="utf-8",
            )
            found, warnings = cflagctl.parse_conf_files([conf, Path(td) / "missing.conf"])
            self.assertEqual(len(found), 1)
            _, tokens = found[0]
            self.assertIn("--ozone-platform=wayland", tokens)
            self.assertIn("--window-name=My Browser", tokens)
            self.assertTrue(any("malformed shell quoting" in w for w in warnings))
            self.assertTrue(any("repeated --disable-features=" in w for w in warnings))


# ─── 4. EXTRACT USER CLI FLAGS ───────────────────────────────────────────────

class TestExtractUserCliFlags(unittest.TestCase):
    def test_strip_labs_transients_urls_and_merge_features(self):
        raw = [
            "--ozone-platform=wayland",
            "--user-data-dir=/tmp/prof",
            "--profile-directory",
            "Profile 1",
            "--remote-debugging-port=9222",
            "--restart",
            "--enable-features=Alpha,Beta",
            "--flag-switches-begin",
            "--enable-gpu-rasterization",
            "--enable-features=FromLabsOnly",
            "--flag-switches-end",
            "--disable-features=OldA",
            "--disable-features=OldB,OldA",
            "--enable-features=Beta,Gamma",
            "--ozone-platform=wayland",  # duplicate
            "https://example.com/page",
            "--",
            "--after-double-dash-positional",
        ]
        got = cflagctl.extract_user_cli_flags(raw)
        self.assertEqual(
            got,
            [
                "--ozone-platform=wayland",
                "--enable-features=Alpha,Beta,Gamma",
                "--disable-features=OldA,OldB",
            ],
        )


# ─── 5. LOCK & PROCESS ISOLATION ─────────────────────────────────────────────

class TestLocksAndProcesses(unittest.TestCase):
    def test_stale_singleton_lock_allowed(self):
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td)
            os.symlink("host-99999999", prof / "SingletonLock")
            with mock.patch("os.kill", side_effect=ProcessLookupError), mock.patch.object(
                cflagctl, "scan_live_processes", return_value=[]
            ):
                cflagctl.assert_profile_closed(prof, {"thorium"}, prof)

    def test_live_pid_lock_aborts_exit_2(self):
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td)
            os.symlink(f"host-{os.getpid()}", prof / "SingletonLock")
            with mock.patch("os.kill", return_value=None), mock.patch.object(
                Path, "read_text", return_value="thorium-browser\n"
            ):
                buf = io.StringIO()
                with redirect_stderr(buf), self.assertRaises(SystemExit) as cm:
                    cflagctl.assert_profile_closed(prof, {"thorium"}, prof)
                self.assertEqual(cm.exception.code, 2)

    def test_eperm_lock_aborts_exit_2(self):
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td)
            os.symlink("host-1", prof / "SingletonLock")
            with mock.patch("os.kill", side_effect=PermissionError):
                buf = io.StringIO()
                with redirect_stderr(buf), self.assertRaises(SystemExit) as cm:
                    cflagctl.assert_profile_closed(prof, {"thorium"}, prof)
                self.assertEqual(cm.exception.code, 2)

    def test_profile_isolation_no_false_collision(self):
        default_prof = Path("/tmp/cflagctl-default-prof").resolve()
        other_prof = Path("/tmp/cflagctl-other-prof").resolve()

        class FakeEntry:
            def __init__(self, pid):
                self.name = str(pid)
                self.path = f"/proc/{pid}"

            def stat(self):
                return mock.Mock(st_uid=os.getuid())

        # Simulate a live browser running with NO --user-data-dir (so it uses default_prof)
        def fake_read_text(self, *a, **kw):
            if str(self) == "/proc/4242/comm":
                return "thorium\n"
            raise FileNotFoundError

        def fake_read_bytes(self):
            if str(self) == "/proc/4242/cmdline":
                return b"/opt/thorium/thorium\x00--ozone-platform=wayland\x00"
            raise FileNotFoundError

        with mock.patch("os.scandir", return_value=[FakeEntry(4242)]), mock.patch.object(
            Path, "read_text", fake_read_text
        ), mock.patch.object(Path, "read_bytes", fake_read_bytes):
            # Scanning other_prof must NOT match the default-profile process
            self.assertEqual(
                cflagctl.scan_live_processes({"thorium"}, other_prof, default_prof), []
            )
            # Scanning default_prof MUST match it
            hits = cflagctl.scan_live_processes({"thorium"}, default_prof, default_prof)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0][0], 4242)


# ─── 6. ATOMIC WRITE, SET/APPLY/RESET, EXPORT ROUND-TRIP & IDEMPOTENCY ──────

class TestStateMutationsAndIdempotency(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.profile = self.root / "profile"
        self.profile.mkdir()
        self.ls_path = self.profile / "Local State"
        self.ls_path.write_text(
            json.dumps(
                {
                    "unrelated_key": {"keep": True},
                    "browser": {"enabled_labs_experiments": []},
                }
            ),
            encoding="utf-8",
        )
        os.chmod(self.ls_path, 0o600)
        self.fake_bin = self.root / "fake-thorium"
        self.fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(self.fake_bin, 0o755)
        self.backup_root = self.root / "state" / "cflagctl" / "backups"
        self.spec = {
            "bins": [str(self.fake_bin)],
            "profile": self.profile,
            "confs": [self.root / "thorium-flags.conf"],
            "comms": {"thorium"},
        }

    def tearDown(self):
        self.td.cleanup()

    def test_set_preserves_keys_mode_backups_and_run2_idempotent(self):
        ns = mock.Mock(pairs=["enable-gpu-rasterization=@1", "enable-single-toggle=Enabled"])
        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl, "load_catalog", return_value=SAMPLE_CATALOG
        ), mock.patch.object(cflagctl, "scan_live_processes", return_value=[]):
            out1 = io.StringIO()
            with redirect_stdout(out1):
                cflagctl.cmd_set(ns, "thorium", self.fake_bin, self.profile, self.spec)
            self.assertIn("Updated Local State", out1.getvalue())

            # Check unrelated key preserved and mode 0600 preserved
            data = json.loads(self.ls_path.read_text(encoding="utf-8"))
            self.assertEqual(data["unrelated_key"], {"keep": True})
            self.assertEqual(
                data["browser"]["enabled_labs_experiments"],
                ["enable-gpu-rasterization@1", "enable-single-toggle"],
            )
            self.assertEqual(stat.S_IMODE(self.ls_path.stat().st_mode), 0o600)
            backups_after_1 = list((self.backup_root / "thorium").iterdir())
            self.assertEqual(len(backups_after_1), 1)
            mtime_after_1 = self.ls_path.stat().st_mtime_ns

            # Run #2 with identical args: zero writes, zero new backups
            out2 = io.StringIO()
            with redirect_stdout(out2):
                cflagctl.cmd_set(ns, "thorium", self.fake_bin, self.profile, self.spec)
            self.assertIn("Already in sync", out2.getvalue())
            self.assertEqual(self.ls_path.stat().st_mtime_ns, mtime_after_1)
            self.assertEqual(len(list((self.backup_root / "thorium").iterdir())), 1)

    def test_export_then_apply_dry_run_zero_diffs_even_with_ambiguous_or_numeric_labels(self):
        self.ls_path.write_text(
            json.dumps(
                {
                    "browser": {
                        "enabled_labs_experiments": [
                            "enable-single-toggle",
                            "enable-gpu-rasterization@2",
                            "ambig-flag@2",
                            "numeric-label-flag@1",
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(cflagctl, "load_catalog", return_value=SAMPLE_CATALOG):
            exp_out = io.StringIO()
            with redirect_stdout(exp_out):
                cflagctl.cmd_export(mock.Mock(include_origins=False, dry_run=False, yes=True), self.fake_bin, self.profile)
            manifest_path = self.root / "manifest.json"
            manifest_path.write_text(exp_out.getvalue(), encoding="utf-8")

            apply_out = io.StringIO()
            ns = mock.Mock(
                manifest=str(manifest_path),
                replace=False,
                prune_stale=False,
                dry_run=True,
                include_origins=False,
            )
            with redirect_stdout(apply_out):
                cflagctl.cmd_apply(ns, "thorium", self.fake_bin, self.profile, self.spec)
            self.assertIn("Already in sync (0 diffs).", apply_out.getvalue())

    def test_corrupt_local_state_fails_closed_exit_2(self):
        self.ls_path.write_text("{corrupt json", encoding="utf-8")
        buf = io.StringIO()
        with redirect_stderr(buf), self.assertRaises(SystemExit) as cm:
            cflagctl.read_local_state(self.profile)
        self.assertEqual(cm.exception.code, 2)

    def test_reset_clears_labs_and_is_idempotent(self):
        self.ls_path.write_text(
            json.dumps(
                {
                    "browser": {
                        "enabled_labs_experiments": ["enable-single-toggle"],
                        "origin_list_flags": {"k": "v"},
                    }
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[]
        ):
            out1 = io.StringIO()
            with redirect_stdout(out1):
                cflagctl.cmd_reset(
                    mock.Mock(include_origins=False, dry_run=False, yes=True), "thorium", self.profile, self.spec
                )
            data = json.loads(self.ls_path.read_text(encoding="utf-8"))
            self.assertEqual(data["browser"]["enabled_labs_experiments"], [])
            self.assertEqual(data["browser"]["origin_list_flags"], {"k": "v"})

            # Run #2: no-op
            out2 = io.StringIO()
            with redirect_stdout(out2):
                cflagctl.cmd_reset(
                    mock.Mock(include_origins=False, dry_run=False, yes=True), "thorium", self.profile, self.spec
                )
            self.assertIn("already has no flag overrides", out2.getvalue())


# ─── 7. EDIT PREFS ───────────────────────────────────────────────────────────

class TestEditPrefs(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.profile = self.root / "profile"
        (self.profile / "Default").mkdir(parents=True)
        (self.profile / "GrShaderCache").mkdir(parents=True)
        (self.profile / "Crash Reports").mkdir(parents=True)
        self.prefs = self.profile / "Default" / "Preferences"
        self.prefs.write_text(json.dumps({"browser": {"a": 1}}), encoding="utf-8")
        os.chmod(self.prefs, 0o600)
        self.backup_root = self.root / "state" / "cflagctl" / "backups"
        self.spec = {
            "bins": [],
            "profile": self.profile,
            "confs": [],
            "comms": {"thorium"},
        }

    def tearDown(self):
        self.td.cleanup()

    def test_edit_prefs_rejects_live_lock_exit_2(self):
        with mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[(1234, "thorium", [])]
        ):
            buf = io.StringIO()
            with redirect_stderr(buf), self.assertRaises(SystemExit) as cm:
                cflagctl.cmd_edit_prefs(
                    mock.Mock(subprofile="Default"), "thorium", self.profile, self.spec
                )
            self.assertEqual(cm.exception.code, 2)

    def test_edit_prefs_filters_non_profiles_and_rejects_invalid_json(self):
        bad_editor = self.root / "bad-editor.sh"
        bad_editor.write_text('#!/bin/sh\necho "{not json" > "$1"\n', encoding="utf-8")
        os.chmod(bad_editor, 0o755)
        original_bytes = self.prefs.read_bytes()

        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[]
        ), mock.patch.dict(os.environ, {"EDITOR": str(bad_editor), "VISUAL": ""}), mock.patch(
            "builtins.input", return_value="n"
        ):
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                # Passing subprofile=None must auto-select "Default" (ignoring GrShaderCache & Crash Reports)
                cflagctl.cmd_edit_prefs(
                    mock.Mock(subprofile=None), "thorium", self.profile, self.spec
                )
            self.assertNotEqual(cm.exception.code, 0)
            self.assertEqual(self.prefs.read_bytes(), original_bytes)

    def test_edit_prefs_valid_edit_writes_atomically_with_backup_and_mode(self):
        good_editor = self.root / "good-editor.sh"
        good_editor.write_text(
            '#!/bin/sh\nprintf \'{"browser":{"a":2}}\' > "$1"\n', encoding="utf-8"
        )
        os.chmod(good_editor, 0o755)

        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[]
        ), mock.patch.dict(os.environ, {"EDITOR": str(good_editor), "VISUAL": ""}):
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                cflagctl.cmd_edit_prefs(
                    mock.Mock(subprofile=None), "thorium", self.profile, self.spec
                )
            self.assertIn("HMAC-checked", err.getvalue())
            self.assertEqual(json.loads(self.prefs.read_text(encoding="utf-8")), {"browser": {"a": 2}})
            self.assertEqual(stat.S_IMODE(self.prefs.stat().st_mode), 0o600)
            backups = list((self.backup_root / "thorium" / "Default").iterdir())
            self.assertEqual(len(backups), 1)


# ─── 8. DUMP-CONF & CLI EXIT CODE CONTRACT ───────────────────────────────────

class TestDumpConfAndCLI(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.profile = self.root / "profile"
        self.profile.mkdir()
        self.conf_path = self.root / "thorium-flags.conf"
        self.backup_root = self.root / "state" / "cflagctl" / "backups"
        self.spec = {
            "bins": [],
            "profile": self.profile,
            "confs": [self.conf_path],
            "comms": {"thorium"},
        }
        self.live_args = [
            "--ozone-platform=wayland",
            "--enable-features=A",
            "--flag-switches-begin",
            "--enable-gpu-rasterization",
            "--flag-switches-end",
            "--enable-features=B",
            "--user-data-dir=/tmp/x",
            "https://example.com",
        ]

    def tearDown(self):
        self.td.cleanup()

    def test_dump_conf_stdout_and_file_idempotency(self):
        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[(777, "thorium", self.live_args)]
        ):
            # --stdout mode
            s_out = io.StringIO()
            with redirect_stdout(s_out):
                cflagctl.cmd_dump_conf(mock.Mock(stdout=True, out=None), "thorium", self.profile, self.spec)
            self.assertIn("--ozone-platform=wayland", s_out.getvalue())
            self.assertIn("--enable-features=A,B", s_out.getvalue())
            self.assertNotIn("--enable-gpu-rasterization", s_out.getvalue())
            self.assertFalse(self.conf_path.exists())

            # Existing conf -> backup + atomic replace
            self.conf_path.write_text("--old-flag\n", encoding="utf-8")
            f_out1 = io.StringIO()
            f_err1 = io.StringIO()
            with redirect_stdout(f_out1), redirect_stderr(f_err1):
                cflagctl.cmd_dump_conf(mock.Mock(stdout=False, out=None), "thorium", self.profile, self.spec)
            self.assertIn("Wrote 2 deduplicated CLI flags", f_out1.getvalue())
            self.assertEqual(len(list((self.backup_root / "thorium").iterdir())), 1)

            # Run #2: byte-identical flags -> no rewrite, no second backup
            content_run1 = self.conf_path.read_text(encoding="utf-8")
            f_out2 = io.StringIO()
            with redirect_stdout(f_out2):
                cflagctl.cmd_dump_conf(mock.Mock(stdout=False, out=None), "thorium", self.profile, self.spec)
            self.assertIn("Already in sync", f_out2.getvalue())
            self.assertEqual(self.conf_path.read_text(encoding="utf-8"), content_run1)
            self.assertEqual(len(list((self.backup_root / "thorium").iterdir())), 1)

    def test_cli_usage_error_exits_1_not_2(self):
        proc = subprocess.run(
            [sys.executable, str(CFLAGCTL_PATH), "--invalid-arg"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 1)

    def test_extract_catalog_cleans_up_proc_and_tmpdir_on_early_exit(self):
        bad_bin = self.root / "crash-browser"
        bad_bin.write_text("#!/bin/sh\necho 'boom' >&2\nexit 1\n", encoding="utf-8")
        os.chmod(bad_bin, 0o755)
        before = set(Path(tempfile.gettempdir()).glob("cflagctl-sync.*"))
        with self.assertRaises(RuntimeError):
            cflagctl.extract_catalog(bad_bin)
        after = set(Path(tempfile.gettempdir()).glob("cflagctl-sync.*"))
        self.assertEqual(after - before, set())


    def test_backup_file_same_second_collision_no_overwrite(self):
        src_file = self.root / "sample.json"
        src_file.write_text("v1", encoding="utf-8")
        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl.time, "strftime", return_value="20270101-120000"
        ):
            b1 = cflagctl.backup_file(src_file, "thorium")
            src_file.write_text("v2", encoding="utf-8")
            b2 = cflagctl.backup_file(src_file, "thorium")
        self.assertNotEqual(b1, b2)
        self.assertEqual(b1.read_text(encoding="utf-8"), "v1")
        self.assertEqual(b2.read_text(encoding="utf-8"), "v2")

    def test_extract_catalog_kills_hanging_proc_group_and_cleans_tmpdir(self):
        hang_bin = self.root / "hang-browser"
        hang_bin.write_text("#!/bin/sh\nsleep 30 &\nsleep 30\n", encoding="utf-8")
        os.chmod(hang_bin, 0o755)
        before = set(Path(tempfile.gettempdir()).glob("cflagctl-sync.*"))
        # Patch monotonic to trigger deadline quickly after spawn
        real_mono = time.monotonic
        calls = {"n": 0}
        def fast_mono():
            calls["n"] += 1
            return real_mono() + (20.0 if calls["n"] > 2 else 0.0)
        with mock.patch.object(cflagctl.time, "monotonic", side_effect=fast_mono):
            with self.assertRaises(TimeoutError):
                cflagctl.extract_catalog(hang_bin)
        after = set(Path(tempfile.gettempdir()).glob("cflagctl-sync.*"))
        self.assertEqual(after - before, set())


class TestV11RawElfBinaryPriority(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def _make_exec(self, name: str, content: bytes) -> Path:
        f = self.root / name
        f.write_bytes(content)
        os.chmod(f, 0o755)
        return f

    def test_browsers_raw_elf_first_ordering(self):
        self.assertEqual(cflagctl.BROWSERS["thorium"]["bins"][0], "/opt/thorium-browser/thorium")
        self.assertEqual(cflagctl.BROWSERS["thorium"]["bins"][1], "/opt/thorium-browser/thorium-browser")
        self.assertEqual(cflagctl.BROWSERS["chromium"]["bins"][0], "/usr/lib/chromium/chromium")
        self.assertEqual(cflagctl.BROWSERS["brave"]["bins"][0], "/opt/brave-bin/brave")
        self.assertEqual(cflagctl.BROWSERS["chrome"]["bins"][0], "/opt/google/chrome/chrome")

    def test_resolve_binary_prefers_elf_over_earlier_wrapper(self):
        wrapper = self._make_exec("chromium-wrapper", b"#!/bin/sh\nexec /usr/lib/chromium/chromium \"$@\"\n")
        elf = self._make_exec("chromium-elf", b"\x7fELF\x02\x01\x01\x00")
        patched = dict(cflagctl.BROWSERS)
        patched["chromium"] = dict(cflagctl.BROWSERS["chromium"], bins=[str(wrapper), str(elf)])
        err = io.StringIO()
        with mock.patch.object(cflagctl, "BROWSERS", patched), redirect_stderr(err):
            chosen = cflagctl.resolve_binary("chromium", None)
        self.assertEqual(chosen, elf.resolve())
        self.assertEqual(err.getvalue(), "")

    def test_resolve_binary_falls_back_to_wrapper_with_warning(self):
        wrapper = self._make_exec("thorium-wrapper", b"#!/bin/sh\nexit 0\n")
        patched = dict(cflagctl.BROWSERS)
        patched["thorium"] = dict(cflagctl.BROWSERS["thorium"], bins=[str(wrapper)])
        err = io.StringIO()
        with mock.patch.object(cflagctl, "BROWSERS", patched), redirect_stderr(err):
            chosen = cflagctl.resolve_binary("thorium", None)
        self.assertEqual(chosen, wrapper.resolve())
        self.assertIn("wrapper", err.getvalue().lower())

    def test_resolve_binary_explicit_override_honored(self):
        wrapper = self._make_exec("custom-wrapper", b"#!/bin/sh\nexit 0\n")
        elf = self._make_exec("custom-elf", b"\x7fELF\x02\x01\x01\x00")
        err1 = io.StringIO()
        with redirect_stderr(err1):
            c1 = cflagctl.resolve_binary("thorium", str(wrapper))
        self.assertEqual(c1, wrapper.resolve())
        self.assertIn("wrapper", err1.getvalue().lower())

        err2 = io.StringIO()
        with redirect_stderr(err2):
            c2 = cflagctl.resolve_binary("thorium", str(elf))
        self.assertEqual(c2, elf.resolve())
        self.assertEqual(err2.getvalue(), "")


class TestV11Layer2AndConflicts(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.profile = self.root / "profile"
        self.profile.mkdir()
        self.fake_bin = self.root / "thorium-elf"
        self.fake_bin.write_bytes(b"\x7fELF\x02\x01\x01\x00")
        os.chmod(self.fake_bin, 0o755)
        self.sys_conf = self.root / "etc-thorium-flags.conf"
        self.user_conf = self.root / "user-thorium-flags.conf"
        self.spec = {
            "bins": [str(self.fake_bin)],
            "profile": self.profile,
            "system_confs": [self.sys_conf],
            "confs": [self.user_conf],
            "comms": {"thorium"},
        }
        self.catalog = {
            "supportedFeatures": [
                {
                    "internal_name": "enable-gpu-rasterization",
                    "name": "GPU rasterization",
                    "description": "Use GPU",
                    "options": [
                        {"description": "Default", "internal_name": "enable-gpu-rasterization@0"},
                        {"description": "Enabled", "internal_name": "enable-gpu-rasterization@1"},
                    ],
                }
            ],
            "unsupportedFeatures": [],
        }

    def tearDown(self):
        self.td.cleanup()

    def test_browsers_define_readonly_system_confs_separate_from_user_confs(self):
        for key in ("thorium", "chromium", "brave", "chrome"):
            self.assertEqual(
                cflagctl.BROWSERS[key]["system_confs"],
                [Path(f"/etc/{key}-flags.conf")],
            )
            self.assertTrue(
                str(cflagctl.BROWSERS[key]["confs"][0]).startswith(str(cflagctl.CONFIG_ROOT))
            )

    def test_detect_conflicts_clean_baseline(self):
        active = {"enable-gpu-rasterization": {"label": "Enabled", "raw": "enable-gpu-rasterization@1", "index": 1}}
        confs = [(self.user_conf, ["--ozone-platform=wayland", "--enable-features=VaapiVideoDecoder"])]
        live = [(100, "thorium", ["--ozone-platform=wayland", "--enable-features=VaapiVideoDecoder", "--flag-switches-begin", "--enable-gpu-rasterization", "--flag-switches-end"])]
        self.assertEqual(cflagctl.detect_conflicts(active, confs, live), [])

    def test_detect_conflicts_all_four_codes(self):
        # 1. FEATURE_OVERLAP_CONF (across sys + user conf)
        confs = [
            (self.sys_conf, ["--enable-features=VaapiVideoDecoder,UseOzonePlatform"]),
            (self.user_conf, ["--disable-features=VaapiVideoDecoder"]),
        ]
        res1 = cflagctl.detect_conflicts({}, confs, [])
        self.assertEqual([c["code"] for c in res1], ["FEATURE_OVERLAP_CONF"])
        self.assertEqual(res1[0]["severity"], "warning")

        # 2. FEATURE_OVERLAP_LIVE
        live_overlap = [(101, "thorium", ["--enable-features=WebGPU", "--disable-features=WebGPU"])]
        res2 = cflagctl.detect_conflicts({}, [], live_overlap)
        self.assertEqual([c["code"] for c in res2], ["FEATURE_OVERLAP_LIVE"])

        # 3. CONF_LIVE_DRIFT
        confs_drift = [(self.user_conf, ["--ozone-platform=wayland", "--ignore-gpu-blocklist"])]
        live_drift = [(102, "thorium", ["--ozone-platform=wayland"])]
        res3 = cflagctl.detect_conflicts({}, confs_drift, live_drift)
        self.assertEqual([c["code"] for c in res3], ["CONF_LIVE_DRIFT"])
        self.assertIn("--ignore-gpu-blocklist", res3[0]["message"])

        # 4. LABS_LIVE_DRIFT
        active = {"enable-gpu-rasterization": {"label": "Enabled", "raw": "enable-gpu-rasterization@1", "index": 1}}
        live_nolabs = [(103, "thorium", ["--ozone-platform=wayland"])]
        res4 = cflagctl.detect_conflicts(active, [], live_nolabs)
        self.assertEqual([c["code"] for c in res4], ["LABS_LIVE_DRIFT"])

    def test_cmd_enum_includes_system_conf_and_conflicts_json_and_text(self):
        self.sys_conf.write_text("--ozone-platform=wayland\n", encoding="utf-8")
        self.user_conf.write_text("--ignore-gpu-blocklist\n", encoding="utf-8")
        (self.profile / "Local State").write_text(
            json.dumps({"browser": {"enabled_labs_experiments": ["enable-gpu-rasterization@1"]}}),
            encoding="utf-8",
        )
        live = [(99999999, "thorium", ["--ozone-platform=wayland", "--no-experiments"])]
        with mock.patch.object(cflagctl, "load_catalog", return_value=self.catalog), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=live
        ):
            # JSON output
            out_json = io.StringIO()
            with redirect_stdout(out_json):
                cflagctl.cmd_enum(
                    argparse.Namespace(all=False, sync=False, json=True),
                    self.fake_bin,
                    self.profile,
                    self.spec,
                )
            data = json.loads(out_json.getvalue())
            conf_keys = list(data["conf_files"].keys())
            self.assertEqual(conf_keys, [str(self.sys_conf), str(self.user_conf)])
            codes = {c["code"] for c in data["conflicts"]}
            self.assertIn("CONF_LIVE_DRIFT", codes)
            self.assertIn("LABS_LIVE_DRIFT", codes)

            # Text output with conflicts
            out_txt = io.StringIO()
            with redirect_stdout(out_txt):
                cflagctl.cmd_enum(
                    argparse.Namespace(all=False, sync=False, json=False),
                    self.fake_bin,
                    self.profile,
                    self.spec,
                )
            txt = out_txt.getvalue()
            self.assertIn("=== CROSS-LAYER CONFLICTS ===", txt)
            self.assertIn("CONF_LIVE_DRIFT", txt)
            self.assertIn("LABS_LIVE_DRIFT", txt)

        # Clean text output omits conflict banner
        with mock.patch.object(cflagctl, "load_catalog", return_value=self.catalog), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[]
        ):
            out_clean = io.StringIO()
            with redirect_stdout(out_clean):
                cflagctl.cmd_enum(
                    argparse.Namespace(all=False, sync=False, json=False),
                    self.fake_bin,
                    self.profile,
                    self.spec,
                )
            self.assertNotIn("=== CROSS-LAYER CONFLICTS ===", out_clean.getvalue())


class TestV11SandboxSafeDumpConf(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.default_profile = self.root / "default-profile"
        self.sandbox_profile = self.root / "thorium-sandbox"
        self.default_profile.mkdir()
        self.sandbox_profile.mkdir()
        self.default_conf = self.root / "thorium-flags.conf"
        self.backup_root = self.root / "backups"
        self.spec = {
            "bins": [],
            "profile": self.default_profile,
            "system_confs": [],
            "confs": [self.default_conf],
            "comms": {"thorium"},
        }
        self.live_args = [
            "/opt/thorium-browser/thorium-browser",
            "--ozone-platform=wayland",
            "--enable-features=VaapiVideoDecoder",
        ]

    def tearDown(self):
        self.td.cleanup()

    def test_non_default_profile_without_stdout_or_out_fails_closed_exit_1(self):
        self.default_conf.write_text("--original-flag\n", encoding="utf-8")
        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[(301, "thorium", self.live_args)]
        ):
            with self.assertRaises(SystemExit) as ctx:
                cflagctl.cmd_dump_conf(
                    argparse.Namespace(stdout=False, out=None),
                    "thorium",
                    self.sandbox_profile,
                    self.spec,
                )
        msg = str(ctx.exception)
        self.assertIn("--stdout", msg)
        self.assertIn("--out", msg)
        self.assertEqual(self.default_conf.read_text(encoding="utf-8"), "--original-flag\n")

    def test_stdout_and_out_mutually_exclusive_exit_1(self):
        custom_out = self.root / "custom.conf"
        with self.assertRaises(SystemExit):
            cflagctl.cmd_dump_conf(
                argparse.Namespace(stdout=True, out=str(custom_out)),
                "thorium",
                self.default_profile,
                self.spec,
            )
        proc = subprocess.run(
            [sys.executable, str(CFLAGCTL_PATH), "dump-conf", "--stdout", "--out", str(custom_out)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("not allowed with argument", proc.stderr)

    def test_non_default_profile_with_out_writes_atomically_backups_and_is_idempotent(self):
        custom_out = self.root / "sandbox-flags.conf"
        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[(302, "thorium", self.live_args)]
        ):
            out1 = io.StringIO()
            with redirect_stdout(out1):
                cflagctl.cmd_dump_conf(
                    argparse.Namespace(stdout=False, out=str(custom_out)),
                    "thorium",
                    self.sandbox_profile,
                    self.spec,
                )
            self.assertTrue(custom_out.is_file())
            self.assertFalse(self.default_conf.exists())
            first_text = custom_out.read_text(encoding="utf-8")
            self.assertIn("--ozone-platform=wayland", first_text)

            # Run #2: identical flags -> idempotent no-op, no backup created
            out2 = io.StringIO()
            with redirect_stdout(out2):
                cflagctl.cmd_dump_conf(
                    argparse.Namespace(stdout=False, out=str(custom_out)),
                    "thorium",
                    self.sandbox_profile,
                    self.spec,
                )
            self.assertIn("Already in sync", out2.getvalue())
            self.assertEqual(custom_out.read_text(encoding="utf-8"), first_text)
            self.assertFalse((self.backup_root / "thorium").exists())

        # Subsequent change -> creates backup
        new_live = ["/opt/thorium-browser/thorium-browser", "--ozone-platform=wayland", "--ignore-gpu-blocklist"]
        with mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", self.backup_root), mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[(302, "thorium", new_live)]
        ):
            out3 = io.StringIO()
            err3 = io.StringIO()
            with redirect_stdout(out3), redirect_stderr(err3):
                cflagctl.cmd_dump_conf(
                    argparse.Namespace(stdout=False, out=str(custom_out)),
                    "thorium",
                    self.sandbox_profile,
                    self.spec,
                )
            self.assertEqual(len(list((self.backup_root / "thorium").iterdir())), 1)
            self.assertIn("--ignore-gpu-blocklist", custom_out.read_text(encoding="utf-8"))

    def test_non_default_profile_with_stdout_succeeds_without_writing_disk(self):
        with mock.patch.object(
            cflagctl, "scan_live_processes", return_value=[(303, "thorium", self.live_args)]
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                cflagctl.cmd_dump_conf(
                    argparse.Namespace(stdout=True, out=None),
                    "thorium",
                    self.sandbox_profile,
                    self.spec,
                )
        self.assertIn("--ozone-platform=wayland", out.getvalue())
        self.assertFalse(self.default_conf.exists())


class TestV11OriginListManifestRoundTrip(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.profile = self.root / "profile"
        self.profile.mkdir()
        self.backup_root = self.root / "backups"
        self.fake_bin = self.root / "thorium-elf"
        self.fake_bin.write_bytes(b"\x7fELF\x02\x01\x01\x00")
        os.chmod(self.fake_bin, 0o755)
        self.spec = {
            "bins": [str(self.fake_bin)],
            "profile": self.profile,
            "system_confs": [],
            "confs": [self.root / "thorium-flags.conf"],
            "comms": {"thorium"},
        }
        self.catalog = {
            "supportedFeatures": [
                {
                    "internal_name": "enable-gpu-rasterization",
                    "name": "GPU rasterization",
                    "description": "Use GPU",
                    "options": [
                        {"description": "Default", "internal_name": "enable-gpu-rasterization@0"},
                        {"description": "Enabled", "internal_name": "enable-gpu-rasterization@1"},
                    ],
                }
            ],
            "unsupportedFeatures": [],
        }

    def tearDown(self):
        self.td.cleanup()

    def test_export_include_origins_toggle_and_round_trip_dry_run_zero_diffs(self):
        (self.profile / "Local State").write_text(
            json.dumps(
                {
                    "browser": {
                        "enabled_labs_experiments": ["enable-gpu-rasterization@1"],
                        "origin_list_flags": {
                            "unsafely-treat-insecure-origin-as-secure": "http://localhost:8080"
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(cflagctl, "load_catalog", return_value=self.catalog):
            # Without --include-origins
            out_no = io.StringIO()
            with redirect_stdout(out_no):
                cflagctl.cmd_export(
                    argparse.Namespace(include_origins=False), self.fake_bin, self.profile
                )
            m_no = json.loads(out_no.getvalue())
            self.assertEqual(m_no["schema"], "cflagctl/v1")
            self.assertNotIn("origin_list_flags", m_no)

            # With --include-origins
            out_yes = io.StringIO()
            with redirect_stdout(out_yes):
                cflagctl.cmd_export(
                    argparse.Namespace(include_origins=True), self.fake_bin, self.profile
                )
            m_yes = json.loads(out_yes.getvalue())
            self.assertEqual(m_yes["schema"], "cflagctl/v1")
            self.assertEqual(
                m_yes["origin_list_flags"],
                {"unsafely-treat-insecure-origin-as-secure": "http://localhost:8080"},
            )

            # Round-trip apply --include-origins --dry-run -> 0 diffs
            m_path = self.root / "manifest.json"
            m_path.write_text(json.dumps(m_yes), encoding="utf-8")
            out_apply = io.StringIO()
            with redirect_stdout(out_apply):
                cflagctl.cmd_apply(
                    argparse.Namespace(
                        manifest=str(m_path),
                        replace=True,
                        prune_stale=False,
                        dry_run=True,
                        include_origins=True,
                    ),
                    "thorium",
                    self.fake_bin,
                    self.profile,
                    self.spec,
                )
            self.assertIn("0 diffs", out_apply.getvalue())

    def test_apply_include_origins_writes_idempotently_and_preserves_when_omitted(self):
        m_path = self.root / "manifest.json"
        m_path.write_text(
            json.dumps(
                {
                    "schema": "cflagctl/v1",
                    "labs": {"enable-gpu-rasterization": "Enabled"},
                    "origin_list_flags": {"unsafely-treat-insecure-origin-as-secure": "http://127.0.0.1:9000"},
                }
            ),
            encoding="utf-8",
        )
        # Seed profile with existing origin_list_flags
        (self.profile / "Local State").write_text(
            json.dumps(
                {
                    "browser": {
                        "enabled_labs_experiments": [],
                        "origin_list_flags": {"existing-origin-flag": "http://keep.local"},
                    }
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(cflagctl, "load_catalog", return_value=self.catalog), mock.patch.object(
            cflagctl, "STATE_BACKUP_ROOT", self.backup_root
        ), mock.patch.object(cflagctl, "assert_profile_closed"):
            # Apply WITHOUT --include-origins preserves existing origin_list_flags
            out0 = io.StringIO()
            with redirect_stdout(out0):
                cflagctl.cmd_apply(
                    argparse.Namespace(
                        manifest=str(m_path),
                        replace=True,
                        prune_stale=False,
                        dry_run=False,
                        include_origins=False,
                    ),
                    "thorium",
                    self.fake_bin,
                    self.profile,
                    self.spec,
                )
            ls_after_0 = json.loads((self.profile / "Local State").read_text(encoding="utf-8"))
            self.assertEqual(
                ls_after_0["browser"]["origin_list_flags"],
                {"existing-origin-flag": "http://keep.local"},
            )

            # Apply WITH --include-origins --replace updates origin_list_flags
            out1 = io.StringIO()
            with redirect_stdout(out1):
                cflagctl.cmd_apply(
                    argparse.Namespace(
                        manifest=str(m_path),
                        replace=True,
                        prune_stale=False,
                        dry_run=False,
                        include_origins=True,
                    ),
                    "thorium",
                    self.fake_bin,
                    self.profile,
                    self.spec,
                )
            ls_after_1 = json.loads((self.profile / "Local State").read_text(encoding="utf-8"))
            self.assertEqual(
                ls_after_1["browser"]["origin_list_flags"],
                {"unsafely-treat-insecure-origin-as-secure": "http://127.0.0.1:9000"},
            )
            backups_count = len(list((self.backup_root / "thorium").iterdir()))

            # Run #2: idempotent no-op, no extra backup
            out2 = io.StringIO()
            with redirect_stdout(out2):
                cflagctl.cmd_apply(
                    argparse.Namespace(
                        manifest=str(m_path),
                        replace=True,
                        prune_stale=False,
                        dry_run=False,
                        include_origins=True,
                    ),
                    "thorium",
                    self.fake_bin,
                    self.profile,
                    self.spec,
                )
            self.assertIn("0 diffs", out2.getvalue())
            self.assertEqual(len(list((self.backup_root / "thorium").iterdir())), backups_count)

    def test_apply_include_origins_rejects_non_dict_origin_list_flags(self):
        bad_m = self.root / "bad-manifest.json"
        bad_m.write_text(
            json.dumps({"schema": "cflagctl/v1", "labs": {}, "origin_list_flags": ["not-a-dict"]}),
            encoding="utf-8",
        )
        ls_path = self.profile / "Local State"
        ls_path.write_text(json.dumps({"browser": {"enabled_labs_experiments": []}}), encoding="utf-8")
        with mock.patch.object(cflagctl, "load_catalog", return_value=self.catalog):
            with self.assertRaises(SystemExit) as ctx:
                cflagctl.cmd_apply(
                    argparse.Namespace(
                        manifest=str(bad_m),
                        replace=False,
                        prune_stale=False,
                        dry_run=False,
                        include_origins=True,
                    ),
                    "thorium",
                    self.fake_bin,
                    self.profile,
                    self.spec,
                )
        self.assertIn("origin_list_flags", str(ctx.exception))
        self.assertEqual(json.loads(ls_path.read_text(encoding="utf-8")), {"browser": {"enabled_labs_experiments": []}})


class TestV11TuiAndThoriumElfMitigations(unittest.TestCase):
    def setUp(self):
        self.by_name = {
            "z-default-flag": {
                "internal_name": "z-default-flag",
                "name": "Z Default Flag",
                "description": "A long description that should never be cut mid-word when rendered in the TUI list view or truncated inside the preview pane.",
                "options": [
                    {"description": "Default", "internal_name": "z-default-flag@0"},
                    {"description": "Enabled", "internal_name": "z-default-flag@1"},
                    {"description": "Disabled", "internal_name": "z-default-flag@2"},
                ],
            },
            "a-enabled-flag": {
                "internal_name": "a-enabled-flag",
                "name": "A Enabled Flag",
                "description": "Active enabled override.",
                "options": [
                    {"description": "Default", "internal_name": "a-enabled-flag@0"},
                    {"description": "Enabled", "internal_name": "a-enabled-flag@1"},
                ],
            },
            "m-disabled-flag": {
                "internal_name": "m-disabled-flag",
                "name": "M Disabled Flag",
                "description": "Active disabled override.",
                "options": [
                    {"description": "Default", "internal_name": "m-disabled-flag@0"},
                    {"description": "Enabled", "internal_name": "m-disabled-flag@1"},
                    {"description": "Disabled", "internal_name": "m-disabled-flag@2"},
                ],
            },
            "b-staged-flag": {
                "internal_name": "b-staged-flag",
                "name": "B Staged Flag",
                "description": "Staged override with\ttab and\nnewline.",
                "options": [
                    {"description": "Default", "internal_name": "b-staged-flag@0"},
                    {"description": "Enabled", "internal_name": "b-staged-flag@1"},
                ],
            },
        }
        self.active = {
            "a-enabled-flag": {"label": "Enabled", "raw": "a-enabled-flag@1", "index": 1},
            "m-disabled-flag": {"label": "Disabled", "raw": "m-disabled-flag@2", "index": 2},
        }
        self.staged = {"b-staged-flag": "@1"}

    def test_tui_rows_sort_staged_then_active_then_default_with_aligned_columns_and_full_preview(self):
        rows = cflagctl._format_tui_rows(self.by_name, self.active, self.staged)
        self.assertEqual(len(rows), 4)

        # Field 1 is exact flag name; order must be staged -> active (alpha) -> default (alpha)
        names = [r.split("\t")[0] for r in rows]
        self.assertEqual(names, ["b-staged-flag", "a-enabled-flag", "m-disabled-flag", "z-default-flag"])

        # Each row has exactly 5 tab-separated fields (no raw tabs/newlines leaking from descriptions)
        for r in rows:
            self.assertNotIn("\n", r)
            parts = r.split("\t")
            self.assertEqual(len(parts), 5)

        # WCAG 2.1 AA truecolor ANSI tokens (no low-contrast raw dim)
        self.assertIn(cflagctl._C_STAGED, rows[0].split("\t")[1])
        self.assertIn("STAGED:Enabled", rows[0].split("\t")[1])
        self.assertIn(cflagctl._C_ENABLED, rows[1].split("\t")[1])
        self.assertIn(cflagctl._C_DISABLED, rows[2].split("\t")[1])
        self.assertIn(cflagctl._C_DEFAULT, rows[3].split("\t")[1])
        self.assertNotIn("\033[2m", rows[3].split("\t")[1])

        # Preview field (field 5) preserves full untruncated description + options
        preview_z = rows[3].split("\t")[4]
        self.assertIn("truncated inside the preview pane.", preview_z)
        self.assertIn("@2 Disabled", preview_z)

        # Word-boundary truncation in list column (field 4): no mid-word cut
        summary_z = rows[3].split("\t")[3]
        self.assertFalse(summary_z.endswith("editin"))


    def test_tui_expired_boilerplate_compacted_in_list_but_preserved_in_preview(self):
        exp_by_name = {
            "cco": {
                "internal_name": "cco",
                "name": "CCO Edits",
                "description": "NOTE: THIS FLAG IS EXPIRED AND MAY STOP FUNCTIONING OR BE REMOVED SOON! Enables CCO editing.",
                "options": [{"description": "Default"}, {"description": "Enabled"}],
            }
        }
        rows = cflagctl._format_tui_rows(exp_by_name, {}, {})
        parts = rows[0].split("\t")
        self.assertIn("[EXP]", parts[3])
        self.assertIn("Enables CCO editing.", parts[3])
        self.assertNotIn("MAY STOP FUNCTIONING", parts[3])
        self.assertIn("NOTE: THIS FLAG IS EXPIRED", parts[4])

    def test_tui_options_mark_current_selection(self):
        opts = cflagctl._format_tui_options(self.by_name["m-disabled-flag"], "Disabled")
        self.assertEqual(len(opts), 3)
        self.assertIn("*", opts[2])
        self.assertNotIn("*", opts[0])



class TestV11CodeReviewHardening(unittest.TestCase):
    """Regression tests for Axis 1 & Axis 2 code-review findings."""

    def test_cdp_handshake_rejects_missing_accept_header(self):
        import socket as _sock
        import threading as _threading

        srv = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
        srv.setsockopt(_sock.SOL_SOCKET, _sock.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)

        def _serve():
            conn, _ = srv.accept()
            try:
                conn.recv(4096)
                conn.sendall(
                    b"HTTP/1.1 101 Switching Protocols\r\n"
                    b"Upgrade: websocket\r\n"
                    b"Connection: Upgrade\r\n\r\n"
                )
            finally:
                conn.close()
                srv.close()

        t = _threading.Thread(target=_serve, daemon=True)
        t.start()
        try:
            with self.assertRaises(RuntimeError) as ctx:
                cflagctl.CDPClient(f"ws://127.0.0.1:{port}/devtools/page/1", timeout=2.0)
            self.assertIn("Sec-WebSocket-Accept", str(ctx.exception))
        finally:
            t.join(timeout=2.0)

    def test_non_dict_origin_list_flags_fails_closed_exit_2(self):
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td)
            (prof / "Local State").write_text(
                json.dumps({"browser": {"origin_list_flags": ["bad"]}}),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stderr(buf):
                with self.assertRaises(SystemExit) as cm:
                    cflagctl.read_local_state(prof)
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("origin_list_flags", buf.getvalue())

    def test_tui_ctrl_r_resets_active_and_pops_staged_only(self):
        catalog = {
            "supportedFeatures": [
                {
                    "internal_name": "active-flag",
                    "name": "Active Flag",
                    "description": "Currently enabled",
                    "is_default": True,
                    "options": [
                        {"internal_name": "active-flag@0", "description": "Default", "selected": True},
                        {"internal_name": "active-flag@1", "description": "Enabled", "selected": False},
                        {"internal_name": "active-flag@2", "description": "Disabled", "selected": False},
                    ],
                },
                {
                    "internal_name": "default-flag",
                    "name": "Default Flag",
                    "description": "At default",
                    "is_default": True,
                    "options": [
                        {"internal_name": "default-flag@0", "description": "Default", "selected": True},
                        {"internal_name": "default-flag@1", "description": "Enabled", "selected": False},
                        {"internal_name": "default-flag@2", "description": "Disabled", "selected": False},
                    ],
                },
            ]
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "profile"
            prof.mkdir()
            (prof / "Local State").write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["active-flag@1"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            spec = {"comms": ["thorium"], "profile": prof, "confs": [], "system_confs": []}

            # Sequence:
            # 1) Select default-flag -> pick Enabled (stages it)
            # 2) Press ctrl-r on default-flag -> pops staged-only entry
            # 3) Press ctrl-r on active-flag -> stages Default
            # 4) Press ESC (rc=130) -> exits loop and applies staged Default
            fzf_responses = [
                mock.Mock(returncode=0, stdout="\ndefault-flag\t[Default]\tdefault-flag\tdesc\tprev\n"),
                mock.Mock(returncode=0, stdout="@1\tEnabled\n"),
                mock.Mock(returncode=0, stdout="ctrl-r\ndefault-flag\t[STAGED: Enabled]\tdefault-flag\tdesc\tprev\n"),
                mock.Mock(returncode=0, stdout="ctrl-r\nactive-flag\t[Enabled]\tactive-flag\tdesc\tprev\n"),
                mock.Mock(returncode=130, stdout=""),
            ]
            out_buf = io.StringIO()
            with (
                mock.patch.object(cflagctl.shutil, "which", return_value="/usr/bin/fzf"),
                mock.patch.object(cflagctl, "load_catalog", return_value=catalog),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch.object(cflagctl.subprocess, "run", side_effect=fzf_responses),
                mock.patch("builtins.input", return_value="y"),
                redirect_stdout(out_buf),
            ):
                cflagctl.cmd_tui(mock.Mock(sync=False), "thorium", fake_bin, prof, spec)

            updated = json.loads((prof / "Local State").read_text(encoding="utf-8"))
            self.assertEqual(updated["browser"]["enabled_labs_experiments"], [])
            self.assertIn("active-flag", out_buf.getvalue())
            self.assertNotIn("default-flag", out_buf.getvalue())




class TestV11OneShotAudit(unittest.TestCase):
    """Tests for `cflagctl audit` one-shot baseline + profile + conflict audit."""

    def _fixture(self, root: Path):
        prof = root / "profile"
        prof.mkdir()
        (prof / "Local State").write_text(
            json.dumps({
                "browser": {
                    "enabled_labs_experiments": [
                        "mv2-flag@1",
                        "exp-flag@2",
                        "ghost-stale@1",
                    ],
                    "origin_list_flags": {"unsafely-treat-insecure-origin-as-secure": "http://127.0.0.1"},
                }
            }),
            encoding="utf-8",
        )
        catalog = {
            "supportedFeatures": [
                {
                    "internal_name": "mv2-flag",
                    "name": "MV2 Flag",
                    "description": "Allow legacy extensions",
                    "is_default": True,
                    "options": [
                        {"internal_name": "mv2-flag@0", "description": "Default", "selected": True},
                        {"internal_name": "mv2-flag@1", "description": "Enabled", "selected": False},
                        {"internal_name": "mv2-flag@2", "description": "Disabled", "selected": False},
                    ],
                },
                {
                    "internal_name": "exp-flag",
                    "name": "Expired Flag",
                    "description": "NOTE: THIS FLAG IS EXPIRED AND MAY STOP FUNCTIONING. Old sync flag",
                    "is_default": True,
                    "options": [
                        {"internal_name": "exp-flag@0", "description": "Default", "selected": True},
                        {"internal_name": "exp-flag@1", "description": "Enabled", "selected": False},
                        {"internal_name": "exp-flag@2", "description": "Disabled", "selected": False},
                    ],
                },
            ]
        }
        conf = root / "thorium-flags.conf"
        conf.write_text("--enable-features=FooFeat\n--disable-features=FooFeat\n", encoding="utf-8")
        fake_bin = root / "thorium"
        fake_bin.write_bytes(b"\x7fELFfake")
        spec = {"comms": ["thorium"], "profile": prof, "confs": [conf], "system_confs": []}
        return prof, catalog, fake_bin, spec

    def test_audit_text_reports_baseline_active_expired_stale_and_conflicts(self):
        with tempfile.TemporaryDirectory() as td:
            prof, catalog, fake_bin, spec = self._fixture(Path(td))
            buf = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=catalog),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf),
            ):
                cflagctl.cmd_audit(mock.Mock(sync=False, json=False, out_dir=None), fake_bin, prof, spec)
            out_text = buf.getvalue()
            self.assertIn("1. DEFAULT BASELINE", out_text)
            self.assertIn("Enabled  (1): mv2-flag", out_text)
            self.assertIn("Disabled (1): exp-flag", out_text)
            self.assertIn("ghost-stale@1", out_text)
            self.assertIn("FEATURE_OVERLAP_CONF", out_text)
            self.assertIn("3 ISSUE(S) FOUND", out_text)

    def test_audit_json_and_out_dir_write_all_three_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof, catalog, fake_bin, spec = self._fixture(root)
            out_dir = root / "saved"
            buf = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=catalog),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf),
            ):
                cflagctl.cmd_audit(mock.Mock(sync=False, json=True, out_dir=str(out_dir)), fake_bin, prof, spec)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["audit"]["status"], "ISSUES_FOUND")
            self.assertEqual(payload["audit"]["active_expired"], ["exp-flag"])
            self.assertEqual(payload["audit"]["stale_entries"], ["ghost-stale@1 [STALE/EXPIRED]"])
            self.assertTrue((out_dir / "default-profile.json").is_file())
            self.assertTrue((out_dir / "my-profile.json").is_file())
            self.assertTrue((out_dir / "audit.json").is_file())
            self.assertEqual(json.loads((out_dir / "default-profile.json").read_text())["labs"], {})

    def test_audit_clean_profile_reports_clean_verdict(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "empty"
            prof.mkdir()
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            spec = {"comms": ["thorium"], "profile": prof, "confs": [], "system_confs": []}
            catalog = {"supportedFeatures": [{"internal_name": "a", "name": "A", "description": "desc", "is_default": True}]}
            buf = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=catalog),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf),
            ):
                cflagctl.cmd_audit(mock.Mock(sync=False, json=False, out_dir=None), fake_bin, prof, spec)
            self.assertIn("CLEAN (0 issues)", buf.getvalue())




class TestV11LiveHostAuditFixes(unittest.TestCase):
    """Regression tests for child-PID filtering, Linux mtime drift oracle, and mid-string expired detection."""

    def test_detect_conflicts_ignores_chromium_child_processes(self):
        active = {"enable-drdc": {"label": "Disabled", "raw": "enable-drdc@2", "index": 2}}
        live = [
            (8408, "thorium", ["/opt/thorium-browser/thorium", "--ozone-platform=wayland", "--flag-switches-begin"]),
            (8457, "thorium", ["/opt/thorium-browser/thorium", "--type=renderer"]),
            (8458, "thorium", ["/opt/thorium-browser/thorium", "--type=gpu-process"]),
            (8460, "thorium", ["/opt/thorium-browser/thorium", "--type=utility"]),
            (8491, "thorium", ["/opt/thorium-browser/thorium", "--type=zygote"]),
        ]
        res = cflagctl.detect_conflicts(active, [], live)
        self.assertEqual(res, [])

    def test_detect_conflicts_flags_no_experiments_safe_mode(self):
        active = {"enable-drdc": {"label": "Disabled", "raw": "enable-drdc@2", "index": 2}}
        live = [(8408, "thorium", ["/opt/thorium-browser/thorium", "--no-experiments"])]
        res = cflagctl.detect_conflicts(active, [], live)
        self.assertEqual([c["code"] for c in res], ["LABS_LIVE_DRIFT"])
        self.assertIn("--no-experiments", res[0]["message"])

    def test_detect_conflicts_ignores_chromium_periodic_local_state_mtime_writes(self):
        import os as _os
        active = {"enable-drdc": {"label": "Disabled", "raw": "enable-drdc@2", "index": 2}}
        my_pid = _os.getpid()
        live = [(my_pid, "thorium", ["/opt/thorium-browser/thorium", "--ozone-platform=wayland"])]
        with tempfile.TemporaryDirectory() as td:
            ls_file = Path(td) / "Local State"
            ls_file.write_text("{}", encoding="utf-8")
            proc_mtime = Path(f"/proc/{my_pid}").stat().st_mtime
            # Older Local State -> 0 drift
            _os.utime(ls_file, (proc_mtime - 60, proc_mtime - 60))
            self.assertEqual(cflagctl.detect_conflicts(active, [], live, local_state_path=ls_file), [])
            # Newer Local State (Chromium periodic session/metrics write) -> MUST NOT false-positive
            _os.utime(ls_file, (proc_mtime + 60, proc_mtime + 60))
            self.assertEqual(cflagctl.detect_conflicts(active, [], live, local_state_path=ls_file), [])

    def test_detect_conflicts_ignores_extended_chromium_helper_flags(self):
        active = {"enable-drdc": {"label": "Disabled", "raw": "enable-drdc@2", "index": 2}}
        live = [
            (8408, "thorium", ["/opt/thorium-browser/thorium", "--ozone-platform=wayland", "--flag-switches-begin"]),
            (8457, "thorium", ["/opt/thorium-browser/thorium", "--type", "renderer"]),
            (8458, "thorium", ["/opt/thorium-browser/thorium", "--crashpad-handler"]),
            (8460, "thorium", ["/opt/thorium-browser/thorium", "--utility-sub-type=network.mojom.NetworkService"]),
            (8491, "thorium", ["/opt/thorium-browser/thorium", "--renderer-client-id=4"]),
            (8503, "thorium", ["/opt/thorium-browser/thorium", "--service-sandbox-type=network"]),
        ]
        self.assertEqual(cflagctl.detect_conflicts(active, [], live), [])

    def test_scan_live_processes_filters_ppid_children_and_prefers_singleton_lock(self):
        import os as _os
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td) / "thorium"
            prof.mkdir()
            (prof / "SingletonLock").symlink_to("theworkpc-8408")

            uid = _os.getuid()
            fake_entries = [
                SimpleNamespace(name="8408", path="/proc/8408", stat=lambda: SimpleNamespace(st_uid=uid)),
                SimpleNamespace(name="8457", path="/proc/8457", stat=lambda: SimpleNamespace(st_uid=uid)),
                SimpleNamespace(name="8458", path="/proc/8458", stat=lambda: SimpleNamespace(st_uid=uid)),
            ]
            fake_files = {
                "/proc/8408/comm": "thorium\n",
                "/proc/8457/comm": "thorium\n",
                "/proc/8458/comm": "thorium\n",
                "/proc/8408/status": "Name:\tthorium\nPPid:\t1\n",
                "/proc/8457/status": "Name:\tthorium\nPPid:\t8408\n",
                "/proc/8458/status": "Name:\tthorium\nPPid:\t8457\n",
            }
            fake_cmds = {
                "/proc/8408/cmdline": f"/opt/thorium-browser/thorium\x00--user-data-dir={prof}\x00".encode(),
                "/proc/8457/cmdline": f"/opt/thorium-browser/thorium\x00--user-data-dir={prof}\x00".encode(),
                "/proc/8458/cmdline": f"/opt/thorium-browser/thorium\x00--user-data-dir={prof}\x00--crashpad-handler\x00".encode(),
            }
            orig_read_text = Path.read_text
            orig_read_bytes = Path.read_bytes

            def mock_read_text(self_p, *a, **kw):
                s = str(self_p)
                if s in fake_files:
                    return fake_files[s]
                return orig_read_text(self_p, *a, **kw)

            def mock_read_bytes(self_p, *a, **kw):
                s = str(self_p)
                if s in fake_cmds:
                    return fake_cmds[s]
                return orig_read_bytes(self_p, *a, **kw)

            with mock.patch("os.scandir", return_value=fake_entries), \
                 mock.patch.object(Path, "read_text", mock_read_text), \
                 mock.patch.object(Path, "read_bytes", mock_read_bytes):
                res = cflagctl.scan_live_processes({"thorium"}, prof, prof)
            self.assertEqual([pid for pid, _, _ in res], [8408])

    def test_expired_regex_matches_mid_description_notice(self):
        catalog = {
            "supportedFeatures": [
                {
                    "internal_name": "cco",
                    "name": "CCO",
                    "description": "CCO Edits - NOTE: THIS FLAG IS EXPIRED AND MAY STOP FUNCTIONING OR BE REMOVED SOON! Enables CCO editing",
                    "is_default": True,
                }
            ]
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            spec = {"comms": ["thorium"], "profile": prof, "confs": [], "system_confs": []}
            buf = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=catalog),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf),
            ):
                cflagctl.cmd_audit(mock.Mock(sync=False, json=True, out_dir=None), fake_bin, prof, spec)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["baseline"]["expired_in_catalog"], 1)



class TestV12IntentAndAdjudication(unittest.TestCase):
    def _sample_catalog(self):
        return {
            "supportedFeatures": [
                {
                    "internal_name": "wayland-ui-scaling",
                    "name": "Wayland UI scaling",
                    "description": "Enable Wayland UI scaling.",
                    "options": [
                        {"internal_name": "wayland-ui-scaling@0", "description": "Default", "selected": True},
                        {"internal_name": "wayland-ui-scaling@1", "description": "Enabled", "selected": False},
                        {"internal_name": "wayland-ui-scaling@2", "description": "Disabled", "selected": False},
                    ],
                },
                {
                    "internal_name": "enable-drdc",
                    "name": "Enable DrDc",
                    "description": "Enable display compositor threading.",
                    "options": [
                        {"internal_name": "enable-drdc@0", "description": "Default", "selected": True},
                        {"internal_name": "enable-drdc@1", "description": "Enabled", "selected": False},
                        {"internal_name": "enable-drdc@2", "description": "Disabled", "selected": False},
                    ],
                },
                {
                    "internal_name": "allow-legacy-mv2-extensions",
                    "name": "Allow legacy MV2 extensions",
                    "description": "Allow legacy MV2 extensions.",
                    "options": [
                        {"internal_name": "allow-legacy-mv2-extensions@0", "description": "Default", "selected": True},
                        {"internal_name": "allow-legacy-mv2-extensions@1", "description": "Enabled", "selected": False},
                        {"internal_name": "allow-legacy-mv2-extensions@2", "description": "Disabled", "selected": False},
                    ],
                },
                {
                    "internal_name": "custom-ntp",
                    "name": "Custom NTP",
                    "description": "Unclassified custom NTP flag.",
                    "options": [
                        {"internal_name": "custom-ntp@0", "description": "Default", "selected": True},
                        {"internal_name": "custom-ntp@1", "description": "Enabled", "selected": False},
                        {"internal_name": "custom-ntp@2", "description": "Disabled", "selected": False},
                    ],
                },
                {
                    "internal_name": "ozone-platform-hint",
                    "name": "Preferred Ozone platform",
                    "description": "Selects the preferred platform backend.",
                    "options": [
                        {"internal_name": "ozone-platform-hint@0", "description": "Default", "selected": True},
                        {"internal_name": "ozone-platform-hint@1", "description": "X11", "selected": False},
                        {"internal_name": "ozone-platform-hint@2", "description": "Wayland", "selected": False},
                    ],
                },
            ]
        }

    def test_intent_absent_forces_facts_only_and_show_json(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            intent_path = root / "intent.json"
            ledger_path = root / "decisions.json"
            prof = root / "prof"
            prof.mkdir()
            (prof / "Local State").write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["wayland-ui-scaling@1"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}

            buf_show = io.StringIO()
            with redirect_stdout(buf_show):
                cflagctl.cmd_intent(mock.Mock(intent_cmd="show", intent=str(intent_path), json=True))
            show_payload = json.loads(buf_show.getvalue())
            self.assertEqual(show_payload["status"], "NO_INTENT_DECLARED")
            self.assertIsNone(show_payload["intent"])

            buf_audit = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf_audit),
            ):
                cflagctl.cmd_audit(
                    mock.Mock(
                        sync=False,
                        json=True,
                        out_dir=None,
                        intent=str(intent_path),
                        ledger=str(ledger_path),
                        fail_on_drift=False,
                        fail_on_pending=False,
                    ),
                    fake_bin,
                    prof,
                    spec,
                )
            rep = json.loads(buf_audit.getvalue())
            self.assertEqual(rep["intent_status"], "NONE_FACTS_ONLY")
            self.assertEqual(rep["adjudication"]["counts"]["unadjudicated"], 1)
            self.assertEqual(rep["adjudication"]["goal_alignment_counts"]["UNCLASSIFIED"], 1)

    def test_intent_init_cli_persists_and_non_tty_without_flags_fails_fast(self):
        with tempfile.TemporaryDirectory() as td:
            intent_path = Path(td) / "intent.json"
            # Non-TTY with no posture flags -> exit 1
            args_empty = mock.Mock(
                intent_cmd="init",
                intent=str(intent_path),
                non_interactive=True,
                display_server=None,
                gpu_mode=None,
                mv2_extensions=None,
                autofill_passwords=None,
                cast_media=None,
                on_device_ai=None,
                notes=None,
            )
            with self.assertRaises(SystemExit) as cm:
                cflagctl.cmd_intent(args_empty)
            self.assertNotEqual(cm.exception.code, 0)
            self.assertFalse(intent_path.exists())

            # CLI posture flags -> writes valid intent.json
            args_ok = mock.Mock(
                intent_cmd="init",
                intent=str(intent_path),
                non_interactive=True,
                display_server="wayland",
                gpu_mode="software",
                mv2_extensions="required",
                autofill_passwords="disabled",
                cast_media="disabled",
                on_device_ai="disabled",
                notes="theworkpc Hyprland + SwiftShader",
            )
            with redirect_stdout(io.StringIO()):
                cflagctl.cmd_intent(args_ok)
            loaded = cflagctl.load_intent(intent_path)
            self.assertEqual(loaded["postures"]["display_server"], "wayland")
            self.assertEqual(loaded["postures"]["gpu_mode"], "software")
            self.assertEqual(loaded["notes"], "theworkpc Hyprland + SwiftShader")

    def test_host_context_probe_and_intent_override_precedence(self):
        confs = [(Path("/tmp/thorium-flags.conf"), ["--use-angle=swiftshader", "--ozone-platform=wayland"])]
        with mock.patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland"}, clear=False):
            ctx_probe = cflagctl.probe_host_context(confs, intent=None)
            self.assertEqual(ctx_probe["display_server"], {"value": "wayland", "source": "host_probe"})
            self.assertEqual(ctx_probe["gpu_mode"], {"value": "software", "source": "host_probe"})

            intent = {"host_overrides": {"display_server": "x11", "gpu_mode": "hardware"}}
            ctx_override = cflagctl.probe_host_context(confs, intent=intent)
            self.assertEqual(ctx_override["display_server"], {"value": "x11", "source": "intent_override"})
            self.assertEqual(ctx_override["gpu_mode"], {"value": "hardware", "source": "intent_override"})

    def test_goal_alignment_posture_rules_pinned_flags_and_unclassified(self):
        intent = cflagctl.validate_intent_doc(
            {
                "schema": "cflagctl-intent/v1",
                "postures": {
                    "display_server": "wayland",
                    "gpu_mode": "software",
                    "mv2_extensions": "required",
                    "autofill_passwords": "disabled",
                    "cast_media": "disabled",
                    "on_device_ai": "disabled",
                },
                "pinned_flags": {
                    "custom-ntp": {"desired": "Enabled", "reason": "operator pinned"}
                },
            }
        )
        self.assertEqual(cflagctl.evaluate_goal_alignment("wayland-ui-scaling", "Enabled", intent)["status"], "ALIGNED")
        self.assertEqual(cflagctl.evaluate_goal_alignment("ozone-platform-hint", "Wayland", intent)["status"], "ALIGNED")
        self.assertEqual(cflagctl.evaluate_goal_alignment("ozone-platform-hint", "X11", intent)["status"], "CONFLICTS_WITH_GOAL")
        self.assertEqual(cflagctl.evaluate_goal_alignment("enable-drdc", "Disabled", intent)["status"], "ALIGNED")
        self.assertEqual(cflagctl.evaluate_goal_alignment("enable-drdc", "Enabled", intent)["status"], "CONFLICTS_WITH_GOAL")
        self.assertEqual(cflagctl.evaluate_goal_alignment("allow-legacy-mv2-extensions", "Enabled", intent)["status"], "ALIGNED")
        self.assertEqual(cflagctl.evaluate_goal_alignment("custom-ntp", "Enabled", intent)["status"], "ALIGNED")
        self.assertEqual(cflagctl.evaluate_goal_alignment("custom-ntp", "Disabled", intent)["status"], "CONFLICTS_WITH_GOAL")
        self.assertEqual(cflagctl.evaluate_goal_alignment("totally-unknown-flag", "Enabled", intent)["status"], "UNCLASSIFIED")

    def test_adjudicate_non_tty_fails_fast_without_from_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            (prof / "Local State").write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["wayland-ui-scaling@1"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}
            fake_stdin = mock.Mock(isatty=mock.Mock(return_value=False))
            fake_stdout = mock.Mock(isatty=mock.Mock(return_value=False))
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch.object(sys, "stdout", fake_stdout),
                self.assertRaises(SystemExit) as cm,
            ):
                cflagctl.cmd_adjudicate(
                    mock.Mock(
                        sync=False,
                        intent=str(root / "intent.json"),
                        ledger=str(root / "decisions.json"),
                        re_review=False,
                        only="pending",
                        from_ledger=None,
                    ),
                    fake_bin,
                    prof,
                    spec,
                )
            self.assertIn("requires an interactive TTY", str(cm.exception))

    def test_adjudicate_interactive_resume_saves_progress_on_quit(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            (prof / "Local State").write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@2", "wayland-ui-scaling@1"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            ledger_path = root / "decisions.json"
            spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}

            fake_stdin = mock.Mock(isatty=mock.Mock(return_value=True))
            fake_stdout = mock.Mock(isatty=mock.Mock(return_value=True))
            # Flag 1 (enable-drdc): Keep; Flag 2 (wayland-ui-scaling): Quit
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch.object(sys, "stdout", fake_stdout),
                mock.patch("builtins.input", side_effect=["k", "q"]),
            ):
                cflagctl.cmd_adjudicate(
                    mock.Mock(
                        sync=False,
                        intent=str(root / "intent.json"),
                        ledger=str(ledger_path),
                        re_review=False,
                        only="pending",
                        from_ledger=None,
                    ),
                    fake_bin,
                    prof,
                    spec,
                )
            ledger = cflagctl.load_ledger(ledger_path)
            entries = ledger["profiles"][str(prof.resolve())]["entries"]
            self.assertIn("enable-drdc", entries)
            self.assertEqual(entries["enable-drdc"]["verdict"], "KEEP")
            self.assertNotIn("wayland-ui-scaling", entries)

            # Run #2: skips enable-drdc (already settled), walks only wayland-ui-scaling
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch.object(sys, "stdout", fake_stdout),
                mock.patch("builtins.input", side_effect=["r"]),
            ):
                cflagctl.cmd_adjudicate(
                    mock.Mock(
                        sync=False,
                        intent=str(root / "intent.json"),
                        ledger=str(ledger_path),
                        re_review=False,
                        only="pending",
                        from_ledger=None,
                    ),
                    fake_bin,
                    prof,
                    spec,
                )
            ledger2 = cflagctl.load_ledger(ledger_path)
            entries2 = ledger2["profiles"][str(prof.resolve())]["entries"]
            self.assertEqual(entries2["wayland-ui-scaling"]["verdict"], "REVERT")
            self.assertEqual(entries2["wayland-ui-scaling"]["target_state"], "Default")

    def test_drift_invalidation_and_fail_on_drift_exit_1(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            ls_path = prof / "Local State"
            ls_path.write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@2"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            ledger_path = root / "decisions.json"
            batch_path = root / "batch.json"
            batch_path.write_text(
                json.dumps({"enable-drdc": {"verdict": "KEEP", "reason": "pinned disabled"}}),
                encoding="utf-8",
            )
            spec = {"comms": {"python3", "thorium"}, "profile": prof, "confs": [], "system_confs": []}

            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(io.StringIO()),
            ):
                cflagctl.cmd_adjudicate(
                    mock.Mock(
                        sync=False,
                        intent=str(root / "intent.json"),
                        ledger=str(ledger_path),
                        re_review=False,
                        only="pending",
                        from_ledger=str(batch_path),
                    ),
                    fake_bin,
                    prof,
                    spec,
                )

            # External mutation flips enable-drdc from Disabled (@2) to Enabled (@1)
            ls_path.write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@1"]}}),
                encoding="utf-8",
            )

            buf = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf),
                self.assertRaises(SystemExit) as cm,
            ):
                cflagctl.cmd_audit(
                    mock.Mock(
                        sync=False,
                        json=True,
                        out_dir=None,
                        intent=str(root / "intent.json"),
                        ledger=str(ledger_path),
                        fail_on_drift=True,
                        fail_on_pending=False,
                    ),
                    fake_bin,
                    prof,
                    spec,
                )
            self.assertEqual(cm.exception.code, 1)
            rep = json.loads(buf.getvalue())
            self.assertEqual(rep["adjudication"]["drifted"], ["enable-drdc"])

    def test_apply_decisions_scoped_mutations_skips_untouched_and_idempotent_run2(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            ls_path = prof / "Local State"
            # 5 flags:
            # - enable-drdc@2 -> KEEP (untouched)
            # - wayland-ui-scaling@1 -> REVERT (removed -> Default)
            # - ozone-platform-hint@1 (X11) -> SET Wayland (@2)
            # - allow-legacy-mv2-extensions@1 -> DEFER (untouched)
            # - custom-ntp@1 -> UNADJUDICATED (untouched)
            ls_path.write_text(
                json.dumps(
                    {
                        "browser": {
                            "enabled_labs_experiments": [
                                "enable-drdc@2",
                                "wayland-ui-scaling@1",
                                "ozone-platform-hint@1",
                                "allow-legacy-mv2-extensions@1",
                                "custom-ntp@1",
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            ledger_path = root / "decisions.json"
            batch_path = root / "batch.json"
            batch_path.write_text(
                json.dumps(
                    {
                        "enable-drdc": {"verdict": "KEEP"},
                        "wayland-ui-scaling": {"verdict": "REVERT"},
                        "ozone-platform-hint": {"verdict": "SET", "target_state": "Wayland"},
                        "allow-legacy-mv2-extensions": {"verdict": "DEFER"},
                    }
                ),
                encoding="utf-8",
            )
            spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}

            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", root / "backups"),
                redirect_stdout(io.StringIO()),
            ):
                cflagctl.cmd_adjudicate(
                    mock.Mock(
                        sync=False,
                        intent=str(root / "intent.json"),
                        ledger=str(ledger_path),
                        re_review=False,
                        only="pending",
                        from_ledger=str(batch_path),
                    ),
                    fake_bin,
                    prof,
                    spec,
                )

            # Run 1: apply-decisions
            out1 = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", root / "backups"),
                redirect_stdout(out1),
            ):
                cflagctl.cmd_apply_decisions(
                    mock.Mock(sync=False, ledger=str(ledger_path), dry_run=False),
                    "thorium",
                    fake_bin,
                    prof,
                    spec,
                )
            self.assertIn("1 KEEP, 1 DEFER, 0 DRIFTED, 1 UNADJUDICATED", out1.getvalue())
            ls_after = json.loads(ls_path.read_text(encoding="utf-8"))
            labs_after = set(ls_after["browser"]["enabled_labs_experiments"])
            self.assertIn("enable-drdc@2", labs_after)
            self.assertIn("allow-legacy-mv2-extensions@1", labs_after)
            self.assertIn("custom-ntp@1", labs_after)
            self.assertIn("ozone-platform-hint@2", labs_after)
            self.assertNotIn("wayland-ui-scaling@1", labs_after)

            # Run 2: strictly idempotent (0 mutations, 0 drift!)
            out2 = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", root / "backups"),
                redirect_stdout(out2),
            ):
                cflagctl.cmd_apply_decisions(
                    mock.Mock(sync=False, ledger=str(ledger_path), dry_run=False),
                    "thorium",
                    fake_bin,
                    prof,
                    spec,
                )
            self.assertIn("Already in sync (0 mutations to apply).", out2.getvalue())
            self.assertIn("0 DRIFTED", out2.getvalue())
            self.assertIn("2 ALREADY_IN_SYNC", out2.getvalue())

    def test_apply_decisions_respects_live_lock_exit_2_zero_mutations(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            ls_path = prof / "Local State"
            orig_text = json.dumps({"browser": {"enabled_labs_experiments": ["wayland-ui-scaling@1"]}})
            ls_path.write_text(orig_text, encoding="utf-8")
            (prof / "SingletonLock").symlink_to(f"{socket.gethostname()}-{os.getpid()}")
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            ledger_path = root / "decisions.json"
            batch_path = root / "batch.json"
            batch_path.write_text(json.dumps({"wayland-ui-scaling": {"verdict": "REVERT"}}), encoding="utf-8")
            spec = {"comms": {"python3", "thorium"}, "profile": prof, "confs": [], "system_confs": []}

            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(io.StringIO()),
            ):
                cflagctl.cmd_adjudicate(
                    mock.Mock(
                        sync=False,
                        intent=str(root / "intent.json"),
                        ledger=str(ledger_path),
                        re_review=False,
                        only="pending",
                        from_ledger=str(batch_path),
                    ),
                    fake_bin,
                    prof,
                    spec,
                )

            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as cm,
            ):
                cflagctl.cmd_apply_decisions(
                    mock.Mock(sync=False, ledger=str(ledger_path), dry_run=False),
                    "thorium",
                    fake_bin,
                    prof,
                    spec,
                )
            self.assertEqual(cm.exception.code, 2)
            self.assertEqual(ls_path.read_text(encoding="utf-8"), orig_text)

    def test_corrupt_intent_or_ledger_fails_closed_exit_2(self):
        with tempfile.TemporaryDirectory() as td:
            bad_intent = Path(td) / "intent.json"
            bad_intent.write_text("{broken json", encoding="utf-8")
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm1:
                cflagctl.load_intent(bad_intent)
            self.assertEqual(cm1.exception.code, 2)

            bad_ledger = Path(td) / "decisions.json"
            bad_ledger.write_text("[]", encoding="utf-8")
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm2:
                cflagctl.load_ledger(bad_ledger)
            self.assertEqual(cm2.exception.code, 2)

    def test_gpu_mode_disabled_probe_and_expanded_domains(self):
        confs = [(Path("/tmp/thorium-flags.conf"), ["--disable-gpu", "--use-angle=swiftshader"])]
        ctx = cflagctl.probe_host_context(confs, intent=None)
        self.assertEqual(ctx["gpu_mode"], {"value": "disabled", "source": "host_probe"})

        intent = cflagctl.validate_intent_doc(
            {
                "schema": "cflagctl-intent/v1",
                "postures": {
                    "gpu_mode": "disabled",
                    "hardware_apis": "disabled",
                    "enterprise_supervised": "disabled",
                    "force_dark_ui": "enabled",
                },
            }
        )
        self.assertEqual(cflagctl.evaluate_goal_alignment("enable-drdc", "Disabled", intent)["status"], "ALIGNED")
        self.assertEqual(cflagctl.evaluate_goal_alignment("enable-drdc", "Enabled", intent)["status"], "CONFLICTS_WITH_GOAL")
        self.assertEqual(cflagctl.evaluate_goal_alignment("enable-web-bluetooth", "Disabled", intent)["status"], "ALIGNED")
        self.assertEqual(cflagctl.evaluate_goal_alignment("supervised-profile-safe-search", "Disabled", intent)["status"], "ALIGNED")
        self.assertEqual(cflagctl.evaluate_goal_alignment("enable-force-dark", "Enabled", intent)["status"], "ALIGNED")

    def test_intent_pin_and_custom_rule_cli_and_precedence(self):
        with tempfile.TemporaryDirectory() as td:
            intent_path = Path(td) / "intent.json"
            with redirect_stdout(io.StringIO()):
                cflagctl.cmd_intent(
                    mock.Mock(
                        intent_cmd="rule",
                        intent=str(intent_path),
                        pattern="enable-bound-session-*",
                        expect="disabled",
                        reason="no bound session creds",
                    )
                )
                cflagctl.cmd_intent(
                    mock.Mock(
                        intent_cmd="pin",
                        intent=str(intent_path),
                        flag="enable-bound-session-credentials",
                        desired="Enabled",
                        reason="explicit pin overrides rule",
                    )
                )
            doc = cflagctl.load_intent(intent_path)
            self.assertEqual(
                cflagctl.evaluate_goal_alignment("enable-bound-session-credentials-software-keys-for-manual-testing", "Disabled", doc)["status"],
                "ALIGNED",
            )
            self.assertEqual(
                cflagctl.evaluate_goal_alignment("enable-bound-session-credentials", "Enabled", doc)["status"],
                "ALIGNED",
            )
            self.assertEqual(
                cflagctl.evaluate_goal_alignment("enable-bound-session-credentials", "Disabled", doc)["status"],
                "CONFLICTS_WITH_GOAL",
            )

    def test_intent_init_interactive_prints_descriptions_patterns_and_choices(self):
        # Every posture & allowed option must have complete metadata (zero undocumented prompts)
        for key, allowed in cflagctl.POSTURE_OPTIONS.items():
            self.assertIn(key, cflagctl.POSTURE_METADATA)
            meta = cflagctl.POSTURE_METADATA[key]
            self.assertTrue(meta["summary"].strip())
            self.assertTrue(cflagctl._patterns_for_posture(key))
            for opt in allowed:
                self.assertIn(opt, meta["choices"])
                self.assertTrue(meta["choices"][opt].strip())

        with tempfile.TemporaryDirectory() as td:
            intent_path = Path(td) / "intent.json"
            fake_stdin = mock.Mock(isatty=mock.Mock(return_value=True))
            answers = ["wayland", "disabled", "required", "", "", "", "disabled", "disabled", "", "personal desktop"]
            buf = io.StringIO()
            buf.isatty = lambda: True
            with (
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch("builtins.input", side_effect=answers),
                redirect_stdout(buf),
            ):
                cflagctl.cmd_intent(
                    mock.Mock(
                        intent_cmd="init",
                        intent=str(intent_path),
                        non_interactive=False,
                        display_server=None,
                        gpu_mode=None,
                        mv2_extensions=None,
                        autofill_passwords=None,
                        cast_media=None,
                        on_device_ai=None,
                        hardware_apis=None,
                        enterprise_supervised=None,
                        force_dark_ui=None,
                        notes=None,
                    )
                )
            out_txt = buf.getvalue()
            self.assertIn("What it controls :", out_txt)
            self.assertIn("Flags matched    :", out_txt)
            self.assertIn("supervised-profile-*", out_txt)
            self.assertIn("no GPU acceleration", out_txt)
            saved = cflagctl.load_intent(intent_path)
            self.assertEqual(saved["postures"]["gpu_mode"], "disabled")
            self.assertEqual(saved["postures"]["enterprise_supervised"], "disabled")

    def test_notes_prompt_self_explains_and_audit_prints_contextual_next_step(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            intent_path = root / "intent.json"
            ledger_path = root / "decisions.json"
            prof = root / "prof"
            prof.mkdir()
            (prof / "Local State").write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@1"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}

            fake_stdin = mock.Mock(isatty=mock.Mock(return_value=True))
            buf_init = io.StringIO()
            buf_init.isatty = lambda: True
            answers = ["", "disabled"] + [""] * (len(cflagctl.POSTURE_OPTIONS) - 2) + [""]
            args_dict = {"intent_cmd": "init", "intent": str(intent_path), "non_interactive": False, "notes": None}
            for k in cflagctl.POSTURE_OPTIONS:
                args_dict[k] = None
            with (
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch("builtins.input", side_effect=answers),
                redirect_stdout(buf_init),
            ):
                cflagctl.cmd_intent(mock.Mock(**args_dict))
            init_txt = buf_init.getvalue()
            self.assertIn("Optional freeform memo", init_txt)
            self.assertIn("Next step:", init_txt)

            # Interactive audit offers inline resolution and runs review directly on Enter
            buf_audit = io.StringIO()
            buf_audit.isatty = lambda: True
            with (
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch("builtins.input", side_effect=["", "r", "n"]),
                redirect_stdout(buf_audit),
            ):
                cflagctl.cmd_audit(
                    mock.Mock(
                        sync=False,
                        json=False,
                        out_dir=None,
                        intent=str(intent_path),
                        ledger=str(ledger_path),
                        fail_on_drift=False,
                        fail_on_pending=False,
                        no_interactive=False,
                    ),
                    fake_bin,
                    prof,
                    spec,
                )
            audit_txt = buf_audit.getvalue()
            self.assertNotIn("Next step: run `cflagctl review`", audit_txt)
            self.assertIn("Flag Resolution", audit_txt)

    def test_review_prioritizes_conflicts_separates_expired_and_batch_confirms_aligned(self):
        catalog = {
            "supportedFeatures": [
                {
                    "internal_name": "enable-drdc",
                    "name": "Enable DrDc",
                    "description": "NOTE: THIS FLAG IS EXPIRED. Display compositor threading.",
                    "options": [
                        {"internal_name": "enable-drdc@0", "description": "Default", "selected": True},
                        {"internal_name": "enable-drdc@1", "description": "Enabled", "selected": False},
                        {"internal_name": "enable-drdc@2", "description": "Disabled", "selected": False},
                    ],
                },
                {
                    "internal_name": "wayland-ui-scaling",
                    "name": "Wayland UI scaling",
                    "description": "Active Wayland flag.",
                    "options": [
                        {"internal_name": "wayland-ui-scaling@0", "description": "Default", "selected": True},
                        {"internal_name": "wayland-ui-scaling@1", "description": "Enabled", "selected": False},
                        {"internal_name": "wayland-ui-scaling@2", "description": "Disabled", "selected": False},
                    ],
                },
                {
                    "internal_name": "ozone-platform-hint",
                    "name": "Ozone platform",
                    "description": "Selects platform.",
                    "options": [
                        {"internal_name": "ozone-platform-hint@0", "description": "Default", "selected": True},
                        {"internal_name": "ozone-platform-hint@1", "description": "X11", "selected": False},
                        {"internal_name": "ozone-platform-hint@2", "description": "Wayland", "selected": False},
                    ],
                },
                {
                    "internal_name": "custom-ntp",
                    "name": "Custom NTP",
                    "description": "Unclassified flag.",
                    "options": [
                        {"internal_name": "custom-ntp@0", "description": "Default", "selected": True},
                        {"internal_name": "custom-ntp@1", "description": "Enabled", "selected": False},
                    ],
                },
            ]
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            ls_path = prof / "Local State"
            # 1 conflict (ozone=X11 vs wayland), 1 unclassified (custom-ntp), 1 aligned+expired (enable-drdc=Disabled), 1 aligned+active (wayland-ui-scaling=Enabled)
            ls_path.write_text(
                json.dumps(
                    {
                        "browser": {
                            "enabled_labs_experiments": [
                                "ozone-platform-hint@1",
                                "custom-ntp@1",
                                "enable-drdc@2",
                                "wayland-ui-scaling@1",
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            intent_path = root / "intent.json"
            cflagctl.save_intent(
                intent_path,
                {
                    "schema": "cflagctl-intent/v1",
                    "postures": {"display_server": "wayland", "gpu_mode": "disabled"},
                },
            )
            ledger_path = root / "decisions.json"
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}

            fake_stdin = mock.Mock(isatty=mock.Mock(return_value=True))
            buf = io.StringIO()
            buf.isatty = lambda: True
            # Active aligned (wayland-ui-scaling) is AUTO-SETTLED with 0 prompts
            # 1) conflict ozone-platform-hint -> s -> Wayland
            # 2) batch unclassified (custom-ntp) -> "" (Enter = Keep all)
            # 3) batch expired aligned (enable-drdc) -> "" (Enter = Revert all)
            # 4) Apply now? -> y
            answers = ["@2", "", "", "y"]
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=catalog),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                mock.patch.object(cflagctl, "STATE_BACKUP_ROOT", root / "backups"),
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch("builtins.input", side_effect=answers),
                redirect_stdout(buf),
            ):
                cflagctl.cmd_review(
                    mock.Mock(sync=False, intent=str(intent_path), ledger=str(ledger_path), re_review=False),
                    "thorium",
                    fake_bin,
                    prof,
                    spec,
                )
            labs_after = set(json.loads(ls_path.read_text(encoding="utf-8"))["browser"]["enabled_labs_experiments"])
            self.assertIn("ozone-platform-hint@2", labs_after)
            self.assertIn("custom-ntp@1", labs_after)
            self.assertIn("wayland-ui-scaling@1", labs_after)
            self.assertNotIn("enable-drdc@2", labs_after)

    def test_review_non_tty_fails_fast_exit_1(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            prof = root / "prof"
            prof.mkdir()
            spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}
            fake_stdin = mock.Mock(isatty=mock.Mock(return_value=False))
            fake_stdout = mock.Mock(isatty=mock.Mock(return_value=False))
            with (
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch.object(sys, "stdout", fake_stdout),
                self.assertRaises(SystemExit) as cm,
            ):
                cflagctl.cmd_review(
                    mock.Mock(sync=False, intent=str(root / "intent.json"), ledger=str(root / "decisions.json"), re_review=False),
                    "thorium",
                    fake_bin,
                    prof,
                    spec,
                )
            self.assertIn("requires an interactive TTY", str(cm.exception))

    def test_main_cli_dispatches_audit_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            (prof / "Local State").write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@2"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            fake_bin.chmod(0o755)
            buf = io.StringIO()
            with (
                mock.patch.object(sys, "argv", [
                    "cflagctl", "--profile", str(prof), "--bin", str(fake_bin),
                    "audit", "--no-interactive", "--intent", str(root / "missing-intent.json"),
                    "--ledger", str(root / "decisions.json"),
                ]),
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf),
            ):
                cflagctl.main()
            out = buf.getvalue()
            self.assertIn("1. DEFAULT BASELINE", out)
            self.assertIn("4. INTENT & ADJUDICATION", out)

    def test_single_toggle_flag_prints_options_and_conf_override_warning(self):
        feat = {
            "internal_name": "force-dark-mode",
            "name": "Enable Dark Mode",
            "description": "Enables dark mode for UI elements.",
            "options": [],
        }
        by_name = {"force-dark-mode": feat}
        active = {
            "force-dark-mode": {
                "raw": "force-dark-mode",
                "base": "force-dark-mode",
                "label": "Enabled",
                "expired": False,
            }
        }
        confs = [(Path("/tmp/test-config/thorium-flags.conf"), ["--force-dark-mode"])]
        intent = cflagctl.validate_intent_doc({
            "schema": cflagctl.INTENT_SCHEMA,
            "postures": {"force_dark_ui": "disabled"},
            "notes": "",
        })
        buf = io.StringIO()
        with mock.patch("builtins.input", side_effect=["@0"]), redirect_stdout(buf):
            verdict, entry = cflagctl._prompt_single_flag(
                1, 1, "force-dark-mode", by_name, active, confs, [], intent, {}
            )
        out = buf.getvalue()
        self.assertIn("Options : @0=Default, @1=Enabled", out)
        self.assertIn("*-flags.conf", out)
        self.assertEqual(verdict, "REVERT")
        self.assertEqual(entry["target_state"], "Default")

    def test_cmd_adjudicate_accepts_direct_option_shorthand(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            (prof / "Local State").write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@2"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            ledger = root / "decisions.json"
            ns = argparse.Namespace(
                sync=False,
                intent=str(root / "missing-intent.json"),
                ledger=str(ledger),
                from_ledger=None,
                only="pending",
                re_review=False,
            )
            buf = io.StringIO()
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf),
                mock.patch.object(sys.stdin, "isatty", return_value=True),
                mock.patch.object(buf, "isatty", return_value=True),
                mock.patch("builtins.input", side_effect=["@1"]),
            ):
                cflagctl.cmd_adjudicate(ns, fake_bin, prof, cflagctl.BROWSERS["thorium"])
            saved = json.loads(ledger.read_text(encoding="utf-8"))
            prof_entries = saved["profiles"][cflagctl._profile_key(prof)]["entries"]
            self.assertEqual(prof_entries["enable-drdc"]["verdict"], "SET")
            self.assertEqual(prof_entries["enable-drdc"]["target_state"], "Enabled")

    def test_cmd_audit_pending_apply_defaults_to_no_on_empty_enter(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            ls_path = prof / "Local State"
            orig_ls = json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@2"]}})
            ls_path.write_text(orig_ls, encoding="utf-8")
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            ledger = root / "decisions.json"
            ledger.write_text(
                json.dumps({
                    "schema": cflagctl.LEDGER_SCHEMA,
                    "profiles": {
                        cflagctl._profile_key(prof): {
                            "entries": {
                                "enable-drdc": {
                                    "flag": "enable-drdc",
                                    "verdict": "REVERT",
                                    "target_state": "Default",
                                    "observed_state_at_decision": {
                                        "local_state": "Disabled",
                                        "conf_hits": [],
                                        "live_hits": [],
                                    },
                                    "reason": "revert",
                                    "decided_at": "2027-01-01T00:00:00Z",
                                }
                            }
                        }
                    },
                }),
                encoding="utf-8",
            )
            ns = argparse.Namespace(
                sync=False,
                json=False,
                no_interactive=False,
                out_dir=None,
                fail_on_drift=False,
                fail_on_pending=False,
                intent=str(root / "missing-intent.json"),
                ledger=str(ledger),
            )
            buf = io.StringIO()
            prompts: list[str] = []
            with (
                mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                redirect_stdout(buf),
                mock.patch.object(sys.stdin, "isatty", return_value=True),
                mock.patch.object(buf, "isatty", return_value=True),
                mock.patch("builtins.input", side_effect=lambda p="": (prompts.append(p), "")[1]),
            ):
                cflagctl.cmd_audit(ns, fake_bin, prof, cflagctl.BROWSERS["thorium"], browser_key="thorium")
            self.assertEqual(ls_path.read_text(encoding="utf-8"), orig_ls)
            self.assertTrue(any("[y/N]" in p for p in prompts), f"Expected [y/N] prompt, got {prompts}")



class TestSwarmDebugHardening(unittest.TestCase):
    def _sample_catalog(self):
        return {
            "version": "138.0.0.0",
            "supportedFeatures": [
                {
                    "internal_name": "enable-drdc",
                    "name": "Enable DrDc",
                    "description": "Display compositor",
                    "options": [
                        {"internal_name": "enable-drdc@0", "description": "Default"},
                        {"internal_name": "enable-drdc@1", "description": "Enabled"},
                        {"internal_name": "enable-drdc@2", "description": "Disabled"},
                    ],
                },
                {
                    "internal_name": "force-dark-mode",
                    "name": "Enable Dark Mode",
                    "description": "Dark UI elements",
                    "options": [],
                },
            ],
            "unsupportedFeatures": [],
        }

    def test_closing_browser_after_staging_does_not_cause_false_drift(self):
        confs = []
        live_open = [(4242, "thorium", ["--force-dark-mode"])]
        active = {"force-dark-mode": {"label": "Enabled", "raw": "force-dark-mode", "base": "force-dark-mode", "expired": False}}
        obs_open = cflagctl.build_observed_state("force-dark-mode", active, confs, live_open)
        self.assertEqual(obs_open["live_hits"], ["--force-dark-mode"])
        entry = {
            "flag": "force-dark-mode",
            "verdict": "REVERT",
            "target_state": "Default",
            "observed_state_at_decision": obs_open,
        }
        obs_closed = cflagctl.build_observed_state("force-dark-mode", active, confs, [])
        self.assertEqual(cflagctl.classify_ledger_entry(entry, obs_closed), "PENDING_APPLY")

    def test_flag_layer_hits_exact_token_match_no_substring_collision(self):
        confs = [(Path("/tmp/thorium-flags.conf"), ["--enable-gpu-rasterization-extra", "--enable-features=EnableDrDc,Other"])]
        conf_hits, _ = cflagctl._flag_layer_hits("enable-gpu-rasterization", confs, [])
        self.assertEqual(conf_hits, [])
        conf_hits2, _ = cflagctl._flag_layer_hits("enabledrdc", confs, [])
        self.assertEqual(conf_hits2, ["thorium-flags.conf:--enable-features=EnableDrDc,Other"])

    def test_fail_closed_exit_2_on_null_browser_non_str_labs_bad_utf8_and_bad_intent_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            (prof / "Local State").write_text('{"browser": null}', encoding="utf-8")
            with self.assertRaises(SystemExit) as cm:
                cflagctl.read_local_state(prof)
            self.assertEqual(cm.exception.code, 2)

            (prof / "Local State").write_text('{"browser": {"enabled_labs_experiments": [123]}}', encoding="utf-8")
            with self.assertRaises(SystemExit) as cm:
                cflagctl.read_local_state(prof)
            self.assertEqual(cm.exception.code, 2)

            (prof / "Local State").write_bytes(b"\xff\xfeinvalid")
            with self.assertRaises(SystemExit) as cm:
                cflagctl.read_local_state(prof)
            self.assertEqual(cm.exception.code, 2)

            bad_intent = root / "intent.json"
            bad_intent.write_text('{"schema": "bad/v9"}', encoding="utf-8")
            with self.assertRaises(SystemExit) as cm:
                cflagctl.load_intent(bad_intent)
            self.assertEqual(cm.exception.code, 2)

            bad_ledger = root / "decisions.json"
            bad_ledger.write_text(
                json.dumps({"schema": cflagctl.LEDGER_SCHEMA, "profiles": {"p": {"entries": {"f": {"verdict": "SET", "target_state": None}}}}}),
                encoding="utf-8",
            )
            with self.assertRaises(SystemExit) as cm:
                cflagctl.load_ledger(bad_ledger)
            self.assertEqual(cm.exception.code, 2)

    def test_single_toggle_goal_alignment_treats_default_as_disabled(self):
        intent = cflagctl.validate_intent_doc({"schema": cflagctl.INTENT_SCHEMA, "postures": {"force_dark_ui": "disabled"}})
        res = cflagctl.evaluate_goal_alignment("force-dark-mode", "Default", intent, is_single_toggle=True)
        self.assertEqual(res["status"], "ALIGNED")

    def test_cmd_reset_dry_run_and_tty_default_no(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            ls_path = prof / "Local State"
            orig = json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@2"]}})
            ls_path.write_text(orig, encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                cflagctl.cmd_reset(
                    argparse.Namespace(include_origins=False, dry_run=True, yes=False),
                    "thorium", prof, cflagctl.BROWSERS["thorium"],
                )
            self.assertIn("Dry-run:", buf.getvalue())
            self.assertEqual(ls_path.read_text(encoding="utf-8"), orig)

            buf2 = io.StringIO()
            with (
                redirect_stdout(buf2),
                mock.patch.object(sys.stdin, "isatty", return_value=True),
                mock.patch.object(buf2, "isatty", return_value=True),
                mock.patch("builtins.input", side_effect=[""]),
            ):
                cflagctl.cmd_reset(
                    argparse.Namespace(include_origins=False, dry_run=False, yes=False),
                    "thorium", prof, cflagctl.BROWSERS["thorium"],
                )
            self.assertIn("Aborted", buf2.getvalue())
            self.assertEqual(ls_path.read_text(encoding="utf-8"), orig)

    def test_main_dispatch_covers_all_14_subcommands(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "prof"
            prof.mkdir()
            (prof / "Local State").write_text(
                json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@2"]}}),
                encoding="utf-8",
            )
            fake_bin = root / "thorium"
            fake_bin.write_bytes(b"\x7fELFfake")
            fake_bin.chmod(0o755)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"flags": {"enable-drdc": "Disabled"}}), encoding="utf-8")
            intent_p = root / "intent.json"
            ledger_p = root / "decisions.json"
            base = ["cflagctl", "--profile", str(prof), "--bin", str(fake_bin)]

            invocations = [
                base + ["sync"],
                base + ["enum"],
                base + ["audit", "--no-interactive", "--intent", str(intent_p), "--ledger", str(ledger_p)],
                base + ["intent", "show", "--intent", str(intent_p)],
                base + ["intent", "init", "--intent", str(intent_p), "--display-server", "wayland"],
                base + ["intent", "pin", "--intent", str(intent_p), "enable-drdc", "Disabled"],
                base + ["intent", "rule", "--intent", str(intent_p), "enable-*", "disabled"],
                base + ["review", "--intent", str(intent_p), "--ledger", str(ledger_p)],
                base + ["adjudicate", "--intent", str(intent_p), "--ledger", str(ledger_p)],
                base + ["apply-decisions", "--dry-run", "--ledger", str(ledger_p)],
                base + ["export"],
                base + ["set", "enable-drdc=Disabled"],
                base + ["apply", "--dry-run", str(manifest)],
                base + ["reset", "--dry-run"],
                base + ["dump-conf", "--stdout"],
                base + ["edit-prefs"],
                base + ["tui"],
            ]
            for argv in invocations:
                buf = io.StringIO()
                with (
                    mock.patch.object(sys, "argv", argv),
                    mock.patch.object(cflagctl, "load_catalog", return_value=self._sample_catalog()),
                    mock.patch.object(cflagctl, "scan_live_processes", return_value=[]),
                    mock.patch.object(cflagctl, "cmd_tui", return_value=None),
                    mock.patch.object(cflagctl, "cmd_edit_prefs", return_value=None),
                    redirect_stdout(buf),
                ):
                    try:
                        cflagctl.main()
                    except SystemExit as exc:
                        # review/adjudicate fail fast with exit 1 in non-TTY — expected!
                        if argv[5] not in ("review", "adjudicate", "dump-conf"):
                            self.fail(f"Unexpected SystemExit({exc}) for {argv}")


    def test_linux_gpu_vendor_probe_and_advisories(self):
        with tempfile.TemporaryDirectory() as td:
            drm = Path(td)
            (drm / "card0" / "device").mkdir(parents=True)
            (drm / "card0" / "device" / "vendor").write_text("0x1002\n", encoding="utf-8")
            self.assertEqual(cflagctl._probe_linux_gpu_vendors(drm), ["amd"])
            adv = cflagctl._gpu_flag_advisory("vaapi-on-nvidia-gpus", "Disabled", "amd")
            self.assertIn("no NVIDIA DRM device", adv)
            adv_nv = cflagctl._gpu_flag_advisory("vaapi-on-nvidia-gpus", "Disabled", "nvidia")
            self.assertIn("turns off NVIDIA VA-API", adv_nv)

    def test_expired_domain_coverage_and_debug_default_off_flags(self):
        active = {
            "autofill-enable-card-benefits-sync": {"label": "Disabled", "expired": True},
            "autofill-enable-save-and-fill": {"label": "Disabled", "expired": False},
            "password-manual-fallback-available": {"label": "Disabled", "expired": False},
        }
        cov = cflagctl._expired_domain_coverage(["autofill-enable-card-benefits-sync"], active)
        self.assertEqual(cov, {"autofill_passwords": 2})
        self.assertTrue(cflagctl._is_debug_default_off_flag("mark-all-credentials-as-leaked"))
        self.assertTrue(cflagctl._is_debug_default_off_flag("cast-streaming-performance-overlay"))
        self.assertFalse(cflagctl._is_debug_default_off_flag("enable-drdc"))

    def test_goal_align_scopes_to_active_flags_and_counts_reverted_settled(self):
        active = {"enable-drdc": {"label": "Disabled", "expired": False}}
        entries = {
            "enable-drdc": {
                "flag": "enable-drdc",
                "verdict": "KEEP",
                "target_state": "Disabled",
                "observed_state_at_decision": {"local_state": "Disabled", "conf_hits": [], "live_hits": []},
            },
            "old-reverted-flag": {
                "flag": "old-reverted-flag",
                "verdict": "REVERT",
                "target_state": "Default",
                "observed_state_at_decision": {"local_state": "Default", "conf_hits": [], "live_hits": []},
            },
        }
        intent = cflagctl.validate_intent_doc({"schema": cflagctl.INTENT_SCHEMA, "postures": {"gpu_mode": "disabled"}})
        summary = cflagctl.summarize_adjudication(active, [], [], intent, entries)
        self.assertEqual(sum(summary["goal_alignment_counts"].values()), 1)
        self.assertEqual(summary["reverted_settled_count"], 1)

if __name__ == "__main__":
    unittest.main(verbosity=2)