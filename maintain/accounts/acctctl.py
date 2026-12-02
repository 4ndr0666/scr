#!/usr/bin/env python3
# File: acctctl
# Author: 4ndr0666 (unified & hardened from groupctl v2.0 + user_manager.py)
# Version: 1.0.0
#
# Unified Arch Linux Identity, Group, Sudoers & Account Management Utility.
#
# Architecture:
#   - Privileged Core (stdlib-only Python 3): all host mutations (useradd,
#     userdel, usermod, chpasswd, groupadd, groupdel, gpasswd, visudo, faillock)
#     with strict validation, atomic sudoers writes, dry-run support, JSON
#     output, and plain-text audit logging.
#   - CLI & Interactive fzf TUI: works headless over SSH/TTY with zero GTK
#     dependency.
#   - Unprivileged GTK3 GUI (--gui): lazy-imports PyGObject/GTK3, runs as the
#     desktop user (Wayland & X11 safe), and elevates individual mutations via
#     pkexec (polkit) with secrets passed exclusively over stdin.

from __future__ import annotations

import argparse
import datetime
import getpass
import grp
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

APP_NAME = "acctctl"
APP_VERSION = "1.0.0"
DEFAULT_LOG_FILE = "/var/log/acctctl.log"

# Strict POSIX/sudoers-safe identifier pattern (no leading '-', no '.', no '~')
IDENT_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

# Groups that must never be deleted
PROTECTED_GROUPS = frozenset({"root", "sudo", "wheel", "users", "shadow", "adm", "bin", "daemon", "sys"})

# Least-privilege tiered group presets (deliberately excludes 'disk')
GROUP_PRESETS: dict[str, dict[str, Any]] = {
    "desktop": {
        "description": "Standard desktop hardware & session access",
        "root_equivalent": False,
        "groups": ["audio", "video", "input", "network", "power", "optical", "scanner", "lp", "users"],
    },
    "admin": {
        "description": "System administration & journal access",
        "root_equivalent": False,
        "groups": ["wheel", "adm", "systemd-journal"],
    },
    "containers": {
        "description": "Container & virtualization daemons (ROOT-EQUIVALENT privilege)",
        "root_equivalent": True,
        "groups": ["docker", "libvirt", "kvm"],
    },
}

# Arch Linux canonical permissions for identity & sudoers files
ARCH_CANONICAL_PERMS: dict[str, tuple[int, str, str]] = {
    "/etc/passwd": (0o644, "root", "root"),
    "/etc/shadow": (0o600, "root", "root"),
    "/etc/group": (0o644, "root", "root"),
    "/etc/gshadow": (0o600, "root", "root"),
    "/etc/sudoers": (0o440, "root", "root"),
    "/etc/sudoers.d": (0o750, "root", "root"),
}

SHADOW_LOCK_FILES = (
    "/etc/passwd.lock",
    "/etc/shadow.lock",
    "/etc/group.lock",
    "/etc/gshadow.lock",
)

# ── Terminal Color & Plain-Text Audit Logging ────────────────────────────────

class TermStyle:
    def __init__(self) -> None:
        use_color = (
            sys.stdout.isatty()
            and sys.stderr.isatty()
            and not os.environ.get("NO_COLOR")
            and os.environ.get("TERM", "dumb") != "dumb"
        )
        self.reset = "\033[0m" if use_color else ""
        self.red = "\033[31m" if use_color else ""
        self.green = "\033[32m" if use_color else ""
        self.yellow = "\033[33m" if use_color else ""
        self.cyan = "\033[36m" if use_color else ""
        self.bold = "\033[1m" if use_color else ""


STYLE = TermStyle()


class AuditLogger:
    """Writes plain-text (ANSI-free) audit records and TTY-aware console messages."""

    def __init__(self, log_path: str = DEFAULT_LOG_FILE, verbose: bool = False, quiet_console: bool = False) -> None:
        self.log_path = log_path
        self.verbose = verbose
        self.quiet_console = quiet_console
        self._file_ready = False

    def init_file(self) -> None:
        if os.geteuid() != 0 and self.log_path == DEFAULT_LOG_FILE:
            return
        try:
            path = Path(self.log_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                fd = os.open(str(path), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
                os.close(fd)
            else:
                os.chmod(str(path), 0o600)
            self._file_ready = True
        except OSError:
            self._file_ready = False

    def _write_file(self, level: str, message: str) -> None:
        if not self._file_ready:
            return
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"{ts} [{level}] {message}\n")
        except OSError:
            pass

    def info(self, message: str) -> None:
        self._write_file("INFO", message)
        if not self.quiet_console:
            print(f"{STYLE.cyan}[*]{STYLE.reset} {message}", file=sys.stderr)

    def ok(self, message: str) -> None:
        self._write_file("OK", message)
        if not self.quiet_console:
            print(f"{STYLE.green}[+]{STYLE.reset} {message}", file=sys.stderr)

    def warn(self, message: str) -> None:
        self._write_file("WARN", message)
        if not self.quiet_console:
            print(f"{STYLE.yellow}[!]{STYLE.reset} {message}", file=sys.stderr)

    def error(self, message: str) -> None:
        self._write_file("ERROR", message)
        if not self.quiet_console:
            print(f"{STYLE.red}[ERROR]{STYLE.reset} {message}", file=sys.stderr)

    def debug(self, message: str) -> None:
        if self.verbose:
            self._write_file("DEBUG", message)
            if not self.quiet_console:
                print(f"{STYLE.yellow}[DEBUG]{STYLE.reset} {message}", file=sys.stderr)


# ── Validation & NSS Enumeration Helpers ─────────────────────────────────────

def validate_identifier(name: str, kind: str = "identifier") -> str:
    cleaned = name.strip()
    if not cleaned or not IDENT_RE.match(cleaned):
        raise ValueError(
            f"Invalid {kind} '{name}': must match ^[a-z_][a-z0-9_-]{{0,31}}$ "
            "(lowercase, starts with letter or '_', no spaces/dots/leading hyphens)."
        )
    return cleaned


def read_uid_bounds() -> tuple[int, int]:
    uid_min, uid_max = 1000, 60000
    try:
        with open("/etc/login.defs", "r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                parts = stripped.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    if parts[0] == "UID_MIN":
                        uid_min = int(parts[1])
                    elif parts[0] == "UID_MAX":
                        uid_max = int(parts[1])
    except OSError:
        pass
    return uid_min, uid_max


def list_human_users(include_root: bool = False) -> list[str]:
    uid_min, uid_max = read_uid_bounds()
    users: list[str] = []
    if include_root:
        users.append("root")
    for entry in sorted(pwd.getpwall(), key=lambda e: e.pw_uid):
        if uid_min <= entry.pw_uid <= uid_max:
            users.append(entry.pw_name)
    return users


def list_all_groups() -> list[str]:
    return sorted(g.gr_name for g in grp.getgrall())


def list_valid_shells() -> list[str]:
    shells: list[str] = []
    try:
        with open("/etc/shells", "r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if s and not s.startswith("#"):
                    shells.append(s)
    except OSError:
        shells = ["/bin/bash", "/bin/sh"]
    return shells


def user_exists(username: str) -> bool:
    try:
        pwd.getpwnam(username)
        return True
    except KeyError:
        return False


def group_exists(groupname: str) -> bool:
    try:
        grp.getgrnam(groupname)
        return True
    except KeyError:
        return False


def get_user_groups(username: str) -> list[str]:
    pw = pwd.getpwnam(username)
    groups: set[str] = set()
    try:
        groups.add(grp.getgrgid(pw.pw_gid).gr_name)
    except KeyError:
        pass
    for gr in grp.getgrall():
        if username in gr.gr_mem:
            groups.add(gr.gr_name)
    return sorted(groups)


def primary_gid_owners(groupname: str) -> list[str]:
    try:
        gid = grp.getgrnam(groupname).gr_gid
    except KeyError:
        return []
    return [pw.pw_name for pw in pwd.getpwall() if pw.pw_gid == gid]


def read_password_secret(from_stdin: bool, prompt: str = "New password: ", confirm: bool = True) -> str:
    if from_stdin:
        raw = sys.stdin.readline()
        password = raw.rstrip("\r\n")
        if not password:
            raise ValueError("Empty password received on stdin.")
        return password
    pw1 = getpass.getpass(prompt)
    if not pw1:
        raise ValueError("Password cannot be empty.")
    if confirm:
        pw2 = getpass.getpass("Confirm password: ")
        if pw1 != pw2:
            raise ValueError("Passwords do not match.")
    return pw1


# ── Privileged Core Engine ───────────────────────────────────────────────────

class AcctCore:
    """Single source of truth for all account, group, sudoers, and audit operations."""

    def __init__(self, logger: AuditLogger, dry_run: bool = False) -> None:
        self.log = logger
        self.dry_run = dry_run

    def _require_root(self, action: str) -> None:
        if not self.dry_run and os.geteuid() != 0:
            raise PermissionError(f"Root privileges required for '{action}'. Re-run with sudo or pkexec.")

    def _run(
        self,
        cmd: list[str],
        *,
        stdin_data: str | None = None,
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[str]:
        self.log.debug(f"exec: {' '.join(cmd)}")
        return subprocess.run(
            cmd,
            input=stdin_data,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=True,
        )

    def _set_password(self, username: str, password: str) -> None:
        if self.dry_run:
            self.log.info(f"[DRY-RUN] Would update password for '{username}' via chpasswd.")
            return
        if "\n" in password or "\r" in password:
            raise ValueError("Password must not contain newline characters.")
        self._run(["chpasswd"], stdin_data=f"{username}:{password}\n")

    # ── User Operations ──────────────────────────────────────────────────

    def user_info(self, username: str) -> dict[str, Any]:
        username = validate_identifier(username, "username")
        if not user_exists(username):
            raise KeyError(f"User '{username}' does not exist.")
        pw = pwd.getpwnam(username)
        primary_group = grp.getgrgid(pw.pw_gid).gr_name
        return {
            "username": pw.pw_name,
            "uid": pw.pw_uid,
            "gid": pw.pw_gid,
            "primary_group": primary_group,
            "groups": get_user_groups(username),
            "home": pw.pw_dir,
            "shell": pw.pw_shell,
        }

    def user_add(self, username: str, password: str, shell: str = "/bin/bash") -> dict[str, Any]:
        username = validate_identifier(username, "username")
        self._require_root("user add")
        if user_exists(username):
            raise ValueError(f"User '{username}' already exists.")
        valid_shells = list_valid_shells()
        if valid_shells and shell not in valid_shells:
            raise ValueError(f"Shell '{shell}' is not listed in /etc/shells.")

        cmd = ["useradd", "-m", "-s", shell, "--", username]
        if self.dry_run:
            self.log.info(f"[DRY-RUN] Would run: {' '.join(cmd)} and set password via chpasswd.")
            return {"status": "dry-run", "action": "user_add", "username": username, "shell": shell}

        try:
            self._run(cmd)
            self._set_password(username, password)
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).strip()
            raise RuntimeError(f"Failed to add user '{username}': {err}") from exc

        self.log.ok(f"User '{username}' created with shell '{shell}'.")
        return {"status": "ok", "action": "user_add", "username": username, "shell": shell}

    def user_remove(self, username: str, complete: bool = False) -> dict[str, Any]:
        username = validate_identifier(username, "username")
        self._require_root("user remove")
        if username == "root":
            raise ValueError("Refusing to remove the root user.")
        if not user_exists(username):
            raise KeyError(f"User '{username}' does not exist.")

        cmd = ["userdel"]
        if complete:
            cmd.append("-r")
        cmd.extend(["--", username])

        if self.dry_run:
            self.log.info(f"[DRY-RUN] Would run: {' '.join(cmd)}")
            return {"status": "dry-run", "action": "user_remove", "username": username, "complete": complete}

        try:
            self._run(cmd)
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).strip()
            raise RuntimeError(f"Failed to remove user '{username}': {err}") from exc

        self.log.ok(f"User '{username}' removed (complete={complete}).")
        return {"status": "ok", "action": "user_remove", "username": username, "complete": complete}

    def user_passwd(self, username: str, password: str) -> dict[str, Any]:
        username = validate_identifier(username, "username")
        self._require_root("user passwd")
        if not user_exists(username):
            raise KeyError(f"User '{username}' does not exist.")

        if self.dry_run:
            self.log.info(f"[DRY-RUN] Would update password for '{username}' via chpasswd.")
            return {"status": "dry-run", "action": "user_passwd", "username": username}

        try:
            self._set_password(username, password)
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).strip()
            raise RuntimeError(f"Failed to update password for '{username}': {err}") from exc

        self.log.ok(f"Password updated for '{username}'.")
        return {"status": "ok", "action": "user_passwd", "username": username}

    def user_recover(
        self,
        username: str,
        password: str,
        shell: str = "/bin/bash",
        chown_home: bool = False,
    ) -> dict[str, Any]:
        username = validate_identifier(username, "username")
        self._require_root("user recover")
        if user_exists(username):
            raise ValueError(f"User '{username}' already exists; cannot recover an active account.")

        home_path = Path("/home") / username
        if not home_path.is_dir():
            raise FileNotFoundError(
                f"Home directory '{home_path}' does not exist. Recovery requires an existing home directory."
            )

        st = home_path.stat()
        orig_uid, orig_gid = st.st_uid, st.st_gid
        uid_free = True
        try:
            pwd.getpwuid(orig_uid)
            uid_free = False
        except KeyError:
            pass

        cmd = ["useradd", "-M", "-d", str(home_path), "-s", shell]
        preserved_uid = False
        if uid_free and orig_uid >= 1000:
            cmd.extend(["-u", str(orig_uid)])
            preserved_uid = True
            try:
                grp.getgrgid(orig_gid)
                cmd.extend(["-g", str(orig_gid)])
            except KeyError:
                pass
        cmd.extend(["--", username])

        if self.dry_run:
            self.log.info(
                f"[DRY-RUN] Would run: {' '.join(cmd)} (home={home_path}, "
                f"orig_uid={orig_uid}, preserve_uid={preserved_uid}, chown_home={chown_home})"
            )
            return {
                "status": "dry-run",
                "action": "user_recover",
                "username": username,
                "home": str(home_path),
                "preserved_uid": preserved_uid,
                "chown_home": chown_home,
            }

        try:
            self._run(cmd)
            self._set_password(username, password)
            if chown_home or not preserved_uid:
                pw = pwd.getpwnam(username)
                self._run(["chown", "-R", f"{pw.pw_uid}:{pw.pw_gid}", "--", str(home_path)], timeout=300)
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).strip()
            raise RuntimeError(f"Failed to recover user '{username}': {err}") from exc

        self.log.ok(f"User '{username}' recovered with home '{home_path}' (preserved_uid={preserved_uid}).")
        return {
            "status": "ok",
            "action": "user_recover",
            "username": username,
            "home": str(home_path),
            "preserved_uid": preserved_uid,
        }

    def user_repair(
        self,
        username: str,
        *,
        unlock: bool = True,
        reset_faillock: bool = True,
        reset_skel: bool = False,
        skip_items: list[str] | None = None,
    ) -> dict[str, Any]:
        username = validate_identifier(username, "username")
        self._require_root("user repair")
        if not user_exists(username):
            raise KeyError(f"User '{username}' does not exist.")

        actions_taken: list[str] = []
        backup_dir: str | None = None
        skip_set = set(skip_items or [])

        if unlock:
            if self.dry_run:
                actions_taken.append(f"dry-run: usermod -U -- {username}")
            else:
                self._run(["usermod", "-U", "--", username])
                actions_taken.append("unlocked account")

        if reset_faillock and shutil.which("faillock"):
            if self.dry_run:
                actions_taken.append(f"dry-run: faillock --user {username} --reset")
            else:
                self._run(["faillock", "--user", username, "--reset"])
                actions_taken.append("reset faillock counter")

        if reset_skel:
            pw = pwd.getpwnam(username)
            home_dir = Path(pw.pw_dir)
            skel_dir = Path("/etc/skel")
            if not home_dir.is_dir():
                raise FileNotFoundError(f"Home directory '{home_dir}' does not exist.")
            if not skel_dir.is_dir():
                raise FileNotFoundError("/etc/skel does not exist.")

            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            bkp = home_dir / f".repair-backup-{stamp}"
            backup_dir = str(bkp)

            if self.dry_run:
                actions_taken.append(f"dry-run: backup existing skel-conflicting files to {bkp} and restore /etc/skel")
            else:
                bkp.mkdir(mode=0o700, exist_ok=True)
                os.chown(bkp, pw.pw_uid, pw.pw_gid)
                for item in skel_dir.iterdir():
                    if item.name in skip_set:
                        continue
                    dest = home_dir / item.name
                    if dest.exists() or dest.is_symlink():
                        shutil.move(str(dest), str(bkp / item.name))
                    if item.is_dir() and not item.is_symlink():
                        shutil.copytree(str(item), str(dest), symlinks=True)
                    else:
                        shutil.copy2(str(item), str(dest), follow_symlinks=False)
                self._run(["chown", "-R", f"{pw.pw_uid}:{pw.pw_gid}", "--", str(bkp)], timeout=120)
                for item in skel_dir.iterdir():
                    if item.name in skip_set:
                        continue
                    dest = home_dir / item.name
                    if dest.exists():
                        self._run(["chown", "-R", f"{pw.pw_uid}:{pw.pw_gid}", "--", str(dest)], timeout=120)
                actions_taken.append(f"restored /etc/skel (backup: {bkp})")

        status = "dry-run" if self.dry_run else "ok"
        self.log.ok(f"Repair complete for '{username}': {', '.join(actions_taken) or 'no-op'}.")
        return {
            "status": status,
            "action": "user_repair",
            "username": username,
            "actions": actions_taken,
            "backup_dir": backup_dir,
        }

    # ── Group Operations ─────────────────────────────────────────────────

    def group_create(self, groupname: str) -> dict[str, Any]:
        groupname = validate_identifier(groupname, "groupname")
        self._require_root("group create")
        if group_exists(groupname):
            self.log.warn(f"Group '{groupname}' already exists.")
            return {"status": "exists", "action": "group_create", "group": groupname}

        if self.dry_run:
            self.log.info(f"[DRY-RUN] Would run: groupadd -- {groupname}")
            return {"status": "dry-run", "action": "group_create", "group": groupname}

        try:
            self._run(["groupadd", "--", groupname])
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).strip()
            raise RuntimeError(f"Failed to create group '{groupname}': {err}") from exc

        self.log.ok(f"Group '{groupname}' created.")
        return {"status": "ok", "action": "group_create", "group": groupname}

    def group_delete(self, groupname: str) -> dict[str, Any]:
        groupname = validate_identifier(groupname, "groupname")
        self._require_root("group delete")
        if groupname in PROTECTED_GROUPS:
            raise ValueError(f"Refusing to delete protected system group '{groupname}'.")
        if not group_exists(groupname):
            raise KeyError(f"Group '{groupname}' does not exist.")
        owners = primary_gid_owners(groupname)
        if owners:
            raise ValueError(
                f"Refusing to delete group '{groupname}': it is the primary GID for user(s): {', '.join(owners)}."
            )

        if self.dry_run:
            self.log.info(f"[DRY-RUN] Would run: groupdel -- {groupname}")
            return {"status": "dry-run", "action": "group_delete", "group": groupname}

        try:
            self._run(["groupdel", "--", groupname])
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).strip()
            raise RuntimeError(f"Failed to delete group '{groupname}': {err}") from exc

        self.log.ok(f"Group '{groupname}' deleted.")
        return {"status": "ok", "action": "group_delete", "group": groupname}

    def group_add_member(self, username: str, groups: list[str], create_missing: bool = False) -> dict[str, Any]:
        username = validate_identifier(username, "username")
        self._require_root("group add-member")
        if not user_exists(username):
            raise KeyError(f"User '{username}' does not exist.")

        clean_groups = [validate_identifier(g, "groupname") for g in groups]
        added: list[str] = []
        skipped: list[str] = []

        for g in clean_groups:
            if not group_exists(g):
                if create_missing:
                    self.group_create(g)
                else:
                    self.log.warn(f"Group '{g}' does not exist (pass --create-missing to create). Skipping.")
                    skipped.append(g)
                    continue
            if self.dry_run:
                self.log.info(f"[DRY-RUN] Would run: usermod -aG {g} -- {username}")
                added.append(g)
            else:
                try:
                    self._run(["usermod", "-aG", g, "--", username])
                    added.append(g)
                    self.log.ok(f"Added '{username}' to group '{g}'.")
                except subprocess.CalledProcessError as exc:
                    err = (exc.stderr or exc.stdout or str(exc)).strip()
                    raise RuntimeError(f"Failed adding '{username}' to '{g}': {err}") from exc

        return {
            "status": "dry-run" if self.dry_run else "ok",
            "action": "group_add_member",
            "username": username,
            "added": added,
            "skipped": skipped,
        }

    def group_remove_member(self, username: str, groups: list[str]) -> dict[str, Any]:
        username = validate_identifier(username, "username")
        self._require_root("group remove-member")
        if not user_exists(username):
            raise KeyError(f"User '{username}' does not exist.")
        if not shutil.which("gpasswd"):
            raise RuntimeError("'gpasswd' is required to safely remove users from groups.")

        current = set(get_user_groups(username))
        pw = pwd.getpwnam(username)
        primary_group = grp.getgrgid(pw.pw_gid).gr_name

        removed: list[str] = []
        skipped: list[str] = []

        for g in [validate_identifier(x, "groupname") for x in groups]:
            if g == primary_group:
                self.log.warn(f"Cannot remove '{username}' from primary group '{g}'. Skipping.")
                skipped.append(g)
                continue
            if g not in current:
                self.log.warn(f"User '{username}' is not a member of '{g}'. Skipping.")
                skipped.append(g)
                continue
            if self.dry_run:
                self.log.info(f"[DRY-RUN] Would run: gpasswd -d -- {username} {g}")
                removed.append(g)
            else:
                try:
                    self._run(["gpasswd", "-d", "--", username, g])
                    removed.append(g)
                    self.log.ok(f"Removed '{username}' from group '{g}'.")
                except subprocess.CalledProcessError as exc:
                    err = (exc.stderr or exc.stdout or str(exc)).strip()
                    raise RuntimeError(f"Failed removing '{username}' from '{g}': {err}") from exc

        return {
            "status": "dry-run" if self.dry_run else "ok",
            "action": "group_remove_member",
            "username": username,
            "removed": removed,
            "skipped": skipped,
        }

    def group_apply_preset(self, username: str, profile: str, ack_root_equiv: bool = False) -> dict[str, Any]:
        username = validate_identifier(username, "username")
        self._require_root("group preset")
        if profile not in GROUP_PRESETS:
            raise ValueError(f"Unknown preset '{profile}'. Valid presets: {', '.join(GROUP_PRESETS)}")
        spec = GROUP_PRESETS[profile]
        if spec["root_equivalent"] and not ack_root_equiv:
            raise ValueError(
                f"Preset '{profile}' grants root-equivalent access ({', '.join(spec['groups'])}). "
                "Re-run with --ack-root-equiv to explicitly confirm."
            )
        res = self.group_add_member(username, spec["groups"], create_missing=False)
        res["action"] = "group_preset"
        res["profile"] = profile
        return res

    # ── Atomic Sudoers Operations ────────────────────────────────────────

    def sudoers_enable(self, groupname: str) -> dict[str, Any]:
        groupname = validate_identifier(groupname, "groupname")
        self._require_root("sudoers enable")
        if not group_exists(groupname):
            raise KeyError(f"Group '{groupname}' does not exist. Create it first.")
        if not shutil.which("visudo"):
            raise RuntimeError("'visudo' not found; refusing to write sudoers without syntax validation.")

        target = Path("/etc/sudoers.d") / f"{groupname}-sudo"
        rule = f"%{groupname} ALL=(ALL:ALL) ALL\n"

        if target.exists():
            self.log.warn(f"Sudoers drop-in '{target}' already exists.")
            return {"status": "exists", "action": "sudoers_enable", "group": groupname, "path": str(target)}

        if self.dry_run:
            self.log.info(f"[DRY-RUN] Would validate via visudo and atomically install '{target}' (0440 root:root).")
            return {"status": "dry-run", "action": "sudoers_enable", "group": groupname, "path": str(target)}

        tmp_path: str | None = None
        try:
            fd, tmp_path = tempfile.mkstemp(prefix=f".{groupname}-sudo.", dir="/etc/sudoers.d")
            try:
                os.fchmod(fd, 0o440)
                os.fchown(fd, 0, 0)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(rule)
            except Exception:
                os.close(fd)
                raise

            # Validate before making the file visible to sudo
            self._run(["visudo", "-cf", tmp_path])
            os.replace(tmp_path, str(target))
            tmp_path = None
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).strip()
            raise RuntimeError(f"visudo syntax check failed for '{groupname}': {err}") from exc
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        self.log.ok(f"Enabled sudo access for group '%{groupname}' via '{target}'.")
        return {"status": "ok", "action": "sudoers_enable", "group": groupname, "path": str(target)}

    def sudoers_disable(self, groupname: str) -> dict[str, Any]:
        groupname = validate_identifier(groupname, "groupname")
        self._require_root("sudoers disable")
        target = Path("/etc/sudoers.d") / f"{groupname}-sudo"
        if not target.exists():
            self.log.warn(f"Sudoers drop-in '{target}' does not exist.")
            return {"status": "absent", "action": "sudoers_disable", "group": groupname, "path": str(target)}

        if self.dry_run:
            self.log.info(f"[DRY-RUN] Would remove '{target}'.")
            return {"status": "dry-run", "action": "sudoers_disable", "group": groupname, "path": str(target)}

        target.unlink()
        self.log.ok(f"Disabled sudo access for group '%{groupname}' (removed '{target}').")
        return {"status": "ok", "action": "sudoers_disable", "group": groupname, "path": str(target)}

    # ── Opt-In Permission & Lockfile Audit ───────────────────────────────

    def audit_perms(self, fix: bool = False) -> dict[str, Any]:
        if fix:
            self._require_root("audit-perms --fix")

        findings: list[dict[str, Any]] = []
        locks: list[dict[str, Any]] = []

        for lock in SHADOW_LOCK_FILES:
            if os.path.exists(lock):
                in_use = False
                if shutil.which("fuser"):
                    res = subprocess.run(["fuser", lock], capture_output=True, text=True)
                    in_use = res.returncode == 0
                locks.append({"path": lock, "in_use": in_use})
                self.log.warn(
                    f"Shadow lock present: {lock} ({'ACTIVE PROCESS' if in_use else 'no active holder detected — inspect before removing manually'})."
                )

        lsattr_bin = shutil.which("lsattr")
        for path_str, (exp_mode, exp_owner, exp_group) in ARCH_CANONICAL_PERMS.items():
            if not os.path.exists(path_str):
                continue
            st = os.stat(path_str)
            cur_mode = stat.S_IMODE(st.st_mode)
            cur_owner = pwd.getpwuid(st.st_uid).pw_name
            cur_group = grp.getgrgid(st.st_gid).gr_name

            immutable = False
            if lsattr_bin:
                res = subprocess.run([lsattr_bin, "-d", path_str], capture_output=True, text=True)
                if res.returncode == 0 and res.stdout:
                    attrs = res.stdout.split()[0]
                    immutable = "i" in attrs

            drift = (cur_mode != exp_mode) or (cur_owner != exp_owner) or (cur_group != exp_group)
            entry: dict[str, Any] = {
                "path": path_str,
                "current": f"{cur_mode:04o} {cur_owner}:{cur_group}",
                "expected": f"{exp_mode:04o} {exp_owner}:{exp_group}",
                "immutable": immutable,
                "drift": drift,
                "fixed": False,
            }

            if drift:
                self.log.warn(
                    f"Permission drift on {path_str}: current={entry['current']}, expected={entry['expected']}"
                    + (" [IMMUTABLE]" if immutable else "")
                )
                if fix:
                    if immutable:
                        self.log.warn(f"Skipping {path_str}: immutable bit (+i) is set; remove manually with chattr -i if intended.")
                    elif self.dry_run:
                        self.log.info(f"[DRY-RUN] Would chmod {exp_mode:04o} and chown {exp_owner}:{exp_group} {path_str}")
                    else:
                        uid = pwd.getpwnam(exp_owner).pw_uid
                        gid = grp.getgrnam(exp_group).gr_gid
                        os.chmod(path_str, exp_mode)
                        os.chown(path_str, uid, gid)
                        entry["fixed"] = True
                        self.log.ok(f"Restored {path_str} to {entry['expected']}.")
            findings.append(entry)

        if not any(f["drift"] for f in findings) and not locks:
            self.log.ok("All audited identity/sudoers permissions match Arch canonical defaults; no shadow locks present.")

        return {"status": "ok", "action": "audit_perms", "findings": findings, "locks": locks}


# ── Interactive fzf / Fallback TUI ───────────────────────────────────────────

def _fzf_pick(items: list[str], prompt: str, multi: bool = False) -> list[str]:
    if not items:
        return []
    if shutil.which("fzf") and sys.stdin.isatty():
        cmd = ["fzf", "--height=45%", "--layout=reverse", "--border", f"--prompt={prompt}"]
        if multi:
            cmd.append("-m")
        proc = subprocess.run(cmd, input="\n".join(items) + "\n", text=True, capture_output=True)
        if proc.returncode in (1, 130):  # No match or Esc cancel
            return []
        if proc.returncode == 0:
            return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    # Fallback numbered prompt
    for idx, item in enumerate(items, 1):
        print(f"  {idx}) {item}")
    raw = input(f"{prompt}(number(s), comma-separated, blank to cancel): ").strip()
    if not raw:
        return []
    chosen: list[str] = []
    for tok in raw.split(","):
        tok = tok.strip()
        if tok.isdigit() and 1 <= int(tok) <= len(items):
            chosen.append(items[int(tok) - 1])
    return chosen


def run_tui(core: AcctCore) -> int:
    if not core.dry_run and os.geteuid() != 0:
        core.log.warn("TUI mutating actions require root privileges (re-run with sudo, or use --dry-run / --gui).")

    menu = [
        "1) View User Info & Groups",
        "2) Add User",
        "3) Remove User",
        "4) Change User Password",
        "5) Recover User (existing /home)",
        "6) Repair User (unlock / faillock / skel)",
        "7) Add User to Group(s)",
        "8) Remove User from Group(s)",
        "9) Apply Group Preset (desktop / admin / containers)",
        "10) Create Group",
        "11) Delete Group",
        "12) Enable Group in Sudoers",
        "13) Disable Group in Sudoers",
        "14) Audit Permissions & Shadow Locks",
        "15) Exit",
    ]

    while True:
        print(f"\n{STYLE.cyan}{STYLE.bold}=== // {APP_NAME.upper()} v{APP_VERSION} // ==={STYLE.reset}")
        if core.dry_run:
            print(f"{STYLE.yellow}MODE: DRY-RUN (no host changes){STYLE.reset}")
        picked = _fzf_pick(menu, "acctctl> ", multi=False)
        if not picked or picked[0].startswith("15)"):
            break
        choice = picked[0].split(")")[0]

        try:
            if choice == "1":
                users = _fzf_pick(list_human_users(include_root=True), "User> ")
                if users:
                    print(json.dumps(core.user_info(users[0]), indent=2))
            elif choice == "2":
                u = input("New username: ").strip()
                shells = _fzf_pick(list_valid_shells(), "Shell> ")
                shell = shells[0] if shells else "/bin/bash"
                pw = read_password_secret(False)
                core.user_add(u, pw, shell)
            elif choice == "3":
                users = _fzf_pick(list_human_users(include_root=False), "Remove user> ")
                if users:
                    comp = input(f"Remove /home/{users[0]} as well? (y/N): ").strip().lower() == "y"
                    core.user_remove(users[0], complete=comp)
            elif choice == "4":
                users = _fzf_pick(list_human_users(include_root=True), "User> ")
                if users:
                    pw = read_password_secret(False)
                    core.user_passwd(users[0], pw)
            elif choice == "5":
                u = input("Username to recover: ").strip()
                shells = _fzf_pick(list_valid_shells(), "Shell> ")
                shell = shells[0] if shells else "/bin/bash"
                pw = read_password_secret(False)
                core.user_recover(u, pw, shell=shell)
            elif choice == "6":
                users = _fzf_pick(list_human_users(include_root=False), "Repair user> ")
                if users:
                    skel = input("Backup dotfiles and restore /etc/skel? (y/N): ").strip().lower() == "y"
                    core.user_repair(users[0], unlock=True, reset_faillock=True, reset_skel=skel)
            elif choice == "7":
                users = _fzf_pick(list_human_users(include_root=False), "User> ")
                if users:
                    grps = _fzf_pick(list_all_groups(), "Add to group(s)> ", multi=True)
                    if grps:
                        core.group_add_member(users[0], grps)
            elif choice == "8":
                users = _fzf_pick(list_human_users(include_root=False), "User> ")
                if users:
                    grps = _fzf_pick(get_user_groups(users[0]), "Remove from group(s)> ", multi=True)
                    if grps:
                        core.group_remove_member(users[0], grps)
            elif choice == "9":
                users = _fzf_pick(list_human_users(include_root=False), "User> ")
                if users:
                    profiles = [f"{k} — {v['description']}" for k, v in GROUP_PRESETS.items()]
                    p = _fzf_pick(profiles, "Preset> ")
                    if p:
                        prof = p[0].split(" — ")[0]
                        ack = False
                        if GROUP_PRESETS[prof]["root_equivalent"]:
                            ack = input(f"'{prof}' grants root-equivalent access. Type YES to confirm: ").strip() == "YES"
                        core.group_apply_preset(users[0], prof, ack_root_equiv=ack)
            elif choice == "10":
                g = input("New group name: ").strip()
                core.group_create(g)
            elif choice == "11":
                grps = _fzf_pick(list_all_groups(), "Delete group> ")
                if grps:
                    core.group_delete(grps[0])
            elif choice == "12":
                grps = _fzf_pick(list_all_groups(), "Enable sudoers for group> ")
                if grps:
                    core.sudoers_enable(grps[0])
            elif choice == "13":
                grps = _fzf_pick(list_all_groups(), "Disable sudoers for group> ")
                if grps:
                    core.sudoers_disable(grps[0])
            elif choice == "14":
                fix = input("Apply Arch canonical fixes for non-immutable drift? (y/N): ").strip().lower() == "y"
                print(json.dumps(core.audit_perms(fix=fix), indent=2))
        except (KeyboardInterrupt, EOFError):
            print()
            break
        except Exception as exc:
            core.log.error(str(exc))

    return 0


# ── Optional Unprivileged GTK3 Frontend (--gui) ──────────────────────────────

def launch_gui(dry_run: bool = False, allow_root_gui: bool = False) -> int:
    if os.geteuid() == 0 and not allow_root_gui:
        print(
            "Error: Do not run --gui as root (breaks Wayland and exposes GTK as UID 0).\n"
            "Run as your normal user; privileged actions automatically elevate via pkexec.\n"
            "(Pass --allow-root-gui only if you intentionally require root GTK.)",
            file=sys.stderr,
        )
        return 1

    try:
        import gi  # type: ignore
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk  # type: ignore
    except Exception as exc:
        print(f"Error: GTK3 (PyGObject) is not available for --gui mode: {exc}", file=sys.stderr)
        return 1

    script_path = os.path.abspath(__file__)

    def invoke_core(subargs: list[str], *, stdin_data: str | None = None, privileged: bool = True) -> tuple[bool, str]:
        base_cmd = [sys.executable, script_path, "--json"]
        if dry_run:
            base_cmd.append("--dry-run")
        base_cmd.extend(subargs)

        if privileged and not dry_run and os.geteuid() != 0:
            pkexec = shutil.which("pkexec")
            if not pkexec:
                return False, "polkit ('pkexec') is required for privileged GUI actions."
            cmd = [pkexec] + base_cmd
        else:
            cmd = base_cmd

        proc = subprocess.run(cmd, input=stdin_data, text=True, capture_output=True)
        if proc.returncode == 0:
            return True, proc.stdout.strip() or "Operation completed successfully."
        err = proc.stderr.strip() or proc.stdout.strip() or f"Exited with status {proc.returncode}"
        return False, err

    def show_dialog(parent: Any, kind: Any, title: str, text: str) -> None:
        dlg = Gtk.MessageDialog(
            transient_for=parent,
            flags=0,
            message_type=kind,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dlg.format_secondary_text(text)
        dlg.run()
        dlg.destroy()

    def make_button(label: str, icon: str, handler: Callable[[Any], None]) -> Any:
        btn = Gtk.Button.new()
        btn.set_label(label)
        btn.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
        btn.set_always_show_image(True)
        btn.connect("clicked", handler)
        return btn

    def populate_combo(combo: Any, items: list[str], placeholder: str) -> None:
        combo.remove_all()
        combo.append_text(placeholder)
        for item in items:
            combo.append_text(item)
        combo.set_active(0)

    win = Gtk.Window(title=f"{APP_NAME} v{APP_VERSION} — Account & Group Manager")
    win.set_default_size(680, 460)
    win.set_border_width(10)
    win.connect("destroy", lambda _w: Gtk.main_quit())

    notebook = Gtk.Notebook()
    notebook.set_tab_pos(Gtk.PositionType.LEFT)
    win.add(notebook)

    # Tab 1: Passwords
    pw_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, border_width=10)
    pw_user = Gtk.ComboBoxText()
    populate_combo(pw_user, list_human_users(include_root=True), "-- Select User --")
    pw_e1 = Gtk.Entry(visibility=False, placeholder_text="New password (spaces allowed)")
    pw_e2 = Gtk.Entry(visibility=False, placeholder_text="Confirm password")

    def on_set_pw(_btn: Any) -> None:
        u = pw_user.get_active_text()
        if not u or u.startswith("--"):
            show_dialog(win, Gtk.MessageType.ERROR, "Validation Error", "Choose a user.")
            return
        p1, p2 = pw_e1.get_text(), pw_e2.get_text()
        if not p1 or p1 != p2:
            show_dialog(win, Gtk.MessageType.ERROR, "Validation Error", "Passwords must be non-empty and match.")
            return
        ok, out = invoke_core(["user", "passwd", u, "--password-stdin"], stdin_data=f"{p1}\n")
        pw_e1.set_text("")
        pw_e2.set_text("")
        show_dialog(win, Gtk.MessageType.INFO if ok else Gtk.MessageType.ERROR, "Password Update", out)

    for w in (Gtk.Label(label="Change User Password", xalign=0), pw_user, pw_e1, pw_e2, make_button("Update Password", "dialog-ok", on_set_pw)):
        pw_box.pack_start(w, False, False, 0)
    notebook.append_page(pw_box, Gtk.Label(label="Passwords"))

    # Tab 2: Add / Remove / Recover User
    usr_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, border_width=10)
    u_name = Gtk.Entry(placeholder_text="Username (lowercase, e.g. alice)")
    u_shell = Gtk.ComboBoxText()
    populate_combo(u_shell, list_valid_shells(), "-- Select Shell --")
    u_pw1 = Gtk.Entry(visibility=False, placeholder_text="Password")
    u_pw2 = Gtk.Entry(visibility=False, placeholder_text="Confirm password")
    u_complete = Gtk.CheckButton(label="Remove home directory (-r) when deleting")

    def on_add_user(_btn: Any) -> None:
        u, sh, p1, p2 = u_name.get_text().strip(), u_shell.get_active_text(), u_pw1.get_text(), u_pw2.get_text()
        if not u or not sh or sh.startswith("--") or not p1 or p1 != p2:
            show_dialog(win, Gtk.MessageType.ERROR, "Validation Error", "Enter username, shell, and matching passwords.")
            return
        ok, out = invoke_core(["user", "add", u, "--shell", sh, "--password-stdin"], stdin_data=f"{p1}\n")
        show_dialog(win, Gtk.MessageType.INFO if ok else Gtk.MessageType.ERROR, "Add User", out)
        populate_combo(pw_user, list_human_users(include_root=True), "-- Select User --")

    def on_recover_user(_btn: Any) -> None:
        u, sh, p1, p2 = u_name.get_text().strip(), u_shell.get_active_text(), u_pw1.get_text(), u_pw2.get_text()
        sh = sh if sh and not sh.startswith("--") else "/bin/bash"
        if not u or not p1 or p1 != p2:
            show_dialog(win, Gtk.MessageType.ERROR, "Validation Error", "Enter username and matching passwords.")
            return
        ok, out = invoke_core(["user", "recover", u, "--shell", sh, "--password-stdin"], stdin_data=f"{p1}\n")
        show_dialog(win, Gtk.MessageType.INFO if ok else Gtk.MessageType.ERROR, "Recover User", out)

    def on_remove_user(_btn: Any) -> None:
        u = u_name.get_text().strip()
        if not u:
            show_dialog(win, Gtk.MessageType.ERROR, "Validation Error", "Enter username to remove.")
            return
        args = ["user", "remove", u]
        if u_complete.get_active():
            args.append("--complete")
        ok, out = invoke_core(args)
        show_dialog(win, Gtk.MessageType.INFO if ok else Gtk.MessageType.ERROR, "Remove User", out)

    btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    btn_row.pack_start(make_button("Add", "list-add", on_add_user), True, True, 0)
    btn_row.pack_start(make_button("Recover", "edit-redo", on_recover_user), True, True, 0)
    btn_row.pack_start(make_button("Remove", "list-remove", on_remove_user), True, True, 0)
    for w in (Gtk.Label(label="Account Lifecycle", xalign=0), u_name, u_shell, u_pw1, u_pw2, u_complete, btn_row):
        usr_box.pack_start(w, False, False, 0)
    notebook.append_page(usr_box, Gtk.Label(label="Users"))

    # Tab 3: Groups & Sudoers
    grp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, border_width=10)
    g_user = Gtk.ComboBoxText()
    populate_combo(g_user, list_human_users(include_root=False), "-- Select User --")
    g_name = Gtk.Entry(placeholder_text="Group name")

    def on_grp_action(sub: list[str], title: str) -> None:
        ok, out = invoke_core(sub)
        show_dialog(win, Gtk.MessageType.INFO if ok else Gtk.MessageType.ERROR, title, out)

    g_row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    g_row1.pack_start(
        make_button("Add Member", "list-add", lambda _b: on_grp_action(["group", "add-member", g_user.get_active_text() or "", g_name.get_text().strip()], "Add Member")),
        True, True, 0,
    )
    g_row1.pack_start(
        make_button("Remove Member", "list-remove", lambda _b: on_grp_action(["group", "remove-member", g_user.get_active_text() or "", g_name.get_text().strip()], "Remove Member")),
        True, True, 0,
    )
    g_row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    g_row2.pack_start(
        make_button("Enable Sudoers", "security-high", lambda _b: on_grp_action(["sudoers", "enable", g_name.get_text().strip()], "Enable Sudoers")),
        True, True, 0,
    )
    g_row2.pack_start(
        make_button("Disable Sudoers", "security-low", lambda _b: on_grp_action(["sudoers", "disable", g_name.get_text().strip()], "Disable Sudoers")),
        True, True, 0,
    )
    for w in (Gtk.Label(label="Groups & Sudoers", xalign=0), g_user, g_name, g_row1, g_row2):
        grp_box.pack_start(w, False, False, 0)
    notebook.append_page(grp_box, Gtk.Label(label="Groups & Sudoers"))

    win.show_all()
    Gtk.main()
    return 0


# ── CLI Argument Parser & Dispatch ───────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description="Unified Arch Linux user, group, sudoers, and account-integrity manager.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {APP_VERSION}")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose debug logging.")
    parser.add_argument("-d", "--dry-run", action="store_true", help="Simulate operations without modifying host state.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON results to stdout.")
    parser.add_argument("--log-file", default=DEFAULT_LOG_FILE, help=f"Audit log path (default: {DEFAULT_LOG_FILE}).")
    parser.add_argument("--gui", action="store_true", help="Launch unprivileged GTK3 frontend (uses pkexec for mutations).")
    parser.add_argument("--allow-root-gui", action="store_true", help="Permit running --gui as root (not recommended).")

    sub = parser.add_subparsers(dest="domain")

    # TUI explicit command
    sub.add_parser("tui", help="Launch interactive fzf/terminal menu.")

    # User domain
    p_user = sub.add_parser("user", help="Manage local user accounts and passwords.")
    u_sub = p_user.add_subparsers(dest="action", required=True)

    u_info = u_sub.add_parser("info", help="Show user UID, GID, shell, home, and groups.")
    u_info.add_argument("username")

    u_add = u_sub.add_parser("add", help="Create a new user (prompts for password or reads --password-stdin).")
    u_add.add_argument("username")
    u_add.add_argument("--shell", default="/bin/bash")
    u_add.add_argument("--password-stdin", action="store_true", help="Read password from stdin instead of interactive prompt.")

    u_rem = u_sub.add_parser("remove", help="Remove an existing user.")
    u_rem.add_argument("username")
    u_rem.add_argument("--complete", action="store_true", help="Also delete home directory and mail spool (-r).")

    u_pw = u_sub.add_parser("passwd", help="Change a user's password via chpasswd.")
    u_pw.add_argument("username")
    u_pw.add_argument("--password-stdin", action="store_true", help="Read password from stdin.")

    u_rec = u_sub.add_parser("recover", help="Recreate a removed user against their existing /home/<user>.")
    u_rec.add_argument("username")
    u_rec.add_argument("--shell", default="/bin/bash")
    u_rec.add_argument("--password-stdin", action="store_true", help="Read password from stdin.")
    u_rec.add_argument("--chown-home", action="store_true", help="Recursively chown /home/<user> even if original UID was preserved.")

    u_rep = u_sub.add_parser("repair", help="Unlock account, reset faillock, and/or backup+restore /etc/skel.")
    u_rep.add_argument("username")
    u_rep.add_argument("--no-unlock", action="store_true", help="Skip usermod -U.")
    u_rep.add_argument("--no-faillock", action="store_true", help="Skip faillock --reset.")
    u_rep.add_argument("--reset-skel", action="store_true", help="Backup conflicting dotfiles and copy fresh /etc/skel.")
    u_rep.add_argument("--skip", nargs="*", default=[], help="Skel filenames to skip when --reset-skel is set.")

    # Group domain
    p_grp = sub.add_parser("group", help="Manage groups, memberships, and tiered presets.")
    g_sub = p_grp.add_subparsers(dest="action", required=True)

    g_cr = g_sub.add_parser("create", help="Create a new group.")
    g_cr.add_argument("group")

    g_del = g_sub.add_parser("delete", help="Delete a non-protected, non-primary group.")
    g_del.add_argument("group")

    g_add = g_sub.add_parser("add-member", help="Add a user to one or more groups.")
    g_add.add_argument("username")
    g_add.add_argument("groups", nargs="+")
    g_add.add_argument("--create-missing", action="store_true", help="Create groups that do not yet exist.")

    g_rm = g_sub.add_parser("remove-member", help="Remove a user from one or more supplementary groups.")
    g_rm.add_argument("username")
    g_rm.add_argument("groups", nargs="+")

    g_pre = g_sub.add_parser("preset", help="Apply a least-privilege group preset to a user.")
    g_pre.add_argument("username")
    g_pre.add_argument("profile", choices=sorted(GROUP_PRESETS.keys()))
    g_pre.add_argument("--ack-root-equiv", action="store_true", help="Explicitly confirm root-equivalent presets (containers).")

    # Sudoers domain
    p_sudo = sub.add_parser("sudoers", help="Atomically manage /etc/sudoers.d/<group>-sudo drop-ins.")
    s_sub = p_sudo.add_subparsers(dest="action", required=True)
    s_en = s_sub.add_parser("enable", help="Validate with visudo and atomically enable sudo for a group.")
    s_en.add_argument("group")
    s_dis = s_sub.add_parser("disable", help="Remove /etc/sudoers.d/<group>-sudo.")
    s_dis.add_argument("group")

    # Audit domain
    p_aud = sub.add_parser("audit-perms", help="Audit Arch canonical permissions and shadow lockfiles (read-only by default).")
    p_aud.add_argument("--fix", action="store_true", help="Restore non-immutable permission/ownership drift to Arch defaults.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.gui:
        return launch_gui(dry_run=args.dry_run, allow_root_gui=args.allow_root_gui)

    logger = AuditLogger(log_path=args.log_file, verbose=args.verbose, quiet_console=args.json)
    logger.init_file()
    core = AcctCore(logger=logger, dry_run=args.dry_run)

    if args.domain is None or args.domain == "tui":
        return run_tui(core)

    try:
        result: dict[str, Any]
        if args.domain == "user":
            if args.action == "info":
                result = core.user_info(args.username)
            elif args.action == "add":
                pw = read_password_secret(args.password_stdin, confirm=not args.password_stdin)
                result = core.user_add(args.username, pw, shell=args.shell)
            elif args.action == "remove":
                result = core.user_remove(args.username, complete=args.complete)
            elif args.action == "passwd":
                pw = read_password_secret(args.password_stdin, confirm=not args.password_stdin)
                result = core.user_passwd(args.username, pw)
            elif args.action == "recover":
                pw = read_password_secret(args.password_stdin, confirm=not args.password_stdin)
                result = core.user_recover(args.username, pw, shell=args.shell, chown_home=args.chown_home)
            elif args.action == "repair":
                result = core.user_repair(
                    args.username,
                    unlock=not args.no_unlock,
                    reset_faillock=not args.no_faillock,
                    reset_skel=args.reset_skel,
                    skip_items=args.skip,
                )
            else:
                parser.error(f"Unknown user action: {args.action}")
                return 2
        elif args.domain == "group":
            if args.action == "create":
                result = core.group_create(args.group)
            elif args.action == "delete":
                result = core.group_delete(args.group)
            elif args.action == "add-member":
                result = core.group_add_member(args.username, args.groups, create_missing=args.create_missing)
            elif args.action == "remove-member":
                result = core.group_remove_member(args.username, args.groups)
            elif args.action == "preset":
                result = core.group_apply_preset(args.username, args.profile, ack_root_equiv=args.ack_root_equiv)
            else:
                parser.error(f"Unknown group action: {args.action}")
                return 2
        elif args.domain == "sudoers":
            if args.action == "enable":
                result = core.sudoers_enable(args.group)
            elif args.action == "disable":
                result = core.sudoers_disable(args.group)
            else:
                parser.error(f"Unknown sudoers action: {args.action}")
                return 2
        elif args.domain == "audit-perms":
            result = core.audit_perms(fix=args.fix)
        else:
            parser.print_help()
            return 0

        if args.json:
            print(json.dumps(result, indent=2))
        elif (args.domain == "user" and getattr(args, "action", None) == "info") or args.domain == "audit-perms":
            print(json.dumps(result, indent=2))
        return 0
    except KeyboardInterrupt:
        logger.warn("Interrupted by user.")
        return 130
    except Exception as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        else:
            logger.error(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
