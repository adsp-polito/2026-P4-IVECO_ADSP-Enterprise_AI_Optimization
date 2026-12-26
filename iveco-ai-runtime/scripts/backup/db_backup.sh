#!/usr/bin/env bash
# Backup of Postgres + Qdrant to Azure Blob (schedule: install_cron.sh). Keeps the newest $KEEP of each.
# The storage connection string comes from Key Vault (VM managed identity) and is passed to `az`
# through the environment, never on the command line.
set -euo pipefail

cd "$(dirname "$0")/../.."
. scripts/lib/kv.sh

KEEP="${KEEP:-7}"
CONTAINER=backups
STAMP=$(date +%Y%m%d-%H%M)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
LOG=/var/log/iveco-backup.log
exec >>"$LOG" 2>&1
echo "== $(date -Is) db_backup start"

AZURE_STORAGE_CONNECTION_STRING="$(kv_get azure-storage-connection-string)"
export AZURE_STORAGE_CONNECTION_STRING          # read by every `az storage` command below

az storage container create -n "$CONTAINER" --output none

# Postgres (all databases: Instance DB, UI Backend DB, LLM Engine Adapter)
docker compose exec -T postgres pg_dumpall -U "${POSTGRES_USER:-iveco}" | gzip > "$TMP/postgres-$STAMP.sql.gz"

# Qdrant (full storage snapshot via API)
SNAP=$(curl -s -X POST http://127.0.0.1:6333/snapshots | jq -r .result.name)
curl -s "http://127.0.0.1:6333/snapshots/$SNAP" -o "$TMP/qdrant-$STAMP.snapshot"
curl -s -X DELETE "http://127.0.0.1:6333/snapshots/$SNAP" >/dev/null

az storage blob upload-batch -d "$CONTAINER" -s "$TMP" --output none
echo "uploaded postgres-$STAMP, qdrant-$STAMP"

# Retention
for prefix in postgres qdrant; do
  az storage blob list -c "$CONTAINER" --prefix "$prefix-" --query "sort_by(@,&name)[].name" -o tsv \
  | head -n -"$KEEP" | while read -r old; do
      [ -n "$old" ] && az storage blob delete -c "$CONTAINER" -n "$old" && echo "deleted $old"
    done
done

echo "== $(date -Is) db_backup done"
