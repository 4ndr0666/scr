#!/usr/bin/env bash
# Isolated Unit, End-to-End, and Profile Verification Suite for ufw.sh
# Uses sourced shell-function mocks so tests run deterministically even on noexec mounts.
set -euo pipefail

SUITE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
if [[ -n "${REPO_ROOT:-}" ]]; then
	UFW_SCRIPT="$REPO_ROOT/ufw.sh"
elif [[ -f "$SUITE_DIR/ufw.sh" ]]; then
	REPO_ROOT="$SUITE_DIR"
	UFW_SCRIPT="$SUITE_DIR/ufw.sh"
else
	REPO_ROOT="$(cd "$SUITE_DIR/.." && pwd)"
	UFW_SCRIPT="$REPO_ROOT/ufw.sh"
fi

PASS_COUNT=0
FAIL_COUNT=0
TEST_TMP=""

cleanup_suite() {
	if [[ -n "$TEST_TMP" && -d "$TEST_TMP" ]]; then
		rm -rf "$TEST_TMP"
	fi
}
trap cleanup_suite EXIT INT TERM

pass() {
	PASS_COUNT=$((PASS_COUNT + 1))
	printf '  [PASS] %s\n' "$1"
}

fail() {
	FAIL_COUNT=$((FAIL_COUNT + 1))
	printf '  [FAIL] %s\n' "$1" >&2
}

assert_eq() {
	local expected="$1" actual="$2" label="$3"
	if [[ "$expected" == "$actual" ]]; then
		pass "$label"
	else
		fail "$label (expected='$expected', actual='$actual')"
	fi
}

assert_contains() {
	local haystack="$1" needle="$2" label="$3"
	if [[ "$haystack" == *"$needle"* ]]; then
		pass "$label"
	else
		fail "$label (missing '$needle')"
	fi
}

assert_not_contains() {
	local haystack="$1" needle="$2" label="$3"
	if [[ "$haystack" != *"$needle"* ]]; then
		pass "$label"
	else
		fail "$label (unexpectedly contained '$needle')"
	fi
}

# Build a clean sandbox filesystem + sourceable mock functions (noexec-safe)
setup_mock_env() {
	local env_dir="$1"
	mkdir -p "$env_dir/logs" "$env_dir/etc/sysctl.d" "$env_dir/etc/ufw/backups" \
		"$env_dir/etc/default" "$env_dir/etc/NetworkManager/system-connections" \
		"$env_dir/proc/ipv4/conf/enp3s0" "$env_dir/proc/ipv4/conf/denver2" "$env_dir/proc/ipv4/conf/uk4" \
		"$env_dir/proc/ipv6/conf/all" "$env_dir/proc/ipv6/conf/default" "$env_dir/proc/ipv6/conf/enp3s0" \
		"$env_dir/proc/mptcp" "$env_dir/state"

	printf 'nameserver 192.168.1.1\n' >"$env_dir/etc/resolv.conf"
	printf 'IPV6=yes\n' >"$env_dir/etc/default/ufw"
	printf '1\n' >"$env_dir/proc/ipv4/conf/enp3s0/rp_filter"
	printf '1\n' >"$env_dir/proc/ipv4/conf/denver2/rp_filter"
	printf '1\n' >"$env_dir/proc/ipv4/conf/uk4/rp_filter"
	printf '1\n' >"$env_dir/proc/ipv6/conf/all/disable_ipv6"
	printf '1\n' >"$env_dir/proc/ipv6/conf/default/disable_ipv6"
	printf '1\n' >"$env_dir/proc/ipv6/conf/enp3s0/disable_ipv6"
	printf '0\n' >"$env_dir/proc/mptcp/enabled"
	printf '0\n' >"$env_dir/proc/mptcp/allow_join_initial_addr_port"

	cat <<'EOF' >"$env_dir/etc/NetworkManager/system-connections/denver2.nmconnection"
[connection]
id=denver2
uuid=ff746cbe-8e88-4029-a968-2ec8f2029f1d
type=wireguard
interface-name=denver2

[wireguard]
private-key=bfEdlWmDVgz8ot3SZ2ESsGRCWGVmHLQHFSG64BaR26E=

[wireguard-peer.Mwqisw4gOg3uivUS/w6mOpb26RKI2SYNstPTglVMEGA=]
endpoint=vpnus25035.vpn.mega.nz:51820
allowed-ips=0.0.0.0/0;::/0;

[ipv4]
address1=10.4.99.82/32
dns=10.0.0.1;
dns-search=~;
method=manual

[ipv6]
addr-gen-mode=default
address1=fc00::7274:28fe:ac7d:eb18:3/128
dns=fc00::1;
dns-search=~;
method=manual
EOF
	chmod 600 "$env_dir/etc/NetworkManager/system-connections/denver2.nmconnection"

	cat <<'EOF' >"$env_dir/etc/NetworkManager/system-connections/uk4.nmconnection"
[connection]
id=uk4
uuid=aa746cbe-8e88-4029-a968-2ec8f2029f1d
type=wireguard
interface-name=uk4

[wireguard-peer.Mwqisw4gOg3uivUS/w6mOpb26RKI2SYNstPTglVMEGA=]
endpoint=vpnuk25029.vpn.mega.nz:51820
allowed-ips=0.0.0.0/0;::/0;

[ipv4]
address1=10.3.67.232/32
dns=10.0.0.1;
dns-search=~;
method=manual

[ipv6]
address1=fc00::7274:28fe:ac7d:eb18:2/128
dns=fc00::1;
dns-search=~;
method=manual
EOF
	chmod 600 "$env_dir/etc/NetworkManager/system-connections/uk4.nmconnection"

	cat <<EOF >"$env_dir/mocks.sh"
MOCK_STATE_DIR="$env_dir/state"
MOCK_PROC_DIR="$env_dir/proc"

timeout() {
	shift
	"\$@"
}

ufw() {
	printf '%s\n' "\$*" >>"\$MOCK_STATE_DIR/ufw.calls"
	if [[ "\${1:-}" == "--version" ]]; then
		echo "ufw \${MOCK_UFW_VERSION:-0.36.2}"
		return 0
	fi
	if [[ "\${1:-}" == "status" ]]; then
		if [[ -f "\$MOCK_STATE_DIR/ufw_active_deny" ]]; then
			echo "Status: active"
			echo "Default: deny (incoming), deny (outgoing), deny (routed)"
		else
			echo "Status: active"
			echo "Default: deny (incoming), allow (outgoing), deny (routed)"
		fi
		return 0
	fi
	if [[ "\$*" == "default deny outgoing" ]]; then
		touch "\$MOCK_STATE_DIR/ufw_active_deny"
	elif [[ "\$*" == "default allow outgoing" || "\$*" == "--force reset" ]]; then
		rm -f "\$MOCK_STATE_DIR/ufw_active_deny"
	fi
	return 0
}

ip() {
	printf '%s\n' "\$*" >>"\$MOCK_STATE_DIR/ip.calls"
	if [[ "\$*" == "-o link show type wireguard"* ]]; then
		if [[ -f "\$MOCK_STATE_DIR/active_wg" ]]; then
			local iface
			while IFS= read -r iface; do
				[[ -n "\$iface" ]] && echo "99: \${iface}: <POINTOPOINT,NOARP,UP,LOWER_UP> mtu 1420 qdisc noqueue state UNKNOWN"
			done <"\$MOCK_STATE_DIR/active_wg"
		fi
		if [[ "\$*" != *" up" && -f "\$MOCK_STATE_DIR/down_wg" ]]; then
			echo "100: stale0: <POINTOPOINT,NOARP> mtu 1420 qdisc noop state DOWN"
		fi
		return 0
	fi
	if [[ "\$*" == "-4 route show default" ]]; then
		echo "default via 192.168.1.1 dev enp3s0 proto dhcp metric 100"
		return 0
	fi
	if [[ "\$*" == "-4 addr show dev enp3s0" ]]; then
		echo "2: enp3s0    inet 192.168.1.42/24 brd 192.168.1.255 scope global dynamic enp3s0"
		return 0
	fi
	return 0
}

nmcli() {
	printf '%s\n' "\$*" >>"\$MOCK_STATE_DIR/nmcli.calls"
	if [[ "\$*" == "-t -f NAME,TYPE connection show" ]]; then
		echo "enp3s0:802-3-ethernet"
		if [[ -n "\${MOCK_NM_SINGLE_WG:-}" ]]; then
			echo "\${MOCK_NM_SINGLE_WG}:wireguard"
		else
			echo "denver2:wireguard"
			echo "uk4:wireguard"
		fi
		return 0
	fi
	if [[ "\$*" == "-t -f NAME,TYPE connection show --active" ]]; then
		echo "enp3s0:802-3-ethernet"
		if [[ -f "\$MOCK_STATE_DIR/active_wg" ]]; then
			local iface
			while IFS= read -r iface; do
				[[ -n "\$iface" ]] && echo "\${iface}:wireguard"
			done <"\$MOCK_STATE_DIR/active_wg"
		fi
		return 0
	fi
	if [[ "\$*" == "-g IP4.DNS,ipv4.dns,IP6.DNS,ipv6.dns connection show "* ]]; then
		echo "10.0.0.1"
		echo 'fc00\:\:1'
		return 0
	fi
	if [[ "\$1" == "connection" && "\$2" == "up" ]]; then
		if [[ "\${MOCK_NM_UP_FAIL:-0}" == "1" ]]; then
			return 1
		fi
		printf '%s\n' "\$3" >"\$MOCK_STATE_DIR/active_wg"
		return 0
	fi
	if [[ "\$1" == "connection" && "\$2" == "down" ]]; then
		if [[ -f "\$MOCK_STATE_DIR/active_wg" ]]; then
			grep -vxF "\$3" "\$MOCK_STATE_DIR/active_wg" >"\$MOCK_STATE_DIR/active_wg.tmp" || true
			mv "\$MOCK_STATE_DIR/active_wg.tmp" "\$MOCK_STATE_DIR/active_wg"
		fi
		return 0
	fi
	return 0
}

wg() {
	printf '%s\n' "\$*" >>"\$MOCK_STATE_DIR/wg.calls"
	if [[ "\$1" == "show" && "\${3:-}" == "endpoints" ]]; then
		if [[ "\${MOCK_WG_NONE:-0}" == "1" ]]; then
			printf 'Mwqisw4gOg3uivUS/w6mOpb26RKI2SYNstPTglVMEGA=\t(none)\n'
			return 0
		fi
		if [[ "\${MOCK_WG_EMPTY:-0}" == "1" ]]; then
			return 0
		fi
		if [[ "\$2" == "denver2" ]]; then
			printf 'Mwqisw4gOg3uivUS/w6mOpb26RKI2SYNstPTglVMEGA=\t198.51.100.35:51820\n'
		elif [[ "\$2" == "uk4" ]]; then
			printf 'Mwqisw4gOg3uivUS/w6mOpb26RKI2SYNstPTglVMEGA=\t203.0.113.29:51820\n'
		fi
		return 0
	fi
	if [[ "\$1" == "show" && "\${3:-}" == "peers" ]]; then
		echo "Mwqisw4gOg3uivUS/w6mOpb26RKI2SYNstPTglVMEGA="
		return 0
	fi
	return 0
}

sysctl() {
	printf '%s\n' "\$*" >>"\$MOCK_STATE_DIR/sysctl.calls"
	if [[ "\$1" == "-w" ]]; then
		shift
		local kv
		for kv in "\$@"; do
			case "\$kv" in
			net.ipv6.conf.all.disable_ipv6=*) printf '%s\n' "\${kv#*=}" >"\$MOCK_PROC_DIR/ipv6/conf/all/disable_ipv6" ;;
			net.ipv6.conf.default.disable_ipv6=*) printf '%s\n' "\${kv#*=}" >"\$MOCK_PROC_DIR/ipv6/conf/default/disable_ipv6" ;;
			esac
		done
	fi
	return 0
}

ss() {
	echo "State Recv-Q Send-Q Local Address:Port Peer Address:Port"
	return 0
}

lsattr() {
	if [[ -f "\$MOCK_STATE_DIR/immutable_\$(basename "\$1")" ]]; then
		echo "----i---------e------- \$1"
	else
		echo "--------------e------- \$1"
	fi
	return 0
}

chattr() {
	if [[ "\$1" == "+i" ]]; then
		touch "\$MOCK_STATE_DIR/immutable_\$(basename "\$2")"
	elif [[ "\$1" == "-i" ]]; then
		rm -f "\$MOCK_STATE_DIR/immutable_\$(basename "\$2")"
	fi
	return 0
}

journalctl() {
	return 0
}

getent() {
	if [[ "\$1" == "ahostsv4" ]]; then
		echo "198.51.100.77   DGRAM \$2"
		return 0
	fi
	command getent "\$@"
}

sleep() {
	return 0
}
EOF
}

run_unit_tests() {
	echo "=== Running Isolated Unit Tests ==="
	TEST_TMP="$(mktemp -d)"
	setup_mock_env "$TEST_TMP"

	export UFW_LOG_DIR="$TEST_TMP/logs"
	export UFW_LOG_FILE="$TEST_TMP/logs/ufw.log"
	export UFW_SYSCTL_FILE="$TEST_TMP/etc/sysctl.d/99-zz-ufw-hardening.conf"
	export UFW_BACKUP_DIR="$TEST_TMP/etc/ufw/backups"
	export UFW_DEFAULTS_PATH="$TEST_TMP/etc/default/ufw"
	export UFW_RESOLV_FILE="$TEST_TMP/etc/resolv.conf"
	export UFW_RESOLV_BACKUP="$TEST_TMP/etc/resolv.conf.ufw-orig"
	export UFW_NM_CONN_DIR="$TEST_TMP/etc/NetworkManager/system-connections"
	export UFW_PROC_NET_DIR="$TEST_TMP/proc"

	# shellcheck disable=SC1090
	source "$TEST_TMP/mocks.sh"
	# shellcheck disable=SC1090
	source "$UFW_SCRIPT"
	SILENT=1
	init_logging

	# 1. is_valid_ipv4 & is_valid_ipv6
	is_valid_ipv4 "10.0.0.1" && pass "is_valid_ipv4 accepts 10.0.0.1" || fail "is_valid_ipv4 10.0.0.1"
	! is_valid_ipv4 "256.0.0.1" && pass "is_valid_ipv4 rejects 256.0.0.1" || fail "is_valid_ipv4 256.0.0.1"
	is_valid_ipv6 "fc00::1" && pass "is_valid_ipv6 accepts fc00::1" || fail "is_valid_ipv6 fc00::1"
	! is_valid_ipv6 "fc00::1::2" && pass "is_valid_ipv6 rejects double ::" || fail "is_valid_ipv6 double ::"

	# 2. cidr_to_network
	assert_eq "192.168.1.0/24" "$(cidr_to_network "192.168.1.42/24")" "cidr_to_network /24"
	assert_eq "10.0.0.0/8" "$(cidr_to_network "10.4.99.82/8")" "cidr_to_network /8"
	assert_eq "10.4.99.82/32" "$(cidr_to_network "10.4.99.82/32")" "cidr_to_network /32"
	! cidr_to_network "192.168.1.42/33" 2>/dev/null && pass "cidr_to_network rejects /33" || fail "cidr_to_network /33"

	# 3. parse_args (isolated subshells)
	(parse_args --vpn --profile=denver2 --swappiness=10 && [[ "$VPN_FLAG" -eq 1 && "$WG_PROFILE" == "denver2" && "$SWAPPINESS_VAL" -eq 10 && "$SWAPPINESS_EXPLICIT" -eq 1 ]]) \
		&& pass "parse_args handles --vpn --profile=denver2 --swappiness=10" || fail "parse_args valid"
	! (parse_args --vpn --disconnect >/dev/null 2>&1) \
		&& pass "parse_args rejects mutually exclusive --vpn --disconnect" || fail "parse_args mutual exclusion"
	! (parse_args --profile denver2 >/dev/null 2>&1) \
		&& pass "parse_args rejects --profile without --vpn" || fail "parse_args profile without vpn"
	! (parse_args --swappiness 250 >/dev/null 2>&1) \
		&& pass "parse_args rejects --swappiness > 200" || fail "parse_args swappiness range"

	# 4. check_root
	(DRY_RUN=1 check_root) && pass "check_root allows non-root in --dry-run" || fail "check_root dry-run"

	# 5. check_dependencies
	(VPN_FLAG=1 check_dependencies) && pass "check_dependencies passes with mocked binaries" || fail "check_dependencies"

	# 6. is_immutable / set_immutable / remove_immutable
	touch "$TEST_TMP/imm_test"
	set_immutable "$TEST_TMP/imm_test"
	is_immutable "$TEST_TMP/imm_test" && pass "set_immutable + is_immutable" || fail "set_immutable"
	remove_immutable "$TEST_TMP/imm_test"
	! is_immutable "$TEST_TMP/imm_test" && pass "remove_immutable clears flag" || fail "remove_immutable"

	# 7. detect_primary_interface (even while denver2 is active!)
	printf 'denver2\n' >"$TEST_TMP/state/active_wg"
	detect_primary_interface
	assert_eq "enp3s0" "$PRIMARY_IF" "detect_primary_interface detects enp3s0 while VPN active"

	# 8. detect_vpn_interfaces (ignores DOWN stale0)
	touch "$TEST_TMP/state/down_wg"
	detect_vpn_interfaces
	assert_eq "denver2" "$VPN_IFACES" "detect_vpn_interfaces returns only UP WireGuard interface"

	# 9. backup_resolv_conf & restore_resolv_conf (regular file + symlink)
	backup_resolv_conf
	assert_eq "1" "$RESOLV_BACKUP_CREATED" "backup_resolv_conf sets RESOLV_BACKUP_CREATED"
	printf 'nameserver 10.0.0.1\n' >"$RESOLV_FILE"
	restore_resolv_conf
	assert_contains "$(cat "$RESOLV_FILE")" "192.168.1.1" "restore_resolv_conf restores regular file"
	rm -f "$RESOLV_FILE"
	ln -s "/run/resolvconf/resolv.conf" "$RESOLV_FILE"
	backup_resolv_conf
	assert_eq "SYMLINK:/run/resolvconf/resolv.conf" "$(cat "$RESOLV_BACKUP")" "backup_resolv_conf records symlink target"
	rm -f "$RESOLV_FILE"
	printf 'nameserver 10.0.0.1\n' >"$RESOLV_FILE"
	restore_resolv_conf
	assert_eq "/run/resolvconf/resolv.conf" "$(readlink "$RESOLV_FILE")" "restore_resolv_conf restores symlink"
	rm -f "$RESOLV_FILE"
	printf 'nameserver 192.168.1.1\n' >"$RESOLV_FILE"

	# 10. parse_dns_servers (IPv4 + IPv6 from NM + resolv.conf lock)
	WG_PROFILE="denver2"
	parse_dns_servers
	assert_contains "${VPN_DNS_SERVERS[*]}" "10.0.0.1" "parse_dns_servers parses IPv4 10.0.0.1"
	assert_contains "${VPN_DNS_SERVERS[*]}" "fc00::1" "parse_dns_servers parses IPv6 fc00::1"
	assert_contains "$(cat "$RESOLV_FILE")" "nameserver fc00::1" "parse_dns_servers writes IPv6 DNS to static resolv.conf"

	# 11. resolve_profile_endpoint
	assert_eq "vpnus25035.vpn.mega.nz:51820" "$(resolve_profile_endpoint "denver2")" "resolve_profile_endpoint extracts MegaVPN endpoint"

	# 12. select_wg_profile
	(WG_PROFILE=""; MOCK_NM_SINGLE_WG="denver2" select_wg_profile && [[ "$WG_PROFILE" == "denver2" ]]) \
		&& pass "select_wg_profile auto-selects sole profile" || fail "select_wg_profile single"
	! (WG_PROFILE=""; select_wg_profile) \
		&& pass "select_wg_profile fails cleanly on multiple profiles non-interactively" || fail "select_wg_profile multi"

	# 13. detect_ufw_comment_support & apply_ufw_rule
	MOCK_UFW_VERSION="0.36.2" detect_ufw_comment_support
	assert_eq "1" "$UFW_SUPPORTS_COMMENT" "detect_ufw_comment_support >= 0.35"
	MOCK_UFW_VERSION="0.34" detect_ufw_comment_support
	assert_eq "0" "$UFW_SUPPORTS_COMMENT" "detect_ufw_comment_support < 0.35"
	UFW_SUPPORTS_COMMENT=1
	: >"$TEST_TMP/state/ufw.calls"
	apply_ufw_rule "allow out on denver2 comment 'Allow VPN'"
	assert_eq "allow out on denver2 comment Allow VPN" "$(cat "$TEST_TMP/state/ufw.calls")" "apply_ufw_rule strips single quotes around comment"

	# 14. allow_bootstrap_handshake
	: >"$TEST_TMP/state/ufw.calls"
	touch "$TEST_TMP/state/ufw_active_deny"
	WG_PROFILE="uk4"
	PRIMARY_IF="enp3s0"
	allow_bootstrap_handshake
	assert_contains "$(cat "$TEST_TMP/state/ufw.calls")" "insert 1 allow out on enp3s0 to any port 51820 proto udp" "allow_bootstrap_handshake inserts WireGuard UDP rule at pos 1"
	assert_contains "$(cat "$TEST_TMP/state/ufw.calls")" "insert 1 allow out on enp3s0 to any port 53 proto udp" "allow_bootstrap_handshake inserts bootstrap DNS rule at pos 1"
	rm -f "$TEST_TMP/state/ufw_active_deny"

	# 15. apply_dns_rules (IPv4 + IPv6 + deny other DNS)
	: >"$TEST_TMP/state/ufw.calls"
	VPN_IFACES="denver2"
	VPN_DNS_SERVERS=("10.0.0.1" "fc00::1")
	apply_dns_rules
	local dns_calls
	dns_calls="$(cat "$TEST_TMP/state/ufw.calls")"
	assert_contains "$dns_calls" "allow out on denver2 to 10.0.0.1 port 53 proto udp" "apply_dns_rules allows IPv4 VPN DNS"
	assert_contains "$dns_calls" "allow out on denver2 to fc00::1 port 53 proto udp" "apply_dns_rules allows IPv6 VPN DNS"
	assert_contains "$dns_calls" "deny out to any port 53" "apply_dns_rules blocks other DNS"

	# 16. apply_wg_endpoint_rules (wg show + fallback when wg returns empty)
	: >"$TEST_TMP/state/ufw.calls"
	PRIMARY_IF="enp3s0"
	VPN_IFACES="denver2"
	WG_PROFILE="denver2"
	apply_wg_endpoint_rules
	assert_contains "$(cat "$TEST_TMP/state/ufw.calls")" "allow out on enp3s0 to 198.51.100.35 port 51820 proto udp" "apply_wg_endpoint_rules allows resolved wg endpoint"

	: >"$TEST_TMP/state/ufw.calls"
	MOCK_WG_EMPTY=1 apply_wg_endpoint_rules
	assert_contains "$(cat "$TEST_TMP/state/ufw.calls")" "allow out on enp3s0 to 198.51.100.77 port 51820 proto udp" "apply_wg_endpoint_rules falls back to NM profile hostname resolution"
	: >"$TEST_TMP/state/ufw.calls"
	MOCK_WG_NONE=1 apply_wg_endpoint_rules
	assert_contains "$(cat "$TEST_TMP/state/ufw.calls")" "allow out on enp3s0 to 198.51.100.77 port 51820 proto udp" "apply_wg_endpoint_rules falls back when wg reports (none)"

	# 16b. restore_resolv_conf_temp restores host DNS while preserving RESOLV_BACKUP
	printf 'nameserver 192.168.1.1\n' >"$RESOLV_BACKUP"
	printf 'nameserver 10.0.0.1\n' >"$RESOLV_FILE"
	restore_resolv_conf_temp
	assert_contains "$(cat "$RESOLV_FILE")" "192.168.1.1" "restore_resolv_conf_temp restores LAN DNS for profile switch"
	[[ -f "$RESOLV_BACKUP" ]] && pass "restore_resolv_conf_temp preserves RESOLV_BACKUP" || fail "restore_resolv_conf_temp deleted backup"

	# 16c. megavpn_connect repairs (none) endpoint via wg set
	: >"$TEST_TMP/state/wg.calls"
	WG_PROFILE="uk4"
	MOCK_WG_NONE=1 megavpn_connect
	assert_contains "$(cat "$TEST_TMP/state/wg.calls")" "set uk4 peer Mwqisw4gOg3uivUS/w6mOpb26RKI2SYNstPTglVMEGA= endpoint 198.51.100.77:51820" "megavpn_connect repairs (none) endpoint via wg set"
	printf 'denver2\n' >"$TEST_TMP/state/active_wg"
	WG_PROFILE="denver2"

	# 17. configure_sysctl (no glob, rp_filter=2 on denver2, rp_filter=1 on enp3s0, no dry-run tmp leak)
	configure_sysctl
	assert_not_contains "$(cat "$SYSCTL_UFW_FILE")" "net.ipv4.conf.*.rp_filter" "configure_sysctl omits non-procps rp_filter glob"
	assert_eq "2" "$(cat "$TEST_TMP/proc/ipv4/conf/denver2/rp_filter")" "configure_sysctl sets rp_filter=2 on WireGuard denver2"
	assert_eq "1" "$(cat "$TEST_TMP/proc/ipv4/conf/enp3s0/rp_filter")" "configure_sysctl sets rp_filter=1 on physical enp3s0"
	assert_eq "" "$SYSCTL_TMP_FILE" "configure_sysctl clears SYSCTL_TMP_FILE"

	# 18. configure_ufw rule ordering: DNS rules MUST precede `allow out on denver2`!
	: >"$TEST_TMP/state/ufw.calls"
	PRIMARY_IF="enp3s0"
	VPN_FLAG=1
	VPN_IFACES="denver2"
	VPN_DNS_SERVERS=("10.0.0.1" "fc00::1")
	configure_ufw
	local deny_line allow_all_line
	deny_line=$(grep -n "deny out to any port 53" "$TEST_TMP/state/ufw.calls" | head -n1 | cut -d: -f1)
	allow_all_line=$(grep -n "allow out on denver2 comment Allow all outbound on VPN" "$TEST_TMP/state/ufw.calls" | head -n1 | cut -d: -f1)
	if [[ -n "$deny_line" && -n "$allow_all_line" && "$deny_line" -lt "$allow_all_line" ]]; then
		pass "configure_ufw orders DNS allow+deny (line $deny_line) strictly BEFORE catch-all allow out on VPN (line $allow_all_line)"
	else
		fail "configure_ufw rule ordering invalid (deny=$deny_line, allow_all=$allow_all_line)"
	fi
	assert_contains "$(cat "$TEST_TMP/state/ufw.calls")" "port 3000 proto tcp comment SVP Caddy Gateway" "configure_ufw opens canonical SVP Caddy port 3000 for LAN subnet"

	# 19. harden_wg_profiles (idempotency + persistent-keepalive=25 injection)
	harden_wg_profiles
	assert_contains "$(cat "$NM_CONN_DIR/denver2.nmconnection")" "persistent-keepalive=25" "harden_wg_profiles injects persistent-keepalive=25"
	assert_contains "$(cat "$TEST_TMP/state/nmcli.calls")" "connection modify denver2 connection.autoconnect no ipv4.dns-priority -42 ipv6.dns-priority -42" "harden_wg_profiles sets autoconnect=no and dns-priority=-42"
	local ka_count
	harden_wg_profiles
	ka_count=$(grep -c '^persistent-keepalive=25$' "$NM_CONN_DIR/denver2.nmconnection")
	assert_eq "1" "$ka_count" "harden_wg_profiles is idempotent (exactly 1 persistent-keepalive=25)"

	# 20. megavpn_connect IPv6 toggle & default restore + megavpn_disconnect
	printf '1\n' >"$TEST_TMP/proc/ipv6/conf/all/disable_ipv6"
	printf '1\n' >"$TEST_TMP/proc/ipv6/conf/default/disable_ipv6"
	WG_PROFILE="uk4"
	megavpn_connect
	assert_eq "0" "$(cat "$TEST_TMP/proc/ipv6/conf/all/disable_ipv6")" "megavpn_connect enables all.disable_ipv6=0 for tunnel IPv6"
	assert_eq "1" "$(cat "$TEST_TMP/proc/ipv6/conf/default/disable_ipv6")" "megavpn_connect restores default.disable_ipv6=1 after tunnel up"
	assert_eq "1" "$(cat "$TEST_TMP/proc/ipv6/conf/enp3s0/disable_ipv6")" "megavpn_connect preserves enp3s0 disable_ipv6=1"
	assert_eq "uk4" "$(cat "$TEST_TMP/state/active_wg")" "megavpn_connect switched active tunnel from denver2 to uk4"

	megavpn_disconnect
	assert_eq "" "$(cat "$TEST_TMP/state/active_wg")" "megavpn_disconnect tears down active tunnel"

	# 21. audit_mptcp_exposure & show_status
	audit_mptcp_exposure && pass "audit_mptcp_exposure executes cleanly" || fail "audit_mptcp_exposure"
	show_status && pass "show_status executes cleanly" || fail "show_status"
}

run_e2e_tests() {
	echo "=== Running End-to-End Mocked Workflow Tests ==="
	local e2e_tmp
	e2e_tmp="$(mktemp -d)"
	setup_mock_env "$e2e_tmp"

	local env_vars=(
		"UFW_LOG_DIR=$e2e_tmp/logs"
		"UFW_LOG_FILE=$e2e_tmp/logs/ufw.log"
		"UFW_SYSCTL_FILE=$e2e_tmp/etc/sysctl.d/99-zz-ufw-hardening.conf"
		"UFW_BACKUP_DIR=$e2e_tmp/etc/ufw/backups"
		"UFW_DEFAULTS_PATH=$e2e_tmp/etc/default/ufw"
		"UFW_RESOLV_FILE=$e2e_tmp/etc/resolv.conf"
		"UFW_RESOLV_BACKUP=$e2e_tmp/etc/resolv.conf.ufw-orig"
		"UFW_NM_CONN_DIR=$e2e_tmp/etc/NetworkManager/system-connections"
		"UFW_PROC_NET_DIR=$e2e_tmp/proc"
	)

	run_main() {
		env "${env_vars[@]}" bash -c '
			source "'"$e2e_tmp/mocks.sh"'"
			source "'"$UFW_SCRIPT"'"
			check_root() { return 0; }
			main "$@"
		' ufw.sh "$@"
	}

	# E2E 1: --dry-run (zero mutations)
	run_main --vpn --profile denver2 --dry-run --silent
	if [[ ! -f "$e2e_tmp/etc/sysctl.d/99-zz-ufw-hardening.conf" && ! -f "$e2e_tmp/etc/resolv.conf.ufw-orig" ]]; then
		pass "E2E: --vpn --dry-run performs zero filesystem mutations"
	else
		fail "E2E: --vpn --dry-run unexpectedly mutated files"
	fi

	# E2E 2: --harden-profiles --dry-run, --status --dry-run, --disconnect --dry-run
	run_main --harden-profiles --dry-run --silent && pass "E2E: --harden-profiles --dry-run exits 0" || fail "E2E: --harden-profiles --dry-run"
	run_main --status --dry-run --silent && pass "E2E: --status --dry-run exits 0" || fail "E2E: --status --dry-run"
	run_main --disconnect --dry-run --silent && pass "E2E: --disconnect --dry-run exits 0" || fail "E2E: --disconnect --dry-run"

	# E2E 3: Full --harden-profiles workflow
	run_main --harden-profiles --silent && pass "E2E: full --harden-profiles workflow" || fail "E2E: full --harden-profiles"

	# E2E 4: Full --vpn --profile denver2 --backup workflow
	run_main --vpn --profile denver2 --backup --silent && pass "E2E: full --vpn --profile denver2 --backup workflow" || fail "E2E: full connect denver2"
	assert_eq "denver2" "$(cat "$e2e_tmp/state/active_wg")" "E2E: denver2 active after connect"
	assert_eq "2" "$(cat "$e2e_tmp/proc/ipv4/conf/denver2/rp_filter")" "E2E: denver2 rp_filter=2"

	# E2E 5: Switch profile denver2 -> uk4 while kill switch is active!
	: >"$e2e_tmp/state/ufw.calls"
	run_main --vpn --profile uk4 --silent && pass "E2E: profile switch denver2 -> uk4 under active kill switch" || fail "E2E: profile switch"
	assert_contains "$(cat "$e2e_tmp/state/ufw.calls")" "insert 1 allow out on enp3s0 to any port 51820 proto udp" "E2E: switch inserted bootstrap handshake rule"
	assert_eq "uk4" "$(cat "$e2e_tmp/state/active_wg")" "E2E: uk4 active after switch"

	# E2E 6: Disconnect restores resolv.conf and resets UFW
	run_main --disconnect --silent && pass "E2E: full --disconnect workflow" || fail "E2E: full disconnect"
	assert_contains "$(cat "$e2e_tmp/etc/resolv.conf")" "192.168.1.1" "E2E: disconnect restored original resolv.conf"

	# E2E 7: Fail-closed when nmcli connection up fails
	: >"$e2e_tmp/state/ufw.calls"
	MOCK_NM_UP_FAIL=1 run_main --vpn --profile denver2 --silent && pass "E2E: failed connect completes fail-closed UFW lockdown" || fail "E2E: fail-closed connect"
	assert_contains "$(cat "$e2e_tmp/state/ufw.calls")" "default deny outgoing" "E2E: fail-closed sets default deny outgoing"
	assert_not_contains "$(cat "$e2e_tmp/state/ufw.calls")" "allow out on denver2" "E2E: fail-closed does NOT allow outbound on down tunnel"

	rm -rf "$e2e_tmp"
}

run_profile_tests() {
	echo "=== Running WireGuard Profile Integrity Tests ==="
	local p conf
	for p in denver2 italy5 portugal3 uk4 va_ashburn1; do
		conf="$REPO_ROOT/profiles/${p}.conf"
		if [[ ! -f "$conf" ]]; then
			fail "Profile missing: $conf"
			continue
		fi
		grep -qE '^PrivateKey = [A-Za-z0-9+/]{43}=$' "$conf" && pass "$p: valid 44-char base64 PrivateKey" || fail "$p: invalid PrivateKey"
		grep -qE '^PublicKey = [A-Za-z0-9+/]{43}=$' "$conf" && pass "$p: valid 44-char base64 PublicKey" || fail "$p: invalid PublicKey"
		grep -qE '^Address = 10\.[0-9]+\.[0-9]+\.[0-9]+/32, fc00::[0-9a-f:]+/128$' "$conf" && pass "$p: valid dual-stack Address" || fail "$p: invalid Address"
		grep -qE '^DNS = 10\.0\.0\.1, fc00::1$' "$conf" && pass "$p: valid MegaVPN dual-stack DNS" || fail "$p: invalid DNS"
		grep -qE '^AllowedIPs = 0\.0\.0\.0/0, ::/0$' "$conf" && pass "$p: valid full-tunnel AllowedIPs" || fail "$p: invalid AllowedIPs"
		grep -qE '^Endpoint = [a-z0-9]+\.vpn\.mega\.nz:51820$' "$conf" && pass "$p: valid MegaVPN Endpoint" || fail "$p: invalid Endpoint"
		grep -qE '^PersistentKeepalive = 25$' "$conf" && pass "$p: PersistentKeepalive = 25 present" || fail "$p: missing PersistentKeepalive"
	done
}

mode="${1:-all}"
case "$mode" in
--unit) run_unit_tests ;;
--e2e) run_e2e_tests ;;
--profiles) run_profile_tests ;;
all)
	run_unit_tests
	run_e2e_tests
	run_profile_tests
	;;
*)
	echo "Usage: $0 [--unit|--e2e|--profiles|all]" >&2
	exit 2
	;;
esac

echo ""
echo "Summary: $PASS_COUNT passed, $FAIL_COUNT failed"
((FAIL_COUNT == 0))