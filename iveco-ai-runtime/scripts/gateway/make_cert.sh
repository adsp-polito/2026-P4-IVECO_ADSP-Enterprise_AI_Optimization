#!/usr/bin/env bash
# Self-signed TLS certificate of the Application Gateway (browser warning expected: the gateway is
# reached only through an SSH tunnel on localhost). Production: certificate from Key Vault on Azure
# Application Gateway. Kept out of git (.gitignore).
set -euo pipefail
cd "$(dirname "$0")/../.."
D=infra/gateway/certs
mkdir -p "$D"
[ -f "$D/gateway.crt" ] && { echo "certificate exists: $D/gateway.crt"; exit 0; }
umask 077
openssl req -x509 -newkey rsa:2048 -sha256 -days 365 -nodes -keyout "$D/gateway.key" -out "$D/gateway.crt" \
  -subj "/CN=localhost/O=IVECO AI Platform mock-up" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" 2>/dev/null
chmod 600 "$D/gateway.key"; chmod 644 "$D/gateway.crt"
echo "certificate: $D/gateway.crt (365 days)"
