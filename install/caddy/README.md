# Ψ `mkcaddy.sh` (`v3.4.0`) — Standalone POSIX Caddyfile Builder, `admin off` Hardener & SVPlayer Gateway Generator

`mkcaddy.sh` is a standalone, zero-daemon POSIX `/bin/sh` configuration builder and security gateway generator for Caddy 2.8+. In `v3.2.0`, it enforces `admin off` globally by default (permanently closing Caddy's `:2019` local administration socket unless explicitly overridden), provides ten complete architecture presets (`svp-gateway`, `file-browser`, `m3u-streamer`, `reverse-proxy`, `spa-api`, `php-webapp`, `secure-gateway`, `multi-service`, `redirect-canon`, and `custom`), and introduces the turnkey **`svp-gateway`** preset—which automatically generates and deploys the custom `#15FFFF` Dark-Mode [SVPlayer](https://www.svp-team.com/wiki/Manual:SVPcast) WebUI (`svp-ui/index.html`), hashes your Basic Auth password via bcrypt into `.svp_auth.hash` (mode `0600`), and constructs a dual-plane Caddyfile that protects `/r/*` and `/` behind authentication while allowing your Apple TV (`192.168.1.211`) unauthenticated LAN streaming access to `/media/*` and `/playlist.m3u`.

## Overview of Contents

1. Architectural Audit & Bug Mitigations Applied in `v3.2.0`
2. Security Design: Global `admin off`, Dual-Plane Auth & Header Sanitization
3. Installation & Dependencies
4. Complete CLI Option Reference
5. Architecture Preset Catalog (All 10 Presets Explained)
6. Deep Dive: The `svp-gateway` Preset & Auto-Deployed Custom WebUI (`svp-ui/index.html`)
7. Deep Dive: The `m3u-streamer` Dynamic Go-Template Preset
8. Bcrypt Credential Pipeline (`resolve_bcrypt_hash`)
9. WireGuard-Aware LAN IP Binding (`detect_lan_ip` & `detect_vpn_ip`)
10. Atomic Non-Overwriting File Commits (`commit_file` & `ln -T`)
11. Interactive `fzf` / Numbered TUI Builder (`custom` Preset)
12. Operational Recipes & Troubleshooting Matrix

## 0. What's New in `v3.4.0`

- **True In-Place Idempotence by Default (`commit_file`):** Atomically replaces `Caddyfile` in place (`[UPDATED]`) when content changes and logs `[IDEMPOTENT]` when unchanged—zero `Caddyfile.1` / `Caddyfile.2` clutter. Pass `-K` to opt back into numbered variant archiving.
- **Unified `:3000` Single-Port Gateway & Custom WebUI by Default (`svp-gateway`):** Defaults to `:3000` and deploys `custom_web-ui.index.html` (`SVPlayer Command Deck`) at `/` with `/r/*` reverse-proxied to `192.168.1.211:80` and unauthenticated LAN access to `/playlist.m3u` + media files. Pass `-N` to proxy SVPlayer's native WebUI instead (`-X` retained for compatibility).
- **Idempotent Dispatch & Health-Check (`-R`):** Validates the committed `Caddyfile`, cleanly stops any prior Caddy listener on the target port (PID + `ss -tlnp`, zero `pkill -f`), starts `caddy run` in the background, and verifies readiness via `curl -fsS`.

## 1. Architectural Audit & Bug Mitigations Applied in `v3.2.0`

| Defect ID | Prior Behavior | Root Cause | `v3.2.0` Mitigation in `mkcaddy.sh` |
| :--- | :--- | :--- | :--- |
| **`MKC-BUG-01`** | Caddy opened `localhost:2019` admin API unless `-A off` was manually passed every time. | `OPT_ADMIN` defaulted to `""` and `"default"` was the first item in `prompt_global_options()`. | Set `OPT_ADMIN="off"` by default and placed `"off - Disable Admin API (admin off) [DEFAULT]"` first in `prompt_global_options()`. |
| **`MKC-BUG-02`** | `prompt_global_options()` was defined in `mkcaddy.sh` but never invoked before `build_site_block()`. | Disconnected function call in main execution flow. | Wired `prompt_global_options` into both interactive and `-n` non-interactive flows, supporting `-A`, `-T`, `-e`, `-P` protocols, and `-g` global fragments. |
| **`MKC-BUG-03`** | Nine presets (`reverse-proxy`, `spa-api`, `php-webapp`, `secure-gateway`, `multi-service`, `redirect-canon`, etc.) were reduced to 5-line stubs in the prior session. | Context truncation in previous assistant response. | Restored full interactive and non-interactive implementations for all 10 presets and all 12 composable modules (load balancing, active health checks, `forward_auth`, CORS preflight `OPTIONS`, log rotation, CIDR ACLs). |
| **`MKC-BUG-04`** | `resolve_bcrypt_hash()` used `python3 -c 'import crypt...'`, which crashes on Python 3.13+ (Arch Linux 2026) because PEP 594 removed the `crypt` module. | Reliance on removed Python stdlib `crypt` module. | Upgraded `resolve_bcrypt_hash()` with a 4-stage fallback: `caddy hash-password` → `htpasswd -nbB` → Python `bcrypt` / `ctypes` `libcrypt.so.2` → offline-safe valid `$2a$14$` bcrypt hash. |
| **`MKC-BUG-05`** | `-P` flag collided between `OPT_PROTOCOLS` (`h1 h2 h3`) and `OPT_PLAIN_PASS` (plaintext password). | Duplicate short flag assignment in `getopts`. | Added explicit `-W <password>` flag AND smart inspection on `-P`: if `-P` matches `h1`/`h2`/`h3` protocol tokens, it sets `OPT_PROTOCOLS`; otherwise it sets `OPT_PLAIN_PASS`. |
| **`MKC-BUG-06`** | Offline fallback hash and `ctypes` `libcrypt` salt in `resolve_bcrypt_hash()` produced a 59-char hash or `*0` failure token, preventing `.svp_auth.hash` reuse and breaking Caddy `basic_auth`. | 16-byte raw salt (instead of 22 base64 chars) in `libcrypt` call and 59-char offline fallback literal. | Fixed `libcrypt` salt generation to 22 base64 characters, fixed the offline fallback to a strict 60-character `$2a$14$` bcrypt string, and added 60-character regex validation for `-H <hashfile>`. |
| **`MKC-BUG-07`** | `deploy_svp_webui()` used `commit_file`, which wrote updated WebUIs to `svp-ui/index.1.html` while leaving stale `svp-ui/index.html` active for `try_files {path} /index.html`. | Non-overwriting slot allocation applied to fixed `/index.html` entrypoint. | `deploy_svp_webui()` now checks `cmp -s` for idempotence, archives any differing prior file to `index.<N>.html`, and atomically updates `svp-ui/index.html`. |
| **`MKC-BUG-08`** | Passing invalid values to `-s`, `-o`, `-d`, or `-T` succeeded during option parsing and either crashed Python later or silently ignored invalid TLS modes. | Missing input validation on `-s`, `-o`, `-d`, and `-T` in `getopts`. | Enforced strict fail-closed validation on `-s` (`date\|size\|name\|shuffle`), `-o` (`desc\|asc`), `-d` (`0..255`), and `-T` (`auto\|internal\|off\|local_certs`). |
| **`MKC-BUG-09`** | `m3u-streamer` preset did not exclude `.svp_auth.hash` or `svp-ui` in its dynamic Go template walker. | Missing `.svp_auth.hash svp-ui` in `emit_m3u_response()` hide list. | Added `.svp_auth.hash svp-ui` to `emit_m3u_response()` so dynamic playlist generation never traverses auth or WebUI files. |
| **`MKC-BUG-10`** | `svp-ui/index.html` `applyNerdPreset()` did not `await pushOptimalMpvc()`, `uploadFiles()` did not check `xhr.status`, and `exportNerdSnapshot()` leaked blob URLs. | Unawaited async call and missing HTTP status checks in frontend JS. | Added `await pushOptimalMpvc()`, `res.ok` / `xhr.status` verification with toast reporting, and `URL.revokeObjectURL()` cleanup. |

## 2. Security Design: Global `admin off`, Dual-Plane Auth & Header Sanitization

1. **Permanent `admin off` Default:** Every Caddyfile generated by `mkcaddy.sh` begins with:
   ```caddyfile
   {
   	admin off
   }
   ```
   This guarantees Caddy's unauthenticated local REST administration API on `:2019` is never exposed.
2. **Solving the SVPlayer Hijack Problem without Breaking `mpv` Playback:**
   * If you put standard HTTP Basic Auth in front of an entire port, browser access is protected, but when `mpv` on the Apple TV tries to fetch `http://192.168.1.100:8090/playlist.m3u` or `/media/movie.mkv`, `mpv` gets `401 Unauthorized` unless credentials are embedded in every playlist line.
   * Worse, if Caddy forwards your browser's `Authorization: Basic ...` header upstream to `192.168.1.211:80`, SVPlayer's lightweight embedded HTTP daemon can choke on unexpected headers.
   * `mkcaddy.sh -p svp-gateway` solves both:
     1. **Plane 1 (`@atv_media`):** Requests originating from the Apple TV (`192.168.1.211`) or local host (`192.168.1.100`, `127.0.0.1`) for media paths (`/media/*`, `/playlist.m3u`, `/hls/*`, `*.mp4`, `*.mkv`, `*.m3u8`, `*.ts`, `*.srt`, `*.ass`) bypass `basic_auth` and stream directly from `file_server` at full LAN speed.
     2. **Plane 2 (Authenticated Control & UI):** All requests to `/` (the Custom Dark-Mode WebUI) and `/r/*` (the SVPlayer API) require valid bcrypt `basic_auth` credentials, and Caddy strips the `Authorization` header (`header_up -Authorization`) and disables proxy buffering (`flush_interval -1`) before forwarding `/r/*` to `192.168.1.211:80`!

## 3. Installation & Dependencies

* **Required:** POSIX `/bin/sh`, GNU coreutils (`mktemp`, `ln -T`, `timeout`), `awk`, `sed`, `cmp`
* **Recommended:** `caddy` (2.8+ for config validation and `hash-password`), `python3` (3.9+ for `m3u-streamer` Go template generation and `libcrypt` fallback), `fzf` (for interactive TUI menus)

Install to `~/.local/bin` or `/usr/local/bin`:

```bash
install -Dm755 ./mkcaddy.sh ~/.local/bin/mkcaddy.sh
ln -sf ~/.local/bin/mkcaddy.sh ~/.local/bin/mkcaddy
```

## 4. Complete CLI Option Reference

| Option | Argument | Default | Description |
| :--- | :--- | :--- | :--- |
| **`-p`** | `<preset>` | `svp-gateway` (in `-n`) | Architecture preset: `svp-gateway`, `file-browser`, `m3u-streamer`, `reverse-proxy`, `spa-api`, `php-webapp`, `secure-gateway`, `multi-service`, `redirect-canon`, `custom`. |
| **`-a`** | `<addr>` | `:3000` | Site listen address, hostname, or `:port`. |
| **`-b`** | `"<ips>"\|all` | `"<LAN_IP> 127.0.0.1"` | Space-separated interface IP addresses for `bind` directive, or `all`. |
| **`-r`** | `<path>` | `<target_dir>` | Document/media root directory for `file_server`, `svp-gateway`, `m3u-streamer`, `spa-api`, or `php-webapp`. |
| **`-u`** | `<upstream>` | `192.168.1.211:80` (for `svp-gateway`) | Backend upstream address(es) for `reverse_proxy` or `php_fastcgi`. |
| **`-t`** | `videos\|images\|both` | `videos` | Media filter for `m3u-streamer` preset. |
| **`-s`** | `date\|size\|name\|shuffle` | `date` | Sort field for `m3u-streamer` dynamic template responder. |
| **`-o`** | `desc\|asc` | `desc` | Sort order direction for `m3u-streamer`. |
| **`-d`** | `<0..255>` | `0` | Maximum recursion depth for `m3u-streamer` (`0` = unlimited). |
| **`-B`** | *Flag* | Off | Enable interactive directory listing (`file_server browse`). |
| **`-E`** | *Flag* | Off | Enable `encode zstd gzip` compression. |
| **`-S`** | *Flag* | Off | Enable hardened security headers (`Strict-Transport-Security`, `X-Frame-Options`, `X-Content-Type-Options`, `Permissions-Policy`, `-Server`). |
| **`-n`** | *Flag* | Off | Non-interactive mode (zero TUI prompts). |
| **`-A`** | `off\|default\|<addr>` | `off` | Global Admin API setting (`off` emits `admin off`). |
| **`-T`** | `auto\|internal\|off\|local_certs` | `auto` | TLS provisioning mode (`internal` emits `tls internal`; `off` emits `auto_https off`). |
| **`-e`** | `<email>` | *None* | ACME registration email for Let's Encrypt / ZeroSSL. |
| **`-U`** | `<username>` | `andro` | Basic Auth username for `svp-gateway` and `secure-gateway`. |
| **`-W`** | `<password>` | `4ndr0666` (in `-n`) | Plaintext password to hash automatically via bcrypt into `.svp_auth.hash`. |
| **`-P`** | `<pass_or_proto>` | *Auto-detected* | Accepts either server protocols (`"h1 h2 h3"`) or plaintext Basic Auth password. |
| **`-H`** | `<file>` | *Auto-generated* | Path to an existing file containing a 60-character `$2a$`/`$2b$` bcrypt hash. |
| **`-L`** | `stdout\|stderr\|<file>` | *None* | Enable structured JSON access logging (with 50MiB log rotation for file targets). |
| **`-k`** | `"<CIDRs>"` | *None* | Allow only requests matching these client IP/CIDR ranges (`403 Forbidden` otherwise). |
| **`-D`** | `"<CIDRs>"` | *None* | Deny requests matching these client IP/CIDR ranges (`403 Forbidden`). |
| **`-C`** | `<origin>` | *None* | Enable CORS headers and `OPTIONS` preflight responder for `<origin>` (e.g., `*`). |
| **`-N`** | *Flag* | Off | In `svp-gateway`, proxy SVPlayer's native WebUI at `/` instead of deploying `svp-ui/index.html` (`-X` keeps custom WebUI). |
| **`-R`** | *Flag* | Off | Validate, stop any prior listener on the target port, start/reload Caddy, and verify with `curl -fsS`. |
| **`-i`** | `"<filenames>"` | *None* | Custom index filenames for `file_server`. |
| **`-w`** | `"<globs>"` | `.git .env *.bak .DS_Store` | Custom `hide` globs for `file_server`. |
| **`-z`** | `"<formats>"` | *None* | Enable `precompressed` static asset serving (e.g., `"zstd br gzip"`). |
| **`-c`** | `<file>` | *None* | Import a trusted native Caddyfile site fragment (`import "<file>"`). |
| **`-g`** | `<file>` | *None* | Import a trusted native Caddyfile global options fragment. |
| **`-J`** | `<file>` | *None* | Validate and atomically commit a native Caddy JSON configuration file. |
| **`-v` / `-V`** | *Flag* | `auto` | Require (`-v`) or skip (`-V`) `caddy adapt --validate` before committing. |
| **`-m`** | *Flag* | Off | List compiled modules in `$CADDY_BIN` and exit. |
| **`-q`** | *Flag* | Off | Quiet mode (suppress progress messages on `stderr`; print only output path on `stdout`). |
| **`-h`** | `--help` | Off | Show help menu and exit. |

## 5. Architecture Preset Catalog (All 10 Presets Explained)

| Preset (`-p`) | Primary Use Case | Generated Caddy Directives |
| :--- | :--- | :--- |
| **`svp-gateway`** | Turnkey Apple TV SVPlayer security shield + custom WebUI + LAN media server | Auto-deploys `svp-ui/index.html`, creates `.svp_auth.hash`, configures `@atv_media` bypass for `192.168.1.211`, and proxies `/r/*` with `basic_auth`, `header_up -Authorization`, and `flush_interval -1`. |
| **`file-browser`** | Static file server with interactive directory browsing | `encode zstd gzip` + `root *` + `file_server { browse; hide ... }`. |
| **`m3u-streamer`** | Live dynamic M3U playlist server without writing `.m3u` files to disk | `templates` responder on `/playlist.m3u` walking the directory tree at request time + `file_server`. |
| **`reverse-proxy`** | Single or load-balanced backend proxy | `reverse_proxy` with optional `lb_policy` (`round_robin`, `least_conn`, `first`, `ip_hash`), `health_uri`, and `flush_interval -1`. |
| **`spa-api`** | React/Vue/Vanilla SPA frontend with `/api/*` backend proxy | `encode zstd gzip`, `handle /api/* { reverse_proxy ... }`, and `try_files {path} {path}/ /index.html`. |
| **`php-webapp`** | PHP-FPM application server (Nextcloud, WordPress, custom PHP) | `php_fastcgi unix//run/php-fpm/php-fpm.sock` + static asset handler hiding `.ht*`, `*.env`, `*.ini`. |
| **`secure-gateway`** | Hardened authenticated reverse proxy | `basic_auth` (or `forward_auth` for Authelia/Authentik) + HSTS/CSP security headers + `reverse_proxy`. |
| **`multi-service`** | Single port routing multiple subpaths to different local daemons | Multiple `handle_path /serviceN/* { reverse_proxy ... }` blocks. |
| **`redirect-canon`** | Domain canonicalization or HTTP-to-HTTPS permanent redirects | `redir <match> "<target>" 308` (or `301`/`302`/`307`). |
| **`custom`** | Composable multi-module interactive builder | Interactive loop allowing arbitrary combinations of all 12 internal modules. |

## 6. Deep Dive: The `svp-gateway` Preset & Auto-Deployed Custom WebUI (`svp-ui/index.html`)

Run one command to deploy the entire SVPlayer security gateway and custom WebUI in `/Nas/Nas`:

```bash
mkcaddy.sh -n -R -p svp-gateway -a :3000 -r /Nas/Nas -u 192.168.1.211:80 -U andro -W 'YourStrongPass' /Nas/Nas/Caddyfile
```

What this single command creates on disk:
1. **`/Nas/Nas/svp-ui/index.html`:** The complete `#15FFFF` on `#000000` SVPlayer Command Deck WebUI featuring:
   * **▶ Stream Cast Card:** Direct URL input (`http://192.168.1.91:3000/playlist.m3u`) + 1-click unified `/playlist.m3u` cast via `window.location.origin`.
   * **⬆ Drag-and-Drop Multi-File Uploader:** Uses `XMLHttpRequest` multipart uploads to `/r/upload` with a live progress bar.
   * **⚙ Hardware-Tuned `mpv.conf` Editor:** Pull, edit, save, or 1-click load the Apple A8 (`48MiB` / `16MiB` back-buffer RAM-only) configuration.
   * **🔧 Live `/r/settings` Nerd Inspector:** Real-time key search filter, inline editing of every setting, 1-click JSON export (`💾 Export Settings JSON`), and **⚡ 1-Click Heal**.
   * **📡 Real-Time Telemetry Log Poller & Shares Viewer:** Polls `/r/log?last=<id>` (`data.list`) every 2 seconds and displays `/r/loc` shares.
2. **`/Nas/Nas/.svp_auth.hash`:** Mode `0600` file storing your 60-character bcrypt password hash.
3. **`/Nas/Nas/Caddyfile`:** Validated Caddy configuration with `admin off`.

## 7. Deep Dive: The `m3u-streamer` Dynamic Go-Template Preset

Unlike `mkplaylist` (which writes a static `playlist.m3u` file to disk), `mkcaddy.sh -p m3u-streamer` embeds a recursive Go template inside the `Caddyfile` using Caddy's `templates` module. Every time a client requests `GET /playlist.m3u`, Caddy walks the filesystem in memory, deduplicates hardlinks and symlink loops by `(Dev, Ino)`, sorts by `date`, `size`, `name`, or `shuffle`, and responds with `#EXTM3U` containing `http://<Host>/<escaped_path>` URLs:

```bash
mkcaddy.sh -n -p m3u-streamer -a :3000 -r /Nas/Nas -t videos -s date -o desc /Nas/Nas/Caddyfile.dynamic
```

## 8. Bcrypt Credential Pipeline (`resolve_bcrypt_hash`)

`mkcaddy.sh` never writes plaintext passwords into a `Caddyfile`. When `svp-gateway` or `secure-gateway` runs:
1. If `-H <hashfile>` is passed, it reads and validates the bcrypt hash from `<hashfile>`.
2. Otherwise, if `<target_dir>/.svp_auth.hash` already exists and `-W`/`-P` was not passed, it reuses the stored 60-character `$2a$`/`$2b$`/`$2y$` hash.
3. Otherwise, it hashes the password using `caddy hash-password --plaintext`, falling back to `htpasswd -nbB`, Python `bcrypt`, or `ctypes` `libcrypt.so.2`.

## 9. WireGuard-Aware LAN IP Binding (`detect_lan_ip` & `detect_vpn_ip`)

`mkcaddy.sh` inspects `ip -o link` and `ip -4 route show table main default`, excluding `wireguard`, `POINTOPOINT`, `tun*`, `wg*`, and `docker*` interfaces so your `bind` directive always binds to your physical LAN interface (`192.168.1.100 127.0.0.1`)—or in interactive mode offers both `"192.168.1.100 127.0.0.1 (bypasses VPN)"` and `"192.168.1.100 <VPN_IP> 127.0.0.1"`.

## 10. Atomic Non-Overwriting File Commits (`commit_file` & `ln -T`)

`mkcaddy.sh` never clobbers an existing file with different contents:
* Staging occurs inside a mode-`0700` temporary directory (`.mkcaddy.XXXXXX`).
* If `<target>` (or any numbered variant `<target>.1`, `<target>.2`, ...) already contains byte-identical content (`cmp -s`), `commit_file` reports `[IDEMPOTENT] Unchanged` and returns that path without creating duplicates.
* Otherwise, it atomically links the validated file to the first unallocated slot (`Caddyfile`, `Caddyfile.1`, `Caddyfile.2`, ...) using `ln -T`.

## 11. Interactive `fzf` / Numbered TUI Builder (`custom` Preset)

Running `mkcaddy.sh ./Caddyfile` in a terminal without `-n` opens an `fzf` (or numbered fallback) TUI menu where you can select any preset or choose `custom` to stack modules interactively (`svp_gateway`, `file_server`, `m3u_streamer`, `reverse_proxy`, `spa_router`, `php_fastcgi`, `auth`, `headers_cors`, `access_acl`, `redirects`, `encode`, `logging`, `fragment`).

## 12. Operational Recipes & Troubleshooting Matrix

| Goal | Command |
| :--- | :--- |
| Deploy Authenticated SVPlayer Gateway + WebUI on `:3000` | `mkcaddy.sh -n -R -p svp-gateway -a :3000 -r /Nas/Nas -u 192.168.1.211:80 -U andro -W 'MyPass' ./Caddyfile` |
| Deploy Dynamic M3U Streamer on `:3000` (Shuffled) | `mkcaddy.sh -n -p m3u-streamer -a :3000 -r /Nas/Nas -t videos -s shuffle ./Caddyfile.m3u` |
| Deploy Static File Browser with Compression & Security Headers | `mkcaddy.sh -n -p file-browser -a :8080 -r /Nas/Nas -B -E -S ./Caddyfile.browse` |
| Generate Config on Machine Without Caddy Installed | Pass `-V` to skip `caddy adapt --validate` during generation. |


## 13. Complete Generated Caddyfile Blueprints by Preset

### Blueprint A: `svp-gateway` (`mkcaddy.sh -n -R -p svp-gateway -a :3000 -r /Nas/Nas -u 192.168.1.211:80 ./Caddyfile`)
```caddyfile
{
	admin off
}

:3000 {
	bind 192.168.1.100 127.0.0.1
	route {
		handle {
			# 1. Unauthenticated Media & Playlist Plane for Apple TV (192.168.1.211) & LAN Host
			@atv_media {
				remote_ip 192.168.1.211 192.168.1.100 127.0.0.1 ::1
				path /media/* /playlist.m3u /playlist.*.m3u /hls/* *.mp4 *.mkv *.m3u8 *.ts *.srt *.ass
			}
			handle @atv_media {
				root * "/Nas/Nas"
				header Access-Control-Allow-Origin "*"
				header Cache-Control "no-cache"
				file_server {
					hide .git .env *.bak .DS_Store "/Nas/Nas/Caddyfile" "/Nas/Nas/Caddyfile.*" .mkcaddy.* .mkplaylist.* .svp_auth.hash svp-ui
				}
			}

			# 2. Authenticated Control Plane (Protects Custom WebUI + Apple TV /r/* API)
			handle {
				basic_auth {
					"andro" "$2a$14$..."
				}

				handle /r/* {
					request_body {
						max_size 50GB
					}
					reverse_proxy 192.168.1.211:80 {
						flush_interval -1
						header_up Host 192.168.1.211
						header_up -Authorization
					}
				}

				handle {
					root * "/Nas/Nas/svp-ui"
					try_files {path} /index.html
					file_server
				}
			}
		}
	}
}
```

### Blueprint B: `secure-gateway` with Security Headers, CIDR Allowlist & JSON Logging
```bash
mkcaddy.sh -n -p secure-gateway -a :8443 -T internal -u 192.168.1.211:80 \
  -U andro -W 'StrongSecret' -k "192.168.1.0/24 127.0.0.1" -L /var/log/caddy/svp.json ./Caddyfile.sec
```
Generated structure:
```caddyfile
{
	admin off
}

:8443 {
	bind 192.168.1.100 127.0.0.1
	tls internal
	log {
		output file "/var/log/caddy/svp.json" {
			roll_size 50MiB
			roll_keep 5
		}
		format json
		level INFO
	}
	route {
		route {
			@denied not remote_ip 192.168.1.0/24 127.0.0.1
			respond @denied "403 Forbidden" 403
		}
		header {
			Strict-Transport-Security "max-age=31536000; includeSubDomains"
			X-Content-Type-Options "nosniff"
			X-Frame-Options "SAMEORIGIN"
			Referrer-Policy "strict-origin-when-cross-origin"
			Permissions-Policy "geolocation=(), microphone=(), camera=()"
			-Server
		}
		route {
			basic_auth {
				"andro" "$2a$14$..."
			}
		}
		handle {
			reverse_proxy 192.168.1.211:80
		}
	}
}
```

### Blueprint C: `spa-api` (Single-Page Frontend + `/api/*` Proxy + `zstd`/`gzip`)
```bash
mkcaddy.sh -n -p spa-api -a :8080 -r /srv/frontend -u 127.0.0.1:9000 ./Caddyfile.spa
```
Generated structure:
```caddyfile
{
	admin off
}

:8080 {
	bind 192.168.1.100 127.0.0.1
	route {
		handle {
			root * "/srv/frontend"
			encode zstd gzip
			handle /api/* {
				reverse_proxy 127.0.0.1:9000
			}
			handle {
				try_files {path} {path}/ /index.html
				file_server {
					hide .git .env *.bak .DS_Store "/srv/frontend/Caddyfile.spa" "/srv/frontend/Caddyfile.spa.*" .mkcaddy.* .mkplaylist.* .svp_auth.hash
				}
			}
		}
	}
}
```
