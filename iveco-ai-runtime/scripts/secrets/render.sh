#!/usr/bin/env bash
# Key Vault -> /run/iveco (tmpfs: in memory only, gone at shutdown) for the containers that cannot
# read Key Vault themselves:
#   litellm.env         third-party image: provider keys, Langfuse keys, master key, its database URL
#   postgres_password   third-party image (POSTGRES_PASSWORD_FILE)
#   crawler.env         Crawler Worker: isolated, no managed identity; only its two queue-scoped
#                       Service Bus keys and the Application Insights connection string
# Our Function Apps read Key Vault at runtime with the VM's managed identity and need nothing here.
# Values are read with `az` (VM managed identity) and never appear on a command line.
set -euo pipefail
cd "$(dirname "$0")/../.."
. ./.azure-resources.env
DIR=/run/iveco
sudo install -d -o "$(id -u)" -g "$(id -g)" -m 700 "$DIR"
az account show -o none 2>/dev/null || az login --identity -o none
get() { az keyvault secret show --vault-name "$KEY_VAULT_NAME" -n "$1" --query value -o tsv; }
umask 077
PGUSER=$(grep -E '^POSTGRES_USER=' .env 2>/dev/null | cut -d= -f2- || true)
PGUSER=${PGUSER:-iveco}
PGPW=$(get postgres-password)
printf '%s' "$PGPW" > "$DIR/postgres_password"
# URL form for DATABASE_URL (characters such as @ : / in the password would break the URL)
PGPW_URL=$(printf '%s' "$PGPW" | python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.stdin.read(), safe=""))')
{
  echo "GEMINI_API_KEY=$(get gemini-api-key)"
  echo "GROQ_API_KEY=$(get groq-api-key)"
  echo "LANGFUSE_PUBLIC_KEY=$(get langfuse-public-key)"
  echo "LANGFUSE_SECRET_KEY=$(get langfuse-secret-key)"
  echo "LANGFUSE_HOST=$(get langfuse-host)"
  echo "LITELLM_MASTER_KEY=$(get litellm-master-key)"
  echo "DATABASE_URL=postgresql://$PGUSER:$PGPW_URL@postgres:5432/litellm"
} > "$DIR/litellm.env"
{
  echo "SB_CRAWL_JOBS_LISTEN=$(get sb-crawl-jobs-listen)"
  echo "SB_CRAWL_RESULTS_SEND=$(get sb-crawl-results-send)"
  echo "APPINSIGHTS_CONNECTION=$(get appinsights-connection)"
} > "$DIR/crawler.env"
echo "secrets rendered to $DIR (tmpfs): $(ls "$DIR" | tr '\n' ' ')"
