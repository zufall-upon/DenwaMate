#!/bin/sh
# DenwaMate fixed line (Hikari Denwa router) on Ubuntu/Kubuntu: open the call
# ports in ufw, only for the local subnet where the router is.
#
#   fixed-line-firewall.sh status          -> "enabled" when ufw is active
#   fixed-line-firewall.sh subnet          -> the local private subnet (a.b.c.d/n)
#   fixed-line-firewall.sh offer RECORD    -> explain, ask (stdin), add, record
#   fixed-line-firewall.sh remove RECORD   -> remove exactly the recorded rules
#
# sudo is used only after the person answers "y". Nothing else is changed.
# Ports must match tools/fixed_line.py (SIP_PORT, RTP_START..RTP_START+RTP_SPAN).
set -eu
PROG=${0##*/}
SIP_PORT=5062
RTP_PORTS=21000:21020
UFW_CONF=${DENWAMATE_UFW_CONF:-/etc/ufw/ufw.conf}

ufw_enabled() {
    command -v ufw >/dev/null 2>&1 || return 1
    [ -r "$UFW_CONF" ] || return 1
    grep -Eq '^[[:space:]]*ENABLED[[:space:]]*=[[:space:]]*"?yes"?[[:space:]]*$' "$UFW_CONF"
}

local_subnet() {
    dev=$(ip -4 route show default 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit }}')
    [ -n "$dev" ] || return 1
    cidr=$(ip -4 -o addr show dev "$dev" 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "inet") { print $(i + 1); exit }}')
    [ -n "$cidr" ] || return 1
    python3 - "$cidr" <<'PY'
import ipaddress, sys
network = ipaddress.ip_interface(sys.argv[1]).network
# A home LAN (RFC 1918) only; "is_private" also covers documentation ranges.
lans = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
if not any(network.subnet_of(lan) for lan in lans) or not 8 <= network.prefixlen <= 30:
    raise SystemExit(1)
print(network)
PY
}

rules() {  # $1 = subnet
    printf '%s\n' "from $1 to any port $SIP_PORT proto udp" "from $1 to any port $RTP_PORTS proto udp"
}

case ${1:-} in
    status)
        if ufw_enabled; then echo enabled; else echo disabled; fi ;;
    subnet)
        local_subnet ;;
    offer)
        record=${2:?record file required}
        if [ -s "$record" ]; then
            echo "The DenwaMate fixed-line firewall rules are already recorded: $record"
            exit 0
        fi
        if ! ufw_enabled; then
            echo "ufw is not enabled; no firewall change is needed for the fixed line."
            exit 0
        fi
        if ! subnet=$(local_subnet); then
            echo "No local network with a router was found; the firewall was not changed."
            echo "Connect to the router's network and run: sh $0 offer $record"
            exit 0
        fi
        echo "DenwaMate fixed line: the Hikari Denwa router calls this PC's IP extension."
        echo "ufw is enabled, so these rules are needed (only from $subnet, the router's network):"
        rules "$subnet" | sed 's/^/  sudo ufw allow /'
        echo "Uninstalling DenwaMate removes exactly these rules."
        printf 'Add these firewall rules now with sudo? [y/N] '
        answer=
        read -r answer || answer=
        case $answer in
            y|Y|yes|YES) ;;
            *) echo "The firewall was not changed. Later: sh $0 offer $record"; exit 0 ;;
        esac
        failed=0
        : > "$record"
        for port in $SIP_PORT $RTP_PORTS; do
            # Recorded only once added, so removal never touches other rules.
            if sudo ufw allow from "$subnet" to any port "$port" proto udp comment 'DenwaMate fixed line' >/dev/null; then
                printf '%s\n' "from $subnet to any port $port proto udp" >> "$record"
            else
                failed=1
            fi
        done
        [ -s "$record" ] || rm -f "$record"
        if [ "$failed" -eq 0 ]; then echo "Firewall rules added for $subnet."
        else echo "$PROG: the firewall rules could not all be added (sudo or ufw failed)." >&2; exit 1; fi ;;
    remove)
        record=${2:?record file required}
        [ -s "$record" ] || exit 0
        echo "Removing the DenwaMate fixed-line firewall rules (sudo):"
        failed=0
        kept=$(mktemp)
        while IFS= read -r rule; do
            case $rule in
                "from "*" to any port $SIP_PORT proto udp"|"from "*" to any port $RTP_PORTS proto udp") ;;
                *) echo "$PROG: skipped an unexpected recorded rule: $rule" >&2; continue ;;
            esac
            subnet=${rule#from }; subnet=${subnet%% *}
            port=${rule#* port }; port=${port%% *}
            if ! sudo ufw delete allow from "$subnet" to any port "$port" proto udp >/dev/null </dev/null; then
                failed=1; printf '%s\n' "$rule" >> "$kept"
            fi
        done < "$record"
        if [ "$failed" -ne 0 ]; then mv "$kept" "$record"; else rm -f "$kept"; fi
        if [ "$failed" -eq 0 ]; then rm -f "$record"; echo "Firewall rules removed."
        else echo "$PROG: some rules could not be removed; they are still listed in $record" >&2; exit 1; fi ;;
    *)
        echo "usage: $PROG status|subnet|offer RECORD|remove RECORD" >&2; exit 2 ;;
esac