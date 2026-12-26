#!/usr/bin/env bash
# Network rules for the Crawler Worker network (172.30.30.0/24, docker-compose.yml): the one
# component that downloads untrusted web content gets no route to
#   169.254.0.0/16   instance metadata endpoint (managed identity tokens -> Key Vault)
#   private ranges   the VM's virtual network and the other Docker networks
#   the host itself  (INPUT chain: SSH, Docker bridge addresses)
#   168.63.129.16    Azure WireServer (VM agent, extension settings), except DNS on port 53.
#                    The Azure agent blocks it for non-root processes on the VM, but container
#                    traffic is forwarded and does not pass that rule.
# Internet egress stays open. Idempotent; `make up` runs it before starting the containers (rules
# do not survive a reboot, and the worker is not restarted at boot for that reason).
set -euo pipefail
SUBNET=172.30.30.0/24
WIRESERVER=168.63.129.16
rule() { sudo iptables -C "$@" 2>/dev/null || sudo iptables -I "$@"; }   # -I: new rules go on top
sudo iptables -L DOCKER-USER -n >/dev/null 2>&1 || sudo iptables -N DOCKER-USER
for dst in 169.254.0.0/16 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 $WIRESERVER/32; do
  rule DOCKER-USER -s "$SUBNET" -d "$dst" -j DROP
done
for proto in udp tcp; do          # inserted after the DROP, so they sit above it: DNS only
  rule DOCKER-USER -s "$SUBNET" -d $WIRESERVER/32 -p $proto --dport 53 -j ACCEPT
done
rule INPUT -s "$SUBNET" -j DROP
rule INPUT -s "$SUBNET" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
echo "crawler network $SUBNET: metadata endpoint, WireServer (except DNS), private networks and host blocked"
