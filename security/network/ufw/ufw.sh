#!/usr/bin/env bash
# Author: 4ndr0666
set -euo pipefail
#================= // UFW.SH //
# VPN backend: MegaVPN (WireGuard, driven via NetworkManager `nmcli`),
# DNS backend: NetworkManager / resolvconf (openresolv) with systemd-resolved
# and static resolv.conf fallbacks.
# Hardening includes CVE-2026-98432 mitigation (MPTCP disablement, TCP SYN/RCU
# handshake surface reduction, active MPTCP socket auditing, and dmesg/journal
# crash inspection for ip_options_build / tcp_v4_syn_recv_sock).

# Use color variables for logging if the terminal supports it.
if command -v tput >/dev/null 2>&1 && grep -q '[0-9]' < <(tput colors 2>/dev/null); then
	OK="$(tput setaf 6)[OK]$(tput sgr0)"
	ERROR="$(tput setaf 1)[ERROR]$(tput sgr0)"
	NOTE="$(tput setaf 3)[NOTE]$(tput sgr0)"
	INFO="$(tput setaf 4)[INFO]$(tput sgr0)"
	WARN="$(tput setaf 1)[WARN]$(tput sgr0)"
	CAT="$(tput setaf 6)[ACTION]$(tput sgr0)"
	RESET="$(tput sgr0)"
else
	OK="[OK]"
	ERROR="[ERROR]"
	NOTE="[NOTE]"
	INFO="[INFO]"
	WARN="[WARN]"
	CAT="[ACTION]"
	RESET=""
fi

# --- Global Variables and Constants ---
readonly DEFAULT_SWAPPINESS=60

declare -i SILENT=0 DRY_RUN=0 VPN_FLAG=0 JD_FLAG=0 BACKUP_FLAG=0 STATUS_FLAG=0 RESOLV_BACKUP_CREATED=0 DISCONNECT_FLAG=0 HARDEN_PROFILES_FLAG=0
declare -i SWAPPINESS_VAL="$DEFAULT_SWAPPINESS"
declare -i SWAPPINESS_EXPLICIT=0 # 1 only if --swappiness was actually passed; see configure_sysctl
declare -i UFW_SUPPORTS_COMMENT=1
declare -i CLEANUP_RAN=0
declare -i LOG_INITIALIZED=0

# Separate declaration and assignment for Shellcheck SC2155 compliance.
SCRIPT_NAME=""
SCRIPT_NAME="$(basename -- "${BASH_SOURCE[0]:-$0}")"
readonly SCRIPT_NAME

# Resolve the invoking user's home directory so logs land in the operator's
# ~/.local/share/logs/ufw.log even when invoked via `sudo ufw.sh`.
INVOKING_HOME="$HOME"
if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]] && command -v getent >/dev/null 2>&1; then
	sudo_home="$(getent passwd "$SUDO_USER" | awk -F: '{print $6}' || true)"
	if [[ -n "$sudo_home" && -d "$sudo_home" ]]; then
		INVOKING_HOME="$sudo_home"
	fi
	unset sudo_home
fi
readonly INVOKING_HOME

# Paths (overridable via environment variables for isolated testing)
LOG_DIR="${UFW_LOG_DIR:-${XDG_DATA_HOME:-$INVOKING_HOME/.local/share}/logs}"
LOG_FILE="${UFW_LOG_FILE:-$LOG_DIR/ufw.log}"
SYSCTL_UFW_FILE="${UFW_SYSCTL_FILE:-/etc/sysctl.d/99-zz-ufw-hardening.conf}"
BACKUP_DIR="${UFW_BACKUP_DIR:-/etc/ufw/backups}"
UFW_DEFAULTS_FILE="${UFW_DEFAULTS_PATH:-/etc/default/ufw}"
SSH_PORT="${UFW_SSH_PORT:-22}"
SVP_CADDY_PORT="${UFW_SVP_PORT:-${SVP_CADDY_PORT:-3000}}"
RESOLV_FILE="${UFW_RESOLV_FILE:-/etc/resolv.conf}"
RESOLV_BACKUP="${UFW_RESOLV_BACKUP:-/etc/resolv.conf.ufw-orig}"
NM_CONN_DIR="${UFW_NM_CONN_DIR:-/etc/NetworkManager/system-connections}"
PROC_NET_DIR="${UFW_PROC_NET_DIR:-/proc/sys/net}"

declare -a VPN_DNS_SERVERS=()
declare -g PRIMARY_IF=""
declare -g VPN_IFACES="" # Space-separated string of active VPN interfaces
declare -g WG_PROFILE="" # NetworkManager WireGuard connection NAME (MegaVPN profile)
declare -g SYNC_PROFILES_DIR="" # Optional directory of .conf files to import/harden
declare -g SYSCTL_TMP_FILE="" # Tracked temp file for unconditional trap cleanup

# --- Core Functions ---

# Initialize log directory and file before any log() calls occur.
# Restores ownership to SUDO_UID:SUDO_GID when executed under sudo so the
# invoking user can inspect ~/.local/share/logs/ufw.log without root.
init_logging() {
	mkdir -p "$LOG_DIR" 2>/dev/null || true
	touch "$LOG_FILE" 2>/dev/null || true
	chmod 600 "$LOG_FILE" 2>/dev/null || true
	if [[ -n "${SUDO_UID:-}" && -n "${SUDO_GID:-}" ]]; then
		chown "$SUDO_UID:$SUDO_GID" "$LOG_DIR" "$LOG_FILE" 2>/dev/null || true
	fi
	LOG_INITIALIZED=1
}

# Comprehensive cleanup trap to remove temp files and safely handle DNS on abnormal exit.
# Reentrancy-guarded: a second signal arriving while cleanup is already
# running (e.g. a second Ctrl-C) must not re-enter this function.
# NOTE: On a normal (status 0) --vpn exit, /etc/resolv.conf.ufw-orig remains
# intact for a later --disconnect run. On abnormal exit during --vpn, only
# restore resolv.conf if no WireGuard tunnel is actively up (avoiding DNS leak).
cleanup() {
	local status=$?
	if [[ "$CLEANUP_RAN" -eq 1 ]]; then
		exit "$status"
	fi
	CLEANUP_RAN=1
	trap - EXIT ERR INT TERM HUP

	if [[ -n "${SYSCTL_TMP_FILE:-}" && -f "$SYSCTL_TMP_FILE" ]]; then
		rm -f "$SYSCTL_TMP_FILE" 2>/dev/null || true
		SYSCTL_TMP_FILE=""
	fi

	if [[ "$status" -ne 0 && "$RESOLV_BACKUP_CREATED" -eq 1 && "$DISCONNECT_FLAG" -eq 0 ]]; then
		local active_wg=""
		if command -v ip >/dev/null 2>&1; then
			active_wg=$(ip -o link show type wireguard up 2>/dev/null | awk -F': ' '{print $2}' | cut -d'@' -f1 || true)
		fi
		if [[ -z "$active_wg" ]]; then
			restore_resolv_conf || true
		else
			log WARN "Abnormal exit while WireGuard tunnel ($active_wg) is active; preserving VPN DNS lock to avoid DNS leak."
		fi
	fi

	if [[ "$LOG_INITIALIZED" -eq 1 ]]; then
		if [[ "$status" -ne 0 ]]; then
			log ERROR "Exited abnormally (status $status)"
		else
			log INFO "Exited normally"
		fi
	fi
	exit "$status"
}

# Centralized logging function.
log() {
	local lv="$1"
	local msg="$2"
	local ts
	ts=$(date '+%Y-%m-%d %H:%M:%S')
	if [[ "$LOG_INITIALIZED" -eq 1 && -w "$LOG_FILE" ]]; then
		printf '%s [%s] : %s\n' "$ts" "$lv" "$msg" >>"$LOG_FILE"
	fi
	if [[ "$SILENT" -eq 0 ]]; then
		case "$lv" in
		ERROR) printf '%b %s%b\n' "$ERROR" "$msg" "$RESET" >&2 ;;
		OK) printf '%b %s%b\n' "$OK" "$msg" "$RESET" ;;
		INFO) printf '%b %s%b\n' "$INFO" "$msg" "$RESET" ;;
		WARN) printf '%b %s%b\n' "$WARN" "$msg" "$RESET" >&2 ;;
		NOTE) printf '%b %s%b\n' "$NOTE" "$msg" "$RESET" ;;
		CAT) printf '%b %s%b\n' "$CAT" "$msg" "$RESET" ;;
		*) printf '%s [%s] : %s%b\n' "$ts" "$lv" "$msg" "$RESET" ;;
		esac
	fi
}

# Validate an IPv4 address (4 decimal octets, each 0-255).
is_valid_ipv4() {
	local ip="$1"
	if [[ ! "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
		return 1
	fi
	local -a octets
	IFS='.' read -r -a octets <<<"$ip"
	local o
	for o in "${octets[@]}"; do
		if ((10#$o < 0 || 10#$o > 255)); then
			return 1
		fi
	done
	return 0
}

# Validate an IPv6 address (syntactic check for hex groups and colons).
is_valid_ipv6() {
	local ip="$1"
	[[ "$ip" == *:* ]] || return 1
	[[ "$ip" =~ ^[0-9a-fA-F:]+$ ]] || return 1
	# Reject more than one '::' compression sequence
	local tmp="${ip#*::}"
	if [[ "$tmp" != "$ip" && "$tmp" == *::* ]]; then
		return 1
	fi
	return 0
}

# Wrapper to execute commands, respecting --dry-run and --silent flags.
run_cmd_dry() {
	local cmd_str
	cmd_str=$(printf ' %q' "$@")
	log INFO "Attempt: ${cmd_str# }"
	if [[ "$DRY_RUN" -eq 1 ]]; then
		log NOTE "Dry-run: Would execute: ${cmd_str# }"
		return 0
	fi
	local status=0
	if [[ "$SILENT" -eq 1 ]]; then
		"$@" >/dev/null 2>&1 || status=$?
	else
		"$@" || status=$?
	fi
	if [[ "$status" -ne 0 ]]; then
		log ERROR "Fail (status $status): ${cmd_str# }"
	else
		log OK "Success: ${cmd_str# }"
	fi
	return "$status"
}

# Wrapper for running status-related commands.
run_status_cmd() {
	local desc="$1"
	shift
	local cmd_str
	cmd_str=$(printf ' %q' "$@")
	log INFO "--- $desc (Command: ${cmd_str# }) ---"
	if [[ "$DRY_RUN" -eq 0 ]]; then
		local out
		out=$("$@" 2>&1 || true)
		if [[ "$LOG_INITIALIZED" -eq 1 && -w "$LOG_FILE" ]]; then
			printf '%s\n' "$out" >>"$LOG_FILE"
		fi
		if [[ "$SILENT" -eq 0 ]]; then
			printf '%s\n' "$out"
		fi
	else
		log NOTE "Dry-run: Would execute status command: ${cmd_str# }"
	fi
	log INFO "--- End $desc ---"
}

# Display help message and exit.
usage() {
	local exit_status="${1:-0}"
	echo "Usage: $SCRIPT_NAME [options]"
	echo ""
	echo "Options:"
	echo "  --vpn                 : Connect MegaVPN (WireGuard via NetworkManager) and apply VPN+DNS+UFW kill switch."
	echo "  --profile NAME        : NetworkManager WireGuard connection NAME to use with --vpn."
	echo "                          Optional if exactly one WireGuard profile is imported, or if fzf"
	echo "                          is available and stdin is a TTY for interactive selection."
	echo "  --disconnect          : Disconnect VPN, restore DNS, and reset UFW to defaults."
	echo "  --harden-profiles     : Idempotently harden all NetworkManager WireGuard profiles"
	echo "                          (autoconnect=no, dns-priority=-42, dns-search=~, keepalive=25, chmod 600)."
	echo "  --sync-profiles DIR   : Import missing *.conf WireGuard profiles from DIR into NetworkManager,"
	echo "                          then apply --harden-profiles to all WireGuard profiles."
	echo "  --jdownloader         : Configure JDownloader2-specific firewall rules."
	echo "  --backup              : Create backups before modifying config files."
	echo "  --silent              : Suppress console output (logs only)."
	echo "  --dry-run             : Simulate actions without making changes."
	echo "  --status              : Display current firewall/VPN/MPTCP status only."
	echo "  --swappiness N        : Explicitly set vm.swappiness to N (0-200). Opt-in only -- if"
	echo "                          omitted, ufw.sh does not touch vm.swappiness at all, leaving"
	echo "                          it to whichever other sysctl.d file owns it (e.g. a zram config)."
	echo "  --help, -h            : Show this help message."
	echo ""
	echo "Examples:"
	echo "  sudo $SCRIPT_NAME --harden-profiles"
	echo "  sudo $SCRIPT_NAME --vpn --profile denver2 --backup"
	echo "  sudo $SCRIPT_NAME --vpn --backup    # auto-select or fzf if multiple WireGuard profiles exist"
	echo "  sudo $SCRIPT_NAME --disconnect"
	echo "  sudo $SCRIPT_NAME --status"
	exit "$exit_status"
}

# Parse command-line arguments and validate mutually exclusive options.
parse_args() {
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--vpn)
			VPN_FLAG=1
			;;
		--profile)
			if [[ -n "${2:-}" && "${2:0:1}" != "-" ]]; then
				WG_PROFILE="${2}"
				shift
			else
				log ERROR "Missing value for --profile"
				usage 1
			fi
			;;
		--profile=*)
			WG_PROFILE="${1#*=}"
			if [[ -z "$WG_PROFILE" ]]; then
				log ERROR "Missing value for --profile"
				usage 1
			fi
			;;
		--disconnect)
			DISCONNECT_FLAG=1
			;;
		--harden-profiles)
			HARDEN_PROFILES_FLAG=1
			;;
		--sync-profiles)
			if [[ -n "${2:-}" && "${2:0:1}" != "-" ]]; then
				HARDEN_PROFILES_FLAG=1
				SYNC_PROFILES_DIR="${2}"
				shift
			else
				log ERROR "Missing directory value for --sync-profiles"
				usage 1
			fi
			;;
		--sync-profiles=*)
			HARDEN_PROFILES_FLAG=1
			SYNC_PROFILES_DIR="${1#*=}"
			if [[ -z "$SYNC_PROFILES_DIR" ]]; then
				log ERROR "Missing directory value for --sync-profiles"
				usage 1
			fi
			;;
		--jdownloader)
			JD_FLAG=1
			;;
		--backup)
			BACKUP_FLAG=1
			;;
		--silent)
			SILENT=1
			;;
		--dry-run)
			DRY_RUN=1
			;;
		--status)
			STATUS_FLAG=1
			;;
		--swappiness)
			if [[ -n "${2:-}" && "${2}" =~ ^[0-9]+$ ]] && ((10#${2} >= 0 && 10#${2} <= 200)); then
				SWAPPINESS_VAL="$((10#${2}))"
				SWAPPINESS_EXPLICIT=1
				shift
			else
				log ERROR "Invalid or missing value for --swappiness (expected integer 0-200): ${2:-}"
				usage 1
			fi
			;;
		--swappiness=*)
			local val="${1#*=}"
			if [[ -n "$val" && "$val" =~ ^[0-9]+$ ]] && ((10#$val >= 0 && 10#$val <= 200)); then
				SWAPPINESS_VAL="$((10#$val))"
				SWAPPINESS_EXPLICIT=1
			else
				log ERROR "Invalid or missing value for --swappiness (expected integer 0-200): $val"
				usage 1
			fi
			;;
		-h | --help) usage 0 ;;
		*)
			log ERROR "Unknown argument: $1"
			usage 1
			;;
		esac
		shift
	done

	# Validate mutually exclusive primary action modes.
	local mode_count=$((VPN_FLAG + DISCONNECT_FLAG + STATUS_FLAG + HARDEN_PROFILES_FLAG))
	if ((mode_count > 1)); then
		log ERROR "Conflicting modes specified: --vpn, --disconnect, --status, and --harden-profiles/--sync-profiles are mutually exclusive."
		usage 1
	fi
	if [[ -n "$WG_PROFILE" && "$VPN_FLAG" -eq 0 ]]; then
		log ERROR "--profile requires --vpn."
		usage 1
	fi
}

# --- System & Dependency Checks ---

# Verify root privileges before attempting privileged firewall/sysctl operations.
check_root() {
	if ((EUID != 0)); then
		if ((DRY_RUN)); then
			log WARN "Running as non-root user (EUID=$EUID) in --dry-run mode."
			return 0
		fi
		log ERROR "This script must be run as root (use: sudo $SCRIPT_NAME ...)."
		return 1
	fi
	return 0
}

# Check for required and optional command-line tools.
check_dependencies() {
	log INFO "Checking dependencies"
	local -a req=('ufw' 'ss' 'awk' 'grep' 'sed' 'ip' 'sysctl' 'timeout' 'date' 'printf' 'basename' 'dirname' 'mkdir' 'touch' 'chmod' 'cat' 'mv' 'cp' 'rm' 'ln' 'head' 'tail' 'wc' 'tr' 'sort' 'cut' 'xargs' 'mktemp' 'readlink' 'uname')
	local -a opt=('lsattr' 'chattr' 'nmcli' 'wg' 'resolvconf' 'resolvectl' 'fzf' 'systemctl' 'journalctl')
	local -a miss=()

	if ((VPN_FLAG || DISCONNECT_FLAG || HARDEN_PROFILES_FLAG)); then
		req+=('nmcli')
	fi

	local c o
	for c in "${req[@]}"; do
		command -v "$c" >/dev/null 2>&1 || miss+=("$c")
	done
	for o in "${opt[@]}"; do
		command -v "$o" >/dev/null 2>&1 || log WARN "Optional dependency missing: $o"
	done
	if [[ "${#miss[@]}" -eq 0 ]]; then
		log OK "Required dependencies satisfied"
		return 0
	else
		log ERROR "Missing required dependencies: ${miss[*]}"
		return 1
	fi
}

# Check if a file has the immutable attribute set.
is_immutable() {
	local file="$1"
	if [[ ! -f "$file" ]]; then return 1; fi
	if ! command -v lsattr >/dev/null 2>&1; then
		log WARN "'lsattr' not found. Cannot check immutable flag for $file."
		return 2
	fi
	if grep -q '^....i' < <(lsattr "$file" 2>/dev/null); then
		return 0
	else
		return 1
	fi
}

# Remove the immutable attribute from a file.
remove_immutable() {
	local file="$1"
	if command -v chattr >/dev/null 2>&1 && [[ -f "$file" ]]; then
		if is_immutable "$file"; then
			log INFO "Removing immutable flag from $file"
			run_cmd_dry chattr -i "$file" || log WARN "Failed to remove immutable flag from $file"
		fi
	elif ! command -v chattr >/dev/null 2>&1; then
		log WARN "'chattr' not found. Cannot remove immutable flag from $file."
	fi
}

# Set the immutable attribute on a file.
set_immutable() {
	local file="$1"
	if command -v chattr >/dev/null 2>&1 && [[ -f "$file" ]]; then
		if ! is_immutable "$file"; then
			log INFO "Setting immutable flag on $file"
			run_cmd_dry chattr +i "$file" || log WARN "Failed to set immutable flag on $file"
		fi
	elif ! command -v chattr >/dev/null 2>&1; then
		log WARN "'chattr' not found. Cannot set immutable flag on $file."
	fi
}

# --- Network Interface & DNS ---

# Detect the primary (physical default route) network interface.
# Excludes WireGuard, loopback, and virtual tunnel interfaces so re-running
# `ufw.sh --vpn` while a VPN tunnel is already active never mistakes the
# tunnel interface for the physical LAN interface.
detect_primary_interface() {
	log INFO "Detecting primary physical network interface"
	local wg_ifaces
	wg_ifaces=$(ip -o link show type wireguard 2>/dev/null | awk -F': ' '{print $2}' | cut -d'@' -f1 || true)

	local detected_if="" candidate
	while IFS= read -r candidate; do
		[[ -z "$candidate" ]] && continue
		[[ "$candidate" == "lo" || "$candidate" =~ ^(tun|tap|wg|ppp)[0-9]* ]] && continue
		if [[ -n "$wg_ifaces" ]] && grep -qxF "$candidate" <<<"$wg_ifaces"; then
			continue
		fi
		detected_if="$candidate"
		break
	done < <(ip -4 route show default 2>/dev/null | awk '{for(i=1;i<=NF;++i) if ($i=="dev") print $(i+1)}' || true)

	if [[ -z "$detected_if" ]]; then
		candidate=$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;++i) if ($i=="dev") {print $(i+1); exit}}' || true)
		if [[ -n "$candidate" && "$candidate" != "lo" && ! "$candidate" =~ ^(tun|tap|wg|ppp)[0-9]* ]]; then
			if [[ -z "$wg_ifaces" ]] || ! grep -qxF "$candidate" <<<"$wg_ifaces"; then
				detected_if="$candidate"
			fi
		fi
	fi

	# Final fallback: pick the first UP non-loopback, non-WireGuard interface with an IPv4 address.
	if [[ -z "$detected_if" ]]; then
		while IFS= read -r candidate; do
			[[ -z "$candidate" || "$candidate" == "lo" || "$candidate" =~ ^(tun|tap|wg|ppp|docker|br-|veth)[0-9]* ]] && continue
			if [[ -n "$wg_ifaces" ]] && grep -qxF "$candidate" <<<"$wg_ifaces"; then
				continue
			fi
			detected_if="$candidate"
			break
		done < <(ip -o -4 addr show up scope global 2>/dev/null | awk '{print $2}' || true)
	fi

	if [[ -z "$detected_if" ]]; then
		log ERROR "Unable to detect primary physical network interface."
		return 1
	fi
	PRIMARY_IF="$detected_if"
	log OK "Primary interface detected: $PRIMARY_IF"
	return 0
}

# Detect active (UP) MegaVPN (WireGuard) interfaces.
# Primary path: `ip -o link show type wireguard up` ignores down/stale links.
# Fallback path: query active WireGuard device from NetworkManager via nmcli.
detect_vpn_interfaces() {
	log INFO "Detecting VPN interfaces (WireGuard)"
	local detected_ifaces_str
	detected_ifaces_str=$(ip -o link show type wireguard up 2>/dev/null | awk -F': ' '{print $2}' | cut -d'@' -f1 | xargs || true)
	if [[ -z "$detected_ifaces_str" ]]; then
		# Older iproute2 fallback without `up` combined with `type wireguard`
		detected_ifaces_str=$(ip -o link show type wireguard 2>/dev/null | awk -F': ' '/UP/ {print $2}' | cut -d'@' -f1 | xargs || true)
	fi
	if [[ -z "$detected_ifaces_str" && -n "$WG_PROFILE" ]] && command -v nmcli >/dev/null 2>&1; then
		log INFO "No UP devices matched 'ip link show type wireguard'; falling back to nmcli device lookup for profile $WG_PROFILE."
		detected_ifaces_str=$(nmcli -t -f GENERAL.DEVICES connection show "$WG_PROFILE" 2>/dev/null | awk -F: 'NF>1 && $2!="" {print $2}' | xargs || true)
	fi
	if [[ -z "$detected_ifaces_str" ]]; then
		VPN_IFACES=""
		log INFO "No active VPN interfaces detected."
		return 1
	fi
	VPN_IFACES="$detected_ifaces_str"
	log OK "VPN interfaces detected: $VPN_IFACES"
	return 0
}

# Compute the network address for a given IPv4 CIDR string, e.g. "192.168.1.42/24" -> "192.168.1.0/24".
# Pure-bash implementation: avoids a hard dependency on external `ipcalc`.
cidr_to_network() {
	local cidr="$1"
	local ip="${cidr%/*}"
	local prefix="${cidr#*/}"
	if [[ "$cidr" != */* ]] || ! is_valid_ipv4 "$ip" || [[ ! "$prefix" =~ ^[0-9]+$ ]] || ((10#$prefix < 0 || 10#$prefix > 32)); then
		log WARN "cidr_to_network: invalid CIDR input '$cidr'"
		return 1
	fi
	prefix=$((10#$prefix))
	local -a octets
	IFS='.' read -r -a octets <<<"$ip"
	local ip_int=$(((10#${octets[0]} << 24) | (10#${octets[1]} << 16) | (10#${octets[2]} << 8) | 10#${octets[3]}))
	local mask_int=0
	if ((prefix > 0)); then
		mask_int=$(((0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF))
	fi
	local net_int=$((ip_int & mask_int))
	printf '%d.%d.%d.%d/%d\n' \
		$(((net_int >> 24) & 0xFF)) $(((net_int >> 16) & 0xFF)) \
		$(((net_int >> 8) & 0xFF)) $((net_int & 0xFF)) "$prefix"
	return 0
}

# Parse nameservers (both IPv4 and IPv6) that traffic should be allowed to reach.
#
# 1. Primary authoritative source: NetworkManager active WireGuard connection
#    (`IP4.DNS`, `ipv4.dns`, `IP6.DNS`, `ipv6.dns`), e.g. 10.0.0.1 and fc00::1.
# 2. Fallback: `resolvconf -l <iface>*` when resolvconf manages /etc/resolv.conf.
# 3. Fallback: `resolvectl dns <iface>` when systemd-resolved manages it.
# 4. Final fallback: literal parse of /etc/resolv.conf.
parse_dns_servers() {
	log INFO "Parsing DNS servers for VPN allowlist"
	VPN_DNS_SERVERS=()

	if command -v nmcli >/dev/null 2>&1; then
		local nm_target="$WG_PROFILE"
		if [[ -z "$nm_target" ]]; then
			nm_target=$(nmcli -t -f NAME,TYPE connection show --active 2>/dev/null | awk -F: '$2=="wireguard" {print $1; exit}' || true)
		fi
		if [[ -z "$nm_target" && -n "$VPN_IFACES" ]]; then
			nm_target="${VPN_IFACES%% *}"
		fi
		if [[ -n "$nm_target" ]]; then
			local ip
			while IFS= read -r ip; do
				[[ -z "$ip" ]] && continue
				if is_valid_ipv4 "$ip" || is_valid_ipv6 "$ip"; then
					VPN_DNS_SERVERS+=("$ip")
				fi
			done < <(nmcli -g IP4.DNS,ipv4.dns,IP6.DNS,ipv6.dns connection show "$nm_target" 2>/dev/null | sed 's/\\:/:/g' | tr ' |,' '\n' | awk 'NF' | sort -u || true)
		fi
		if [[ ${#VPN_DNS_SERVERS[@]} -gt 0 ]]; then
			log OK "Parsed VPN DNS server(s) from NetworkManager profile '$nm_target': ${VPN_DNS_SERVERS[*]}"
			# Ensure static /etc/resolv.conf points strictly to VPN DNS while kill switch is active.
			if [[ "$DRY_RUN" -eq 0 && ! -L "$RESOLV_FILE" ]]; then
				remove_immutable "$RESOLV_FILE"
				{
					printf '# Generated by %s (VPN DNS lock for %s)\n' "$SCRIPT_NAME" "$nm_target"
					local d_ip
					for d_ip in "${VPN_DNS_SERVERS[@]}"; do
						printf 'nameserver %s\n' "$d_ip"
					done
				} >"$RESOLV_FILE" 2>/dev/null || log WARN "Could not write VPN DNS to $RESOLV_FILE"
				chmod 644 "$RESOLV_FILE" 2>/dev/null || true
			fi
			return 0
		fi
	fi

	local managed_by=""
	if [[ -L "$RESOLV_FILE" ]]; then
		local link_target
		link_target=$(readlink -f "$RESOLV_FILE" 2>/dev/null || true)
		if [[ "$link_target" == *"resolvconf"* ]]; then
			managed_by="resolvconf"
		elif [[ "$link_target" == *"systemd/resolve"* ]]; then
			managed_by="systemd-resolved"
		fi
	elif [[ -f "$RESOLV_FILE" ]] && grep -q '^# Generated by resolvconf' "$RESOLV_FILE" 2>/dev/null; then
		managed_by="resolvconf"
	elif [[ -f "$RESOLV_FILE" ]] && grep -qE '^nameserver[[:space:]]+127\.0\.0\.5[34]$' "$RESOLV_FILE" 2>/dev/null; then
		managed_by="systemd-resolved"
	fi

	if [[ "$managed_by" == "resolvconf" ]] && command -v resolvconf >/dev/null 2>&1; then
		log INFO "$RESOLV_FILE is resolvconf-managed; querying per-interface records for the VPN interface(s)."
		local iface_list="$VPN_IFACES"
		if [[ -n "$iface_list" ]]; then
			local iface ip
			for iface in $iface_list; do
				while IFS= read -r ip; do
					if is_valid_ipv4 "$ip" || is_valid_ipv6 "$ip"; then
						VPN_DNS_SERVERS+=("$ip")
					fi
				done < <(resolvconf -l "${iface}*" 2>/dev/null | awk '/^nameserver/ {print $2}' | sort -u || true)
			done
		fi
		if [[ ${#VPN_DNS_SERVERS[@]} -eq 0 ]]; then
			log INFO "No interface-scoped resolvconf record matched '$iface_list'; querying all resolvconf records as a broader fallback."
			mapfile -t VPN_DNS_SERVERS < <(resolvconf -l 2>/dev/null | awk '/^nameserver/ {print $2}' | sort -u || true)
		fi
		if [[ ${#VPN_DNS_SERVERS[@]} -eq 0 ]]; then
			log WARN "resolvconf returned no nameservers; falling back to $RESOLV_FILE."
		else
			log OK "Parsed DNS servers via resolvconf: ${VPN_DNS_SERVERS[*]}"
			return 0
		fi
	elif [[ "$managed_by" == "resolvconf" ]]; then
		log WARN "$RESOLV_FILE appears resolvconf-managed but the 'resolvconf' binary is unavailable; falling back to a literal parse of $RESOLV_FILE."
	elif [[ "$managed_by" == "systemd-resolved" ]] && command -v resolvectl >/dev/null 2>&1; then
		log INFO "$RESOLV_FILE points at the systemd-resolved stub; querying resolvectl for real upstream DNS."
		local iface_list="$VPN_IFACES"
		local ip
		if [[ -z "$iface_list" ]]; then
			while IFS= read -r ip; do
				if is_valid_ipv4 "$ip" || is_valid_ipv6 "$ip"; then
					VPN_DNS_SERVERS+=("$ip")
				fi
			done < <(resolvectl dns 2>/dev/null | awk -F': ' 'NF>1 {print $2}' | tr ' ' '\n' | sort -u || true)
		else
			local iface
			for iface in $iface_list; do
				while IFS= read -r ip; do
					if is_valid_ipv4 "$ip" || is_valid_ipv6 "$ip"; then
						VPN_DNS_SERVERS+=("$ip")
					fi
				done < <(resolvectl dns "$iface" 2>/dev/null | awk -F': ' 'NF>1 {print $2}' | tr ' ' '\n' | sort -u || true)
			done
		fi
		if [[ ${#VPN_DNS_SERVERS[@]} -eq 0 ]]; then
			log WARN "resolvectl returned no upstream DNS servers for VPN interface(s); falling back to $RESOLV_FILE."
		else
			log OK "Parsed real upstream DNS servers via resolvectl: ${VPN_DNS_SERVERS[*]}"
			return 0
		fi
	fi

	if [[ -f "$RESOLV_FILE" ]]; then
		mapfile -t VPN_DNS_SERVERS < <(grep -E "^nameserver[[:space:]]" "$RESOLV_FILE" | awk '{print $2}' | sort -u || true)
		if [[ ${#VPN_DNS_SERVERS[@]} -eq 0 ]]; then
			log WARN "No nameservers found in $RESOLV_FILE"
			return 1
		else
			if [[ "$managed_by" == "systemd-resolved" ]]; then
				log WARN "Using stub-resolver address(es) from $RESOLV_FILE (${VPN_DNS_SERVERS[*]}); DNS allowlist may not reflect real VPN DNS servers."
			else
				log OK "Parsed DNS servers directly from $RESOLV_FILE: ${VPN_DNS_SERVERS[*]}"
			fi
			return 0
		fi
	else
		log WARN "$RESOLV_FILE not found, cannot parse DNS servers."
		return 1
	fi
}

# --- File Backup & Restore ---

# Generic file backup function.
backup_file() {
	local src="$1"
	local dst
	dst="$BACKUP_DIR/$(basename "$src").bak_$(date '+%Y%m%d_%H%M%S')"
	run_cmd_dry mkdir -p "$BACKUP_DIR" || {
		log ERROR "Failed to create backup directory $BACKUP_DIR"
		return 1
	}
	if [[ -f "$src" ]]; then
		if [[ "$DRY_RUN" -eq 0 ]]; then
			cp "$src" "$dst" || {
				log ERROR "Failed to backup $src to $dst"
				return 1
			}
			chmod --reference="$src" "$dst" 2>/dev/null || log WARN "Failed to copy permissions from $src to $dst"
			chown --reference="$src" "$dst" 2>/dev/null || log WARN "Failed to copy ownership from $src to $dst"
		else
			log NOTE "Dry-run: Would copy $src to $dst"
		fi
		log OK "Backup created: $dst"
		return 0
	else
		log WARN "File not found to backup: $src"
		return 1
	fi
}

# Backup resolv.conf before modification.
# Symlink-aware: under either systemd-resolved or resolvconf, /etc/resolv.conf
# is normally a symlink to a daemon-managed runtime path.
backup_resolv_conf() {
	if [[ -f "$RESOLV_BACKUP" || -L "$RESOLV_BACKUP" ]]; then
		log INFO "VPN DNS backup already exists at $RESOLV_BACKUP"
		return 0
	fi
	if [[ -L "$RESOLV_FILE" ]]; then
		local link_target
		link_target=$(readlink "$RESOLV_FILE")
		log INFO "$RESOLV_FILE is a symlink to $link_target; recording link instead of copying stub contents."
		if [[ "$DRY_RUN" -eq 0 ]]; then
			printf 'SYMLINK:%s\n' "$link_target" >"$RESOLV_BACKUP" || {
				log ERROR "Failed to record symlink target for $RESOLV_FILE"
				return 1
			}
		else
			log NOTE "Dry-run: Would record symlink target $link_target for $RESOLV_FILE"
		fi
		log OK "Recorded symlink target for $RESOLV_FILE"
		RESOLV_BACKUP_CREATED=1
		return 0
	elif [[ -f "$RESOLV_FILE" ]]; then
		log INFO "Attempting to backup $RESOLV_FILE to $RESOLV_BACKUP"
		if run_cmd_dry cp "$RESOLV_FILE" "$RESOLV_BACKUP"; then
			log OK "Backed up $RESOLV_FILE to $RESOLV_BACKUP"
			RESOLV_BACKUP_CREATED=1
			return 0
		else
			log ERROR "Failed to backup $RESOLV_FILE"
			return 1
		fi
	else
		log WARN "$RESOLV_FILE not found, cannot backup."
		return 1
	fi
}

# Restore resolv.conf from backup.
# Symlink-aware counterpart to backup_resolv_conf.
restore_resolv_conf() {
	if [[ ! -f "$RESOLV_BACKUP" && ! -L "$RESOLV_BACKUP" ]]; then
		log INFO "No VPN DNS backup found at $RESOLV_BACKUP to restore."
		return 1
	fi

	log INFO "Attempting to restore $RESOLV_FILE from $RESOLV_BACKUP"
	remove_immutable "$RESOLV_FILE"

	local first_line=""
	if [[ "$DRY_RUN" -eq 0 ]]; then
		first_line=$(head -n 1 "$RESOLV_BACKUP" 2>/dev/null || true)
	fi

	if [[ "$first_line" == SYMLINK:* ]]; then
		local link_target="${first_line#SYMLINK:}"
		if run_cmd_dry ln -sf "$link_target" "$RESOLV_FILE"; then
			log OK "Restored $RESOLV_FILE as symlink to $link_target"
			run_cmd_dry rm -f "$RESOLV_BACKUP" || log WARN "Failed to remove old backup $RESOLV_BACKUP"
			RESOLV_BACKUP_CREATED=0
			return 0
		else
			log ERROR "Failed to restore $RESOLV_FILE symlink from backup"
			return 1
		fi
	elif [[ "$DRY_RUN" -eq 1 ]]; then
		log NOTE "Dry-run: Would restore $RESOLV_FILE from $RESOLV_BACKUP"
		return 0
	else
		if run_cmd_dry cp "$RESOLV_BACKUP" "$RESOLV_FILE"; then
			log OK "Restored $RESOLV_FILE from backup"
			run_cmd_dry rm -f "$RESOLV_BACKUP" || log WARN "Failed to remove old backup $RESOLV_BACKUP"
			RESOLV_BACKUP_CREATED=0
			return 0
		else
			log ERROR "Failed to restore $RESOLV_FILE from backup"
			return 1
		fi
	fi
}

# Temporarily restore resolv.conf from backup WITHOUT deleting RESOLV_BACKUP.
# Used when switching or reconnecting WireGuard profiles while a previous VPN
# DNS lock (e.g. 10.0.0.1) is in /etc/resolv.conf, so NetworkManager can resolve
# the new peer hostname (e.g. vpnuk25029.vpn.mega.nz) after tearing down the old tunnel.
restore_resolv_conf_temp() {
	if [[ ! -f "$RESOLV_BACKUP" && ! -L "$RESOLV_BACKUP" ]]; then
		return 0
	fi
	if [[ "$DRY_RUN" -eq 1 ]]; then
		log NOTE "Dry-run: Would temporarily restore $RESOLV_FILE from $RESOLV_BACKUP for endpoint DNS resolution"
		return 0
	fi
	log INFO "Temporarily restoring $RESOLV_FILE from $RESOLV_BACKUP for WireGuard endpoint DNS resolution"
	remove_immutable "$RESOLV_FILE"
	local first_line=""
	first_line=$(head -n 1 "$RESOLV_BACKUP" 2>/dev/null || true)
	if [[ "$first_line" == SYMLINK:* ]]; then
		local link_target="${first_line#SYMLINK:}"
		ln -sf "$link_target" "$RESOLV_FILE" 2>/dev/null || log WARN "Failed to temporarily restore $RESOLV_FILE symlink"
	else
		cp "$RESOLV_BACKUP" "$RESOLV_FILE" 2>/dev/null || log WARN "Failed to temporarily restore $RESOLV_FILE"
	fi
	return 0
}

# --- VPN Profile Management & Hardening ---

# Extract peer endpoint(s) (host:port or ip:port) from a NetworkManager WireGuard
# profile file when `wg show` is unavailable or before the tunnel is up.
resolve_profile_endpoint() {
	local profile="$1"
	local conn_file="$NM_CONN_DIR/${profile}.nmconnection"
	if [[ -r "$conn_file" ]]; then
		awk -F= '/^endpoint=/ {print $2}' "$conn_file" 2>/dev/null || true
		return 0
	fi
	if command -v nmcli >/dev/null 2>&1; then
		nmcli connection show "$profile" 2>/dev/null | awk '/endpoint/ {print $NF}' || true
	fi
}

# Idempotently harden all NetworkManager WireGuard profiles (and optionally
# import any missing *.conf files from SYNC_PROFILES_DIR first).
# Enforces:
#   - connection.autoconnect no  (prevents multi-tunnel boot collisions)
#   - ipv4.dns-priority -42      (VPN DNS strictly overrides LAN DHCP DNS)
#   - ipv6.dns-priority -42      (VPN IPv6 DNS strictly overrides LAN DNS)
#   - ipv4.dns-search "~"        (routing-only default domain)
#   - ipv6.dns-search "~"        (routing-only default domain)
#   - persistent-keepalive=25    (keeps NAT & UFW conntrack state alive)
#   - chmod 600 on *.nmconnection
harden_wg_profiles() {
	log CAT "Hardening NetworkManager WireGuard profiles"
	if ! command -v nmcli >/dev/null 2>&1; then
		log ERROR "nmcli not found; cannot harden WireGuard profiles."
		return 1
	fi

	# Optional import of *.conf WireGuard files from SYNC_PROFILES_DIR
	if [[ -n "$SYNC_PROFILES_DIR" ]]; then
		if [[ ! -d "$SYNC_PROFILES_DIR" ]]; then
			log ERROR "Profile directory not found: $SYNC_PROFILES_DIR"
			return 1
		fi
		local conf_file prof_name
		shopt -s nullglob
		local -a conf_files=("$SYNC_PROFILES_DIR"/*.conf)
		shopt -u nullglob
		if [[ ${#conf_files[@]} -eq 0 ]]; then
			log WARN "No *.conf files found in $SYNC_PROFILES_DIR"
		fi
		for conf_file in "${conf_files[@]}"; do
			prof_name="$(basename "$conf_file" .conf)"
			if grep -qxF "$prof_name" < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null | awk -F: '$2=="wireguard" {print $1}'); then
				log INFO "WireGuard profile '$prof_name' already imported in NetworkManager."
			else
				log INFO "Importing WireGuard profile '$prof_name' from $conf_file"
				run_cmd_dry nmcli connection import type wireguard file "$conf_file" || {
					log ERROR "Failed to import $conf_file"
					return 1
				}
			fi
		done
	fi

	local wg_conns
	wg_conns=$(nmcli -t -f NAME,TYPE connection show 2>/dev/null | awk -F: '$2=="wireguard" {print $1}' || true)
	if [[ -z "$wg_conns" ]]; then
		log WARN "No WireGuard connections found in NetworkManager to harden."
		return 0
	fi

	local prof conn_file modified_files=0
	while IFS= read -r prof; do
		[[ -z "$prof" ]] && continue
		log INFO "Hardening WireGuard profile: $prof"
		run_cmd_dry nmcli connection modify "$prof" \
			connection.autoconnect no \
			ipv4.dns-priority -42 \
			ipv6.dns-priority -42 \
			ipv4.dns-search "~" \
			ipv6.dns-search "~" || {
			log ERROR "Failed to modify NetworkManager settings for profile '$prof'"
			return 1
		}

		conn_file="$NM_CONN_DIR/${prof}.nmconnection"
		if [[ -f "$conn_file" ]]; then
			if ! grep -q '^persistent-keepalive=' "$conn_file" 2>/dev/null; then
				log INFO "Adding persistent-keepalive=25 to $conn_file"
				if [[ "$DRY_RUN" -eq 0 ]]; then
					if ((BACKUP_FLAG)); then
						backup_file "$conn_file" || true
					fi
					local tmp_conn
					tmp_conn=$(mktemp)
					awk '
						/^\[wireguard-peer\./ { in_peer=1; inserted=0; print; next }
						/^\[/ { if (in_peer && !inserted) { print "persistent-keepalive=25"; inserted=1 } in_peer=0; print; next }
						{ print }
						END { if (in_peer && !inserted) print "persistent-keepalive=25" }
					' "$conn_file" >"$tmp_conn"
					mv "$tmp_conn" "$conn_file"
					chmod 600 "$conn_file"
					modified_files=1
				else
					log NOTE "Dry-run: Would inject persistent-keepalive=25 into $conn_file"
				fi
			else
				log OK "Profile '$prof' already has persistent-keepalive configured."
			fi
			if [[ "$DRY_RUN" -eq 0 ]]; then
				chmod 600 "$conn_file" 2>/dev/null || true
			fi
		fi
	done <<<"$wg_conns"

	if ((modified_files)) && [[ "$DRY_RUN" -eq 0 ]]; then
		run_cmd_dry nmcli connection reload || log WARN "nmcli connection reload failed"
	fi
	log OK "WireGuard profile hardening complete."
	return 0
}

# Resolve which NetworkManager WireGuard connection (MegaVPN profile) to use.
select_wg_profile() {
	if [[ -n "$WG_PROFILE" ]]; then
		log INFO "Using explicitly specified WireGuard profile: $WG_PROFILE"
		return 0
	fi
	if ! command -v nmcli >/dev/null 2>&1; then
		log ERROR "nmcli not found; cannot enumerate WireGuard connections."
		return 1
	fi
	log INFO "No --profile given; attempting to auto-select a WireGuard NM connection"
	local wg_conns
	wg_conns=$(nmcli -t -f NAME,TYPE connection show 2>/dev/null | awk -F: '$2=="wireguard" {print $1}' || true)
	if [[ -z "$wg_conns" ]]; then
		log ERROR "No WireGuard connections found in NetworkManager. Import one or pass --profile NAME."
		return 1
	fi
	local count
	count=$(printf '%s\n' "$wg_conns" | wc -l)
	if [[ "$count" -eq 1 ]]; then
		WG_PROFILE="$wg_conns"
		log OK "Auto-selected sole WireGuard profile: $WG_PROFILE"
		return 0
	fi
	if command -v fzf >/dev/null 2>&1 && [[ "$SILENT" -eq 0 && "$DRY_RUN" -eq 0 && -t 0 ]]; then
		WG_PROFILE=$(printf '%s\n' "$wg_conns" | fzf --prompt="Select WireGuard profile: " --height=40% --layout=reverse --border)
		if [[ -z "$WG_PROFILE" ]]; then
			log ERROR "No profile selected via fzf."
			return 1
		fi
		log OK "Selected WireGuard profile via fzf: $WG_PROFILE"
		return 0
	fi
	log ERROR "Multiple WireGuard profiles found (${wg_conns//$'\n'/, }) and no --profile specified; cannot auto-select non-interactively."
	return 1
}

# Prevent kill-switch deadlock when switching profiles or re-connecting while
# UFW is already denying outbound traffic. Temporarily permits outbound DNS
# (port 53) and the WireGuard UDP port on PRIMARY_IF so NetworkManager can
# resolve the new endpoint hostname and initiate the handshake. These rules
# are immediately replaced when configure_ufw() resets and locks down UFW.
allow_bootstrap_handshake() {
	if [[ -z "$PRIMARY_IF" ]] || ! command -v ufw >/dev/null 2>&1; then
		return 0
	fi
	local ufw_status
	ufw_status=$(ufw status verbose 2>/dev/null || true)
	if ! grep -q 'Status: active' <<<"$ufw_status"; then
		return 0
	fi
	if ! grep -q 'deny (outgoing)' <<<"$ufw_status"; then
		return 0
	fi

	log INFO "Active UFW kill switch detected; inserting temporary bootstrap rules on $PRIMARY_IF for WireGuard handshake"
	local ep_port="51820"
	local ep
	ep=$(resolve_profile_endpoint "$WG_PROFILE" | head -n 1 || true)
	if [[ "$ep" =~ :([0-9]+)$ ]]; then
		ep_port="${BASH_REMATCH[1]}"
	fi
	# Insert at top (rule 1) so bootstrap rules precede any prior `deny out to any port 53`
	run_cmd_dry ufw insert 1 allow out on "$PRIMARY_IF" to any port 53 proto udp || true
	run_cmd_dry ufw insert 1 allow out on "$PRIMARY_IF" to any port 53 proto tcp || true
	run_cmd_dry ufw insert 1 allow out on "$PRIMARY_IF" to any port "$ep_port" proto udp || true
	return 0
}

# Connect to MegaVPN via NetworkManager WireGuard.
megavpn_connect() {
	log CAT "Connecting MegaVPN (WireGuard via NetworkManager)"
	if ! command -v nmcli >/dev/null 2>&1; then
		log ERROR "nmcli command not found. Cannot connect."
		return 1
	fi
	if ! select_wg_profile; then
		return 1
	fi

	# Prevent kill-switch deadlock if UFW is currently blocking outbound traffic
	allow_bootstrap_handshake

	# Restore host LAN/ISP DNS temporarily so NetworkManager can resolve the new
	# WireGuard peer hostname after any previous tunnel is torn down.
	restore_resolv_conf_temp

	# Bring down any other active WireGuard connections first, scoped strictly
	# to TYPE=wireguard, to avoid routing/DNS-plugin conflicts between two
	# simultaneously-active tunnels.
	local active_conns
	active_conns=$(nmcli -t -f NAME,TYPE connection show --active 2>/dev/null | awk -F: '$2=="wireguard" {print $1}' || true)
	if [[ -n "$active_conns" ]]; then
		local active
		while IFS= read -r active; do
			[[ -z "$active" || "$active" == "$WG_PROFILE" ]] && continue
			log INFO "Bringing down conflicting active WireGuard connection: $active"
			run_cmd_dry timeout 20 nmcli connection down "$active" || log WARN "Failed to bring down $active"
		done <<<"$active_conns"
	fi

	# MegaVPN WireGuard profiles configure ipv6.method=manual (fc00::/128).
	# If 99-4ndr0-stealth.conf has set net.ipv6.conf.all.disable_ipv6=1 or
	# net.ipv6.conf.default.disable_ipv6=1, the newly created WireGuard
	# interface inherits disable_ipv6=1 and NetworkManager's IPv6 address/route
	# setup on the tunnel fails! Temporarily enable IPv6 for tunnel creation
	# while keeping IPv6 disabled on PRIMARY_IF, then restore default.disable_ipv6.
	local prev_all_ipv6="0" prev_def_ipv6="0"
	[[ -f "$PROC_NET_DIR/ipv6/conf/all/disable_ipv6" ]] && prev_all_ipv6=$(cat "$PROC_NET_DIR/ipv6/conf/all/disable_ipv6" 2>/dev/null || echo "0")
	[[ -f "$PROC_NET_DIR/ipv6/conf/default/disable_ipv6" ]] && prev_def_ipv6=$(cat "$PROC_NET_DIR/ipv6/conf/default/disable_ipv6" 2>/dev/null || echo "0")

	if [[ "$DRY_RUN" -eq 0 && ("$prev_all_ipv6" == "1" || "$prev_def_ipv6" == "1") ]]; then
		sysctl -w net.ipv6.conf.all.disable_ipv6=0 net.ipv6.conf.default.disable_ipv6=0 >/dev/null 2>&1 || true
		if [[ -n "$PRIMARY_IF" && -e "$PROC_NET_DIR/ipv6/conf/${PRIMARY_IF}/disable_ipv6" ]]; then
			printf '1' >"$PROC_NET_DIR/ipv6/conf/${PRIMARY_IF}/disable_ipv6" 2>/dev/null || true
		fi
	fi

	local up_status=0
	if ! run_cmd_dry timeout 45 nmcli connection up "$WG_PROFILE"; then
		log ERROR "nmcli connection up failed or timed out after 45s for profile $WG_PROFILE."
		up_status=1
	fi

	# Restore default.disable_ipv6 so any future non-VPN interfaces stay IPv6-disabled
	if [[ "$DRY_RUN" -eq 0 && "$prev_def_ipv6" == "1" ]]; then
		sysctl -w net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1 || true
		if [[ "$up_status" -ne 0 && "$prev_all_ipv6" == "1" ]]; then
			sysctl -w net.ipv6.conf.all.disable_ipv6=1 >/dev/null 2>&1 || true
		fi
	fi

	if ((up_status != 0)); then
		return 1
	fi
	log OK "nmcli connection up executed for $WG_PROFILE."

	if [[ "$DRY_RUN" -eq 1 ]]; then
		return 0
	fi

	# Verify the connection actually reports active.
	local tries=0 max_tries=10
	while ((tries < max_tries)); do
		if grep -qxF "$WG_PROFILE" < <(nmcli -t -f NAME,TYPE connection show --active 2>/dev/null | awk -F: '$2=="wireguard" {print $1}'); then
			log OK "MegaVPN reports Connected ($WG_PROFILE active)."
			# Verify kernel WireGuard peer actually has a resolved endpoint (not "(none)")
			if command -v wg >/dev/null 2>&1; then
				local wg_ep wg_pub prof_ep ep_host ep_port resolved_ip
				wg_ep=$(wg show "$WG_PROFILE" endpoints 2>/dev/null | awk '$2 != "" && $2 != "(none)" {print $2; exit}' || true)
				if [[ -z "$wg_ep" ]]; then
					wg_pub=$(wg show "$WG_PROFILE" peers 2>/dev/null | head -n 1 || true)
					prof_ep=$(resolve_profile_endpoint "$WG_PROFILE" | head -n 1 || true)
					if [[ -n "$wg_pub" && "$prof_ep" =~ ^([^:]+):([0-9]+)$ ]]; then
						ep_host="${BASH_REMATCH[1]}"
						ep_port="${BASH_REMATCH[2]}"
						resolved_ip=""
						if is_valid_ipv4 "$ep_host"; then
							resolved_ip="$ep_host"
						elif command -v getent >/dev/null 2>&1; then
							resolved_ip=$(getent ahostsv4 "$ep_host" 2>/dev/null | awk '{print $1; exit}' || true)
						fi
						if [[ -n "$resolved_ip" ]] && is_valid_ipv4 "$resolved_ip"; then
							log WARN "WireGuard peer endpoint was (none); applying resolved endpoint ${resolved_ip}:${ep_port} ($ep_host)"
							run_cmd_dry wg set "$WG_PROFILE" peer "$wg_pub" endpoint "${resolved_ip}:${ep_port}" || true
						fi
					fi
				fi
			fi
			return 0
		fi
		tries=$((tries + 1))
		sleep 1
	done
	log ERROR "MegaVPN did not report Connected within ${max_tries}s of issuing connection up."
	return 1
}

# Disconnect from MegaVPN. Tears down every active WireGuard connection.
megavpn_disconnect() {
	log CAT "Disconnecting MegaVPN"
	if ! command -v nmcli >/dev/null 2>&1; then
		log ERROR "nmcli command not found. Cannot disconnect."
		return 1
	fi
	local active_conns
	active_conns=$(nmcli -t -f NAME,TYPE connection show --active 2>/dev/null | awk -F: '$2=="wireguard" {print $1}' || true)
	if [[ -z "$active_conns" ]]; then
		log INFO "No active WireGuard connections to disconnect."
		return 0
	fi
	local status=0 active
	while IFS= read -r active; do
		[[ -z "$active" ]] && continue
		if ! run_cmd_dry timeout 30 nmcli connection down "$active"; then
			log ERROR "Failed to bring down WireGuard connection $active."
			status=1
		fi
	done <<<"$active_conns"
	return "$status"
}

# --- Configuration & Application ---

# Apply UFW rules, handling comments gracefully.
apply_ufw_rule() {
	local rule_str="$*"
	local comment_str=""
	if [[ "$rule_str" == *" comment "* ]]; then
		comment_str="${rule_str##* comment }"
		rule_str="${rule_str%% comment *}"
	fi
	# Strip outer single quotes around comment text so UFW does not reject
	# the rule with "Invalid syntax".
	if [[ "$comment_str" == \'*\' ]]; then
		comment_str="${comment_str#\'}"
		comment_str="${comment_str%\'}"
	fi
	local -a ufw_args
	read -r -a ufw_args <<<"$rule_str"
	if [[ "$UFW_SUPPORTS_COMMENT" -eq 1 && -n "$comment_str" ]]; then
		ufw_args+=("comment" "$comment_str")
	fi
	run_cmd_dry ufw "${ufw_args[@]}"
}

# Detect if the installed UFW version supports comments.
detect_ufw_comment_support() {
	log INFO "Detecting UFW comment support"
	local ver_str major minor
	ver_str=$(ufw --version 2>&1 | head -n1 | grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)?' | head -n1 || true)
	if [[ -z "$ver_str" ]]; then
		log WARN "Could not parse 'ufw --version' output; assuming comment support is available (UFW >=0.35 has shipped it since 2015)."
		UFW_SUPPORTS_COMMENT=1
		return 0
	fi
	major="${ver_str%%.*}"
	minor="${ver_str#*.}"
	minor="${minor%%.*}"
	if ((10#$major > 0 || (10#$major == 0 && 10#$minor >= 35))); then
		UFW_SUPPORTS_COMMENT=1
		log OK "UFW $ver_str supports comments"
	else
		UFW_SUPPORTS_COMMENT=0
		log WARN "UFW $ver_str predates 0.35; comment support unavailable. Comments will be ignored."
	fi
}

# Apply specific firewall rules for VPN DNS servers (both IPv4 and IPv6).
# MUST be called BEFORE `allow out on $VPN_IF` in configure_ufw() so that
# `deny out to any port 53` is evaluated before the catch-all VPN allow rule!
apply_dns_rules() {
	log CAT "Applying DNS firewall rules"
	if [[ ${#VPN_DNS_SERVERS[@]} -eq 0 ]]; then
		log WARN "No DNS servers available to create rules."
		return 1
	fi
	local vpn_iface_array=()
	read -r -a vpn_iface_array <<<"$VPN_IFACES"
	if [[ ${#vpn_iface_array[@]} -eq 0 ]]; then
		log WARN "No VPN interfaces detected. Cannot apply DNS rules restricted to VPN interfaces."
		return 1
	fi
	local DNS_IP VPN_IF valid_count=0
	for DNS_IP in "${VPN_DNS_SERVERS[@]}"; do
		if is_valid_ipv4 "$DNS_IP" || is_valid_ipv6 "$DNS_IP"; then
			valid_count=$((valid_count + 1))
			for VPN_IF in "${vpn_iface_array[@]}"; do
				apply_ufw_rule "allow out on $VPN_IF to $DNS_IP port 53 proto udp comment 'VPN DNS Allow'"
				apply_ufw_rule "allow out on $VPN_IF to $DNS_IP port 53 proto tcp comment 'VPN DNS Allow'"
			done
		else
			log WARN "Skipping invalid DNS IP: $DNS_IP"
		fi
	done
	if ((valid_count == 0)); then
		log WARN "No valid IPv4/IPv6 DNS servers remained after validation."
		return 1
	fi
	apply_ufw_rule "deny out to any port 53 comment 'Block other DNS'"
	return 0
}

# Allow outbound WireGuard transport UDP packets on the physical interface to
# the active peer endpoint(s) so that key renegotiations and keepalives survive
# conntrack flushes or idle expiration under `ufw default deny outgoing`.
apply_wg_endpoint_rules() {
	if [[ -z "$PRIMARY_IF" || -z "$VPN_IFACES" ]]; then
		return 0
	fi
	local vpn_if endpoint ep_ip ep_port rules_added=0
	for vpn_if in $VPN_IFACES; do
		local endpoints_raw=""
		if command -v wg >/dev/null 2>&1; then
			endpoints_raw=$(wg show "$vpn_if" endpoints 2>/dev/null | awk '$2 != "" && $2 != "(none)" {print $2}' || true)
		fi
		# Fallback to NetworkManager profile endpoint if `wg` is absent or returned empty
		if [[ -z "$endpoints_raw" ]]; then
			local fallback_prof="${WG_PROFILE:-$vpn_if}"
			endpoints_raw=$(resolve_profile_endpoint "$fallback_prof" || true)
		fi
		while IFS= read -r endpoint; do
			[[ -z "$endpoint" || "$endpoint" == "(none)" ]] && continue
			# Handle IPv4 endpoint format a.b.c.d:port, IPv6 [a:b:...]:port, or hostname:port
			if [[ "$endpoint" =~ ^([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+):([0-9]+)$ ]]; then
				ep_ip="${BASH_REMATCH[1]}"
				ep_port="${BASH_REMATCH[2]}"
				log INFO "Allowing WireGuard transport on $PRIMARY_IF to endpoint ${ep_ip}:${ep_port}/udp"
				apply_ufw_rule "allow out on $PRIMARY_IF to $ep_ip port $ep_port proto udp comment 'WireGuard Endpoint'"
				rules_added=$((rules_added + 1))
			elif [[ "$endpoint" =~ ^\[([0-9a-fA-F:]+)\]:([0-9]+)$ ]]; then
				ep_ip="${BASH_REMATCH[1]}"
				ep_port="${BASH_REMATCH[2]}"
				log INFO "Allowing WireGuard IPv6 transport on $PRIMARY_IF to endpoint [${ep_ip}]:${ep_port}/udp"
				apply_ufw_rule "allow out on $PRIMARY_IF to $ep_ip port $ep_port proto udp comment 'WireGuard IPv6 Endpoint'"
				rules_added=$((rules_added + 1))
			elif [[ "$endpoint" =~ ^([^:]+):([0-9]+)$ ]]; then
				local ep_host="${BASH_REMATCH[1]}"
				ep_port="${BASH_REMATCH[2]}"
				# Resolve hostname to IP(s) if getent is available
				local resolved_ip=""
				if command -v getent >/dev/null 2>&1; then
					resolved_ip=$(getent ahostsv4 "$ep_host" 2>/dev/null | awk '{print $1; exit}' || true)
				fi
				if [[ -n "$resolved_ip" ]] && is_valid_ipv4 "$resolved_ip"; then
					log INFO "Allowing WireGuard transport on $PRIMARY_IF to resolved endpoint ${resolved_ip}:${ep_port}/udp ($ep_host)"
					apply_ufw_rule "allow out on $PRIMARY_IF to $resolved_ip port $ep_port proto udp comment 'WireGuard Endpoint'"
					rules_added=$((rules_added + 1))
				else
					log WARN "Could not resolve WireGuard hostname endpoint '$ep_host'; allowing UDP port $ep_port on $PRIMARY_IF."
					apply_ufw_rule "allow out on $PRIMARY_IF to any port $ep_port proto udp comment 'WireGuard Endpoint Port'"
					rules_added=$((rules_added + 1))
				fi
			fi
		done <<<"$endpoints_raw"
	done
	if ((rules_added == 0)); then
		log WARN "No WireGuard peer endpoint rules were added; tunnel keepalives may fail if conntrack expires."
	fi
}

# Audit runtime MPTCP state, active MPTCP sockets, and kernel logs for
# CVE-2026-98432 indicators (`ip_options_build` / `tcp_v4_syn_recv_sock`).
audit_mptcp_exposure() {
	log CAT "Auditing CVE-2026-98432 (MPTCP / IPv4 TCP RCU UAF) exposure"
	if [[ -f "$PROC_NET_DIR/mptcp/enabled" ]]; then
		local mptcp_val
		mptcp_val=$(cat "$PROC_NET_DIR/mptcp/enabled" 2>/dev/null || echo "unknown")
		if [[ "$mptcp_val" == "0" ]]; then
			log OK "Kernel MPTCP state: disabled (net.mptcp.enabled = 0)"
		else
			log WARN "Kernel MPTCP state: ENABLED (net.mptcp.enabled = $mptcp_val) -- vulnerable to CVE-2026-98432 MPTCP exploit chain!"
		fi
	else
		log OK "Kernel MPTCP sysctl not present (MPTCP compiled out or module unloaded)."
	fi

	# Audit registered in-kernel MPTCP endpoints.
	if command -v ip >/dev/null 2>&1; then
		local mptcp_eps
		mptcp_eps=$(ip mptcp endpoint show 2>/dev/null || true)
		if [[ -n "$mptcp_eps" ]]; then
			log WARN "Active in-kernel MPTCP endpoints still registered: $mptcp_eps (flush with: sudo ip mptcp endpoint flush)"
		else
			log OK "No in-kernel MPTCP endpoints registered (ip mptcp endpoint show clean)."
		fi
	fi

	local mptcp_sockets
	mptcp_sockets=$(ss -M -a 2>/dev/null | awk 'NR>1 && $1 == "mptcp"' || true)
	if [[ -n "$mptcp_sockets" ]]; then
		log WARN "Active MPTCP sockets detected! Restart owning services after disabling net.mptcp.enabled:"
		if [[ "$LOG_INITIALIZED" -eq 1 && -w "$LOG_FILE" ]]; then
			printf '%s\n' "$mptcp_sockets" >>"$LOG_FILE"
		fi
		if [[ "$SILENT" -eq 0 ]]; then
			printf '%s\n' "$mptcp_sockets" >&2
		fi
	else
		log OK "No active MPTCP sockets/listeners detected (ss -M -a clean)."
	fi

	# Inspect recent kernel ring buffer / journal for CVE-2026-98432 crash traces.
	if command -v journalctl >/dev/null 2>&1; then
		local klog_hits
		klog_hits=$(journalctl -k -b --no-pager 2>/dev/null | grep -E 'ip_options_build|tcp_v4_syn_recv_sock|tcp_v4_reqsk_destructor' || true)
		if [[ -n "$klog_hits" ]]; then
			log WARN "Kernel log contains stack/symbol hits related to CVE-2026-98432 (ip_options_build / tcp_v4_syn_recv_sock):"
			local tail_hits
			tail_hits=$(printf '%s\n' "$klog_hits" | tail -n 10)
			if [[ "$LOG_INITIALIZED" -eq 1 && -w "$LOG_FILE" ]]; then
				printf '%s\n' "$tail_hits" >>"$LOG_FILE"
			fi
			if [[ "$SILENT" -eq 0 ]]; then
				printf '%s\n' "$tail_hits" >&2
			fi
		else
			log OK "No ip_options_build / tcp_v4_syn_recv_sock crash traces in current boot journal."
		fi
	fi
}

# Configure and apply sysctl hardening settings.
configure_sysctl() {
	log CAT "Configuring sysctl settings"
	local kernel cake bbr
	local sysctl_out
	sysctl_out=$(mktemp)
	SYSCTL_TMP_FILE="$sysctl_out"

	kernel=$(uname -r)
	cake=$(ls "/lib/modules/$kernel/kernel/net/sched/sch_cake.ko"* 2>/dev/null || true)
	bbr=$(ls "/lib/modules/$kernel/kernel/net/ipv4/tcp_bbr.ko"* 2>/dev/null || true)

	# NOTE on scope: owns only kill-switch / DNS-leak-prevention / TCP-stack
	# hardening keys plus uncontested TCP buffer/congestion tuning.
	# Keys intentionally left to dedicated sysctl.d files:
	#   - kernel.dmesg_restrict          -> 99-4ndr0-hardening.conf
	#   - net.ipv4.conf.all.log_martians -> /usr/lib/sysctl.d/99-sysctl.conf
	#   - net.ipv4.icmp_echo_ignore_all  -> 99-4ndr0-stealth.conf
	#   - vm.swappiness                  -> 99-vm-zram-parameters.conf
	# Note: per-interface rp_filter is set dynamically below (1 on physical,
	# 2 loose on WireGuard) rather than via a wildcard glob so systemd-sysctl
	# never overwrites WireGuard rp_filter=2 on reload.
	cat >"$sysctl_out" <<EOF
# $SYSCTL_UFW_FILE - Managed by $SCRIPT_NAME.
net.ipv4.ip_forward=0
net.ipv4.conf.all.accept_redirects=0
net.ipv4.conf.default.accept_redirects=0
net.ipv4.conf.all.rp_filter=1
net.ipv4.conf.default.rp_filter=1
net.ipv4.conf.all.src_valid_mark=1
net.ipv4.conf.default.accept_source_route=0
net.ipv4.conf.all.accept_source_route=0
net.ipv4.icmp_ignore_bogus_error_responses=1
net.ipv4.icmp_echo_ignore_broadcasts=1
net.ipv4.tcp_sack=1
net.ipv4.tcp_syncookies=1
net.ipv4.tcp_max_syn_backlog=8192
net.ipv4.tcp_rfc1337=1
-net.mptcp.enabled=0
-net.mptcp.allow_join_initial_addr_port=0
fs.inotify.max_user_instances=1024
fs.inotify.max_user_watches=524288
vm.max_map_count=1048576
net.core.rmem_max=16777216
net.core.wmem_max=16777216
net.core.optmem_max=65536
net.ipv4.tcp_rmem=4096 87380 16777216
net.ipv4.tcp_wmem=4096 65536 16777216
net.core.somaxconn=32768
net.ipv4.tcp_window_scaling=1
net.core.netdev_max_backlog=16384
net.ipv4.udp_rmem_min=8192
net.ipv4.udp_wmem_min=8192
net.ipv4.tcp_fastopen=3
net.ipv4.tcp_tw_reuse=1
net.ipv4.tcp_fin_timeout=10
net.ipv4.tcp_slow_start_after_idle=0
net.ipv4.tcp_keepalive_time=60
net.ipv4.tcp_keepalive_intvl=10
net.ipv4.tcp_keepalive_probes=6
net.ipv4.tcp_mtu_probing=1
net.ipv4.tcp_timestamps=0
EOF

	if ((SWAPPINESS_EXPLICIT)); then
		echo "vm.swappiness=${SWAPPINESS_VAL}" >>"$sysctl_out"
		log INFO "Added vm.swappiness=${SWAPPINESS_VAL} (explicit --swappiness override)"
	fi
	if [[ -n "$cake" ]]; then
		echo "net.core.default_qdisc=cake" >>"$sysctl_out"
		log INFO "Added net.core.default_qdisc=cake"
	fi
	if [[ -n "$bbr" ]]; then
		echo "net.ipv4.tcp_congestion_control=bbr" >>"$sysctl_out"
		log INFO "Added net.ipv4.tcp_congestion_control=bbr"
	fi

	if [[ -f "$SYSCTL_UFW_FILE" ]]; then
		backup_file "$SYSCTL_UFW_FILE" || log WARN "Sysctl backup failed, proceeding..."
	fi

	run_cmd_dry mkdir -p "$(dirname "$SYSCTL_UFW_FILE")" || {
		log ERROR "Failed to create directory for sysctl file."
		rm -f "$sysctl_out"
		SYSCTL_TMP_FILE=""
		return 1
	}
	remove_immutable "$SYSCTL_UFW_FILE"
	if run_cmd_dry mv "$sysctl_out" "$SYSCTL_UFW_FILE"; then
		if [[ "$DRY_RUN" -eq 1 ]]; then
			rm -f "$sysctl_out" 2>/dev/null || true
		fi
		SYSCTL_TMP_FILE=""
		run_cmd_dry chmod 0644 "$SYSCTL_UFW_FILE" || true
		log OK "Sysctl configuration written to $SYSCTL_UFW_FILE"
		set_immutable "$SYSCTL_UFW_FILE"
		# Explicitly enforce runtime MPTCP disablement if the kernel exposes the sysctl tree.
		if [[ -e "$PROC_NET_DIR/mptcp/enabled" ]]; then
			run_cmd_dry sysctl -w net.mptcp.enabled=0 || log WARN "Failed to set net.mptcp.enabled=0 at runtime."
		fi
		if [[ -e "$PROC_NET_DIR/mptcp/allow_join_initial_addr_port" ]]; then
			run_cmd_dry sysctl -w net.mptcp.allow_join_initial_addr_port=0 || log WARN "Failed to set net.mptcp.allow_join_initial_addr_port=0 at runtime."
		fi
		if command -v ip >/dev/null 2>&1 && ip mptcp endpoint show >/dev/null 2>&1; then
			log INFO "Flushing any active in-kernel MPTCP path-manager endpoints..."
			run_cmd_dry ip mptcp endpoint flush || log WARN "Failed to flush ip mptcp endpoints."
		fi
		# Apply ONLY $SYSCTL_UFW_FILE (via sysctl -e -p) rather than `sysctl --system`
		# so other sysctl.d files do not flush active IPv6 addresses or disrupt WireGuard!
		run_cmd_dry sysctl -e -p "$SYSCTL_UFW_FILE" || {
			log ERROR "Failed to apply sysctl settings from $SYSCTL_UFW_FILE."
			return 1
		}
		# Apply per-interface rp_filter=1 on physical interfaces, while setting rp_filter=2 (loose)
		# on any active WireGuard interfaces so policy-routed tunnel replies are never dropped!
		if [[ "$DRY_RUN" -eq 0 ]]; then
			local rpf_knob rpf_if wg_if_list
			wg_if_list=$(ip -o link show type wireguard 2>/dev/null | awk -F': ' '{print $2}' | cut -d'@' -f1 || true)
			for rpf_knob in "$PROC_NET_DIR"/ipv4/conf/*/rp_filter; do
				[[ ! -e "$rpf_knob" ]] && continue
				rpf_if="${rpf_knob#"$PROC_NET_DIR"/ipv4/conf/}"
				rpf_if="${rpf_if%/rp_filter}"
				if [[ -n "$wg_if_list" ]] && grep -qxF "$rpf_if" <<<"$wg_if_list"; then
					printf '2' >"$rpf_knob" 2>/dev/null || true
				else
					printf '1' >"$rpf_knob" 2>/dev/null || true
				fi
			done
		fi
		log OK "Sysctl settings applied."
		return 0
	else
		log ERROR "Failed to move sysctl configuration file."
		rm -f "$sysctl_out" 2>/dev/null || true
		SYSCTL_TMP_FILE=""
		return 1
	fi
}

# Configure and apply all UFW firewall rules.
configure_ufw() {
	log CAT "Configuring UFW firewall"
	if [[ -f "$UFW_DEFAULTS_FILE" ]]; then
		backup_file "$UFW_DEFAULTS_FILE" || log WARN "UFW defaults backup failed, proceeding..."
	fi
	log INFO "Resetting UFW rules"
	run_cmd_dry ufw --force reset || {
		log ERROR "Failed to reset UFW."
		return 1
	}
	log OK "UFW reset complete."

	log INFO "Setting default UFW policies"
	run_cmd_dry ufw default deny incoming
	run_cmd_dry ufw default deny routed
	run_cmd_dry ufw logging off

	local outpol="allow"
	local vpn_iface_array=()
	if ((VPN_FLAG)); then
		outpol="deny"
		log INFO "VPN flag set, setting default outbound policy to deny (kill switch)."
		if detect_vpn_interfaces; then
			read -r -a vpn_iface_array <<<"$VPN_IFACES"
		else
			log WARN "VPN flag set, but no VPN interfaces detected. Outbound traffic will be blocked."
		fi
	else
		log INFO "VPN flag not set, setting default outbound policy to allow."
	fi
	run_cmd_dry ufw default "$outpol" outgoing
	log OK "Default UFW policies set."

	log INFO "Applying base firewall rules"
	if [[ -n "$PRIMARY_IF" ]]; then
		apply_ufw_rule "limit in on $PRIMARY_IF to any port $SSH_PORT proto tcp comment 'Limit SSH'"
		local primary_ip_cidr
		primary_ip_cidr=$(ip -4 addr show dev "$PRIMARY_IF" 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="inet"){print $(i+1); exit}}' || true)
		if [[ -n "$primary_ip_cidr" ]]; then
			local local_subnet
			local_subnet=$(cidr_to_network "$primary_ip_cidr" || true)
			if [[ -n "$local_subnet" ]]; then
				apply_ufw_rule "allow in on $PRIMARY_IF from $local_subnet to any port $SVP_CADDY_PORT proto tcp comment 'SVP Caddy Gateway'"
				apply_ufw_rule "allow in on $PRIMARY_IF from $local_subnet to any comment 'Allow LAN IN'"
				apply_ufw_rule "allow out on $PRIMARY_IF to $local_subnet from any comment 'Allow LAN OUT'"
				log OK "Local network access rules applied for subnet $local_subnet on $PRIMARY_IF (incl. SVP :${SVP_CADDY_PORT})"
			else
				log WARN "Could not calculate local subnet from CIDR $primary_ip_cidr"
			fi
		else
			log WARN "Could not determine primary IP CIDR. Skipping LAN rules."
		fi
	else
		log WARN "Primary interface not detected, skipping SSH and LAN rules."
	fi

	if ((JD_FLAG)); then
		log INFO "Applying JDownloader2 firewall rules"
		apply_ufw_rule "allow in 9666/tcp comment 'JDownloader2 Remote Control'"
		apply_ufw_rule "allow in 3129/tcp comment 'JDownloader2 Flashgot'"
	fi

	if ((VPN_FLAG)); then
		log INFO "Applying VPN kill switch rules"
		if [[ ${#vpn_iface_array[@]} -gt 0 ]]; then
			apply_wg_endpoint_rules
			# IMPORTANT: DNS allow + deny-other-DNS MUST be added BEFORE the catch-all
			# `allow out on $VPN_IF` rule because UFW evaluates rules top-down (first match wins).
			apply_dns_rules || log WARN "Failed to apply DNS rules."
			local VPN_IF
			for VPN_IF in "${vpn_iface_array[@]}"; do
				apply_ufw_rule "allow out on $VPN_IF comment 'Allow all outbound on VPN'"
			done
		else
			log WARN "No VPN interfaces detected. Outbound traffic remains blocked by default policy."
		fi
	fi

	log INFO "Enabling UFW"
	run_cmd_dry ufw --force enable
	log OK "UFW enabled."
	return 0
}

# --- High-Level Workflows ---

# Tear down VPN and reset firewall to a standard state.
tear_down() {
	log CAT "Tearing down VPN configuration and resetting firewall"
	megavpn_disconnect || log WARN "Failed to disconnect from VPN. Please check manually."
	restore_resolv_conf || log WARN "Failed to restore resolv.conf. DNS may require manual correction."
	log INFO "Resetting UFW rules to default"
	run_cmd_dry ufw --force reset || {
		log ERROR "Failed to reset UFW. Firewall may be in an inconsistent state."
		return 1
	}
	run_cmd_dry ufw default deny incoming
	run_cmd_dry ufw default allow outgoing
	run_cmd_dry ufw default deny routed
	run_cmd_dry ufw logging off
	run_cmd_dry ufw limit "$SSH_PORT"/tcp
	if detect_primary_interface >/dev/null 2>&1 && [[ -n "$PRIMARY_IF" ]]; then
		local primary_ip_cidr local_subnet
		primary_ip_cidr=$(ip -4 addr show dev "$PRIMARY_IF" 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="inet"){print $(i+1); exit}}' || true)
		if [[ -n "$primary_ip_cidr" ]]; then
			local_subnet=$(cidr_to_network "$primary_ip_cidr" || true)
			if [[ -n "$local_subnet" ]]; then
				apply_ufw_rule "allow in on $PRIMARY_IF from $local_subnet to any port $SVP_CADDY_PORT proto tcp comment 'SVP Caddy Gateway'"
				apply_ufw_rule "allow in on $PRIMARY_IF from $local_subnet to any comment 'Allow LAN IN'"
				apply_ufw_rule "allow out on $PRIMARY_IF to $local_subnet from any comment 'Allow LAN OUT'"
				log OK "Preserved local LAN inbound access for subnet $local_subnet on $PRIMARY_IF (incl. SVP :${SVP_CADDY_PORT})"
			fi
		fi
	fi
	run_cmd_dry ufw --force enable
	log OK "Teardown complete. System is back to default network state (LAN inbound preserved)."
	return 0
}

# Display a comprehensive status overview.
show_status() {
	log CAT "Status overview"
	run_status_cmd "UFW Status" ufw status verbose
	if command -v nmcli >/dev/null 2>&1; then
		run_status_cmd "NetworkManager WireGuard Connections" nmcli -f NAME,TYPE,DEVICE,STATE connection show
	else
		log NOTE "nmcli command not found."
	fi
	if command -v wg >/dev/null 2>&1; then
		run_status_cmd "WireGuard Interface Status" wg show
	else
		log NOTE "wg command not found; skipping interface-level WireGuard status."
	fi
	if [[ -f "$SYSCTL_UFW_FILE" ]]; then
		run_status_cmd "Sysctl Settings from $SYSCTL_UFW_FILE" cat "$SYSCTL_UFW_FILE"
	else
		log NOTE "$SYSCTL_UFW_FILE not found."
	fi
	run_status_cmd "Kernel MPTCP Sysctl Parameters (CVE-2026-98432)" sysctl -a --pattern '^net\.mptcp\.'
	run_status_cmd "In-Kernel MPTCP Endpoints (ip mptcp endpoint show)" ip mptcp endpoint show
	run_status_cmd "Active MPTCP Sockets (ss -M -t -a)" ss -M -t -a
	if command -v resolvconf >/dev/null 2>&1; then
		run_status_cmd "DNS records (resolvconf -l)" resolvconf -l
	elif command -v resolvectl >/dev/null 2>&1; then
		run_status_cmd "DNS per interface (resolvectl)" resolvectl status
	elif [[ -f "$RESOLV_FILE" ]]; then
		run_status_cmd "resolv.conf content" cat "$RESOLV_FILE"
	else
		log WARN "$RESOLV_FILE not found."
	fi
}

# Run a final check and display the resulting state.
final_verification() {
	log CAT "Performing final verification"
	audit_mptcp_exposure
	if [[ "$SILENT" -eq 0 ]]; then
		echo ""
		echo "### Listening Ports (ss -tunlp) ###"
	fi
	run_status_cmd "Listening Ports" ss -tunlp
	if [[ "$SILENT" -eq 0 ]]; then
		echo ""
		echo "### Active UFW Rules (ufw status verbose) ###"
	fi
	run_status_cmd "Active UFW Rules" ufw status verbose
}

# --- Main Execution Block ---
main() {
	trap cleanup EXIT ERR INT TERM HUP
	init_logging
	parse_args "$@"
	log CAT "Script started (args: ${*:-<none>})"

	if ! check_root; then
		exit 1
	fi

	# Handle single-action flags that exit immediately.
	if ((STATUS_FLAG)); then
		show_status
		exit 0
	fi
	if ((HARDEN_PROFILES_FLAG)); then
		if ! check_dependencies; then exit 1; fi
		harden_wg_profiles
		exit $?
	fi
	if ((DISCONNECT_FLAG)); then
		if ! check_dependencies; then exit 1; fi
		tear_down
		exit $?
	fi

	# Core setup sequence.
	if ! check_dependencies; then exit 1; fi
	detect_ufw_comment_support
	if ! detect_primary_interface; then
		log ERROR "Cannot proceed without primary interface detection."
		exit 1
	fi

	# Note: Individual backups of $SYSCTL_UFW_FILE and $UFW_DEFAULTS_FILE are
	# performed cleanly inside configure_sysctl() and configure_ufw() to avoid duplicates.

	# Apply sysctl hardening FIRST (before bringing up WireGuard) so sysctl changes
	# never strip addresses or flush routes on a newly-activated WireGuard interface,
	# and so net.ipv4.conf.all.src_valid_mark=1 is already active when WireGuard's
	# fwmark policy routing table comes up.
	configure_sysctl || log WARN "Sysctl configuration failed, proceeding..."

	if ((VPN_FLAG)); then
		backup_resolv_conf || log WARN "resolv.conf backup failed, VPN DNS rules may not be applied correctly on restore."
		local vpn_connect_failed=0
		if ! megavpn_connect; then
			vpn_connect_failed=1
			log ERROR "MegaVPN connection failed or could not be verified."
			log WARN "Proceeding fail-closed: UFW will deny outbound by default because the kill switch is active and no VPN interface is confirmed up. This is intentional, not a misconfiguration."
		fi
		# Allow the WireGuard interface and NM policy routes to settle.
		log INFO "Pausing for 2 seconds to allow VPN interface and policy routes to stabilize..."
		if [[ "$DRY_RUN" -eq 0 ]]; then
			sleep 2
		fi
		if ! detect_vpn_interfaces; then
			if ((vpn_connect_failed)); then
				log INFO "No VPN interfaces detected, consistent with the failed connection above."
			else
				log WARN "MegaVPN reported connected, but no WireGuard interface was detected. Kill switch will block outbound traffic."
			fi
		else
			# Ensure loose rp_filter (2) on WireGuard tunnel interfaces and src_valid_mark=1
			# so asymmetric/fwmark policy routing through the tunnel is never dropped as Martian.
			if [[ "$DRY_RUN" -eq 0 ]]; then
				sysctl -w net.ipv4.conf.all.src_valid_mark=1 >/dev/null 2>&1 || true
				local v_if
				for v_if in $VPN_IFACES; do
					if [[ -e "$PROC_NET_DIR/ipv4/conf/${v_if}/rp_filter" ]]; then
						printf '2' >"$PROC_NET_DIR/ipv4/conf/${v_if}/rp_filter" 2>/dev/null || true
					fi
				done
			fi
		fi
		parse_dns_servers || log WARN "Failed to parse DNS servers after connection attempt."
	fi

	configure_ufw || {
		log ERROR "UFW configuration failed. Firewall may be in an inconsistent state."
		exit 1
	}

	final_verification
	log CAT "Script finished"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
	main "$@"
fi