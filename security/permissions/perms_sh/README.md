# perms.sh v4.0.1 — Interactive Daily-Driver Permissions Manager

`perms.sh` is the lightweight, interactive **Bash** daily driver for day-to-day ownership, mode, and ACL operations on Arch Linux. It unifies the legacy `perms.sh`, `perms2.sh`, and `perms3.sh` utilities into a single menu-driven CLI orchestrator with automatic `getfacl`/`setfacl` rollback.

> **Companion Engine:** Use `perms.sh` for fast, interactive single-directory or glob-targeted daily tweaks. Use `permctl` (`#!/bin/sh`) for vectorized system-wide audits, Zstandard snapshots, `pacman` mtree policy enforcement, and disaster recovery.

## What's New in v4.0.1

* **Unprivileged `--help` & `--dry-run`:** Argument parsing now executes before `sudo` escalation, so `-h`/`--help` and `-n`/`--dry-run` work without prompting for root.
* **Symlink-safe recursive `chmod`:** Replaced `chmod -R` on `pattern="*"` with `find -P -xdev ! -type l -exec chmod ... {} +` and added `-P` to recursive `getfacl` snapshots so symlinks are never dereferenced outside the target tree.
* **Safer default log path:** Moved default `LOG_FILE` from world-writable `/tmp/perms.log` to `/var/log/perms.log` (`0600`).
* **Chunked `ARG_MAX`-safe batches:** `backup_file()` and pattern-based `chown`/`chmod` process large target sets in 500-path chunks.
* **Accurate Arch reference & clean non-TTY output:** Fixed `440` symbolic text (`r--r-----`), updated `/etc/shadow` (`root:root 0600`) and `/var/www/` (`http:http 0755`) to Arch defaults, and suppressed ANSI spinner output when `stdout` is not a TTY.

## Safety & Architecture

* **Automatic Snapshot & Rollback:** Every mutation is preceded by a `getfacl -n -p` snapshot stored in a private `mktemp -d` session directory (`umask 077`). If `chown` or `chmod` fails, `rollback()` immediately restores the prior metadata via `setfacl --restore`.
* **Argv-Only & Timeout-Bounded:** No `eval` and no `source` of config files. Every external command runs through `run_cmd` with a hard `timeout --kill-after=10` cap (`PERMS_TIMEOUT`, default `3600s`).
* **Strict Confirmation on Critical Paths:** Targeting `/`, excluded system roots (`/dev`, `/proc`, `/sys`, `/run`, `/tmp`, `/mnt`, `/media`, `/lost+found`, `/etc/skel`), or running recursively on top-level system directories requires typing literal `YES`.

## Requirements

* **Required:** `bash >= 4.4`, `coreutils`, `findutils`, `grep`, `acl` (`getfacl`/`setfacl`), `glibc` (`getent`), `sudo`
* **Optional:** `pacman` (menu `2`), `zsh` (menu `5`), `fzf` (interactive pickers), `ncurses` (`tput`/`clear`)

## Installation

```bash
sudo install -Dm755 perms.sh /usr/local/bin/perms
```

## Usage & Options

```bash
perms [OPTIONS] [path]
```

| Flag | Description |
| :--- | :--- |
| `-r`, `-R`, `--recursive` | Start with recursive mode enabled (can be toggled live with `r` in the menu). |
| `-n`, `--dry-run` | Print the exact shell-quoted commands that would run without modifying anything (runs without `sudo`). |
| `--user=USER` | Override the default owner configured in `PERMS_CONFIG`. |
| `--group=GROUP` | Override the default group configured in `PERMS_CONFIG`. |
| `--no-fzf` | Use plain terminal prompts instead of `fzf` pickers. |
| `-h`, `--help` | Print usage, environment variables, and the `CHMOD_INDEX` reference table. |

### Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `PERMS_CONFIG` | `/etc/perms_config.cfg` | Stores `DEFAULT_USER` and `DEFAULT_GROUP` (parsed line-by-line, `0600`). |
| `PERMS_LOG` | `/var/log/perms.log` | Audit log path (created `0600`; degrades gracefully if unwritable). |
| `PERMS_TIMEOUT` | `3600` | Hard timeout in seconds for external commands. |
| `PERMS_SNAPSHOT_DIR` | *(temporary dir)* | Persist `getfacl` snapshots in this directory instead of deleting them on exit. |

## Interactive Menu Reference

| Key | Action |
| :--- | :--- |
| `1` | **Change Ownership / Permissions** — Choose owner-only, mode-only, or both; supports glob patterns (`*`, `*.sh`, `*.conf`, etc.) with `fzf` selection and automatic rollback. |
| `2` | **Compare Package Permissions** — Runs `pacman -Qkk` (optionally scoped to the current target path) to report UID, GID, or mode mismatches. |
| `3` | **Get Directory ACL** — Displays POSIX ACLs via `getfacl` (respects recursive mode). |
| `4` | **Help** — Displays usage and the `CHMOD_INDEX` / Arch canonical defaults table. |
| `5` | **CompAudit (Zsh)** — Runs `autoload -Uz compaudit && compaudit` to list insecure Zsh completion paths. |
| `6` | **Exit** — Cleanly exits and reclaims the temporary snapshot directory. |
| `d` | **Change Target Path** — Switch working target via `fzf` (with `ls -ld` preview) or manual entry. |
| `r` | **Toggle Recursive Mode** — Live toggle between single-path and recursive operations. |

## Examples

```bash
# Launch interactive menu on the current directory
sudo perms

# Preview recursive ownership/permission changes on a project without root
perms -rn --user=andro --group=wheel ./my-project

# Work on /etc/nginx with snapshots preserved for manual inspection
sudo PERMS_SNAPSHOT_DIR=/var/tmp/perms-snaps perms /etc/nginx
```