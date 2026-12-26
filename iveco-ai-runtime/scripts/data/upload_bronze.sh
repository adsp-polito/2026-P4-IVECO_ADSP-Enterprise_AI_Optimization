#!/usr/bin/env bash
# Mirror the Bronze layer (data/bronze) to Azure Blob under bronze/. Safe to re-run.
# The Crawling Orchestration already mirrors every crawl run; this is the manual full mirror.
# Content-addressed blobs never change, so they are uploaded once; the catalog and the crawl log
# are replaced. The storage connection string comes from Key Vault (VM managed identity) and is
# passed to `az` through the environment, never on the command line.
set -euo pipefail
cd "$(dirname "$0")/../.."
. scripts/lib/kv.sh
AZURE_STORAGE_CONNECTION_STRING="$(kv_get azure-storage-connection-string)"
export AZURE_STORAGE_CONNECTION_STRING
C="${AZURE_CONTAINER:-iveco-raw}"
az storage blob upload-batch -d "$C" -s data/bronze --destination-path bronze --pattern "*/blobs/*" \
  --overwrite false --only-show-errors -o none
az storage blob upload-batch -d "$C" -s data/bronze --destination-path bronze --pattern "*.jsonl" \
  --overwrite true --only-show-errors -o none
n=$(az storage blob list -c "$C" --prefix bronze/ --num-results 10000 --query "length(@)" -o tsv)
echo "blobs under bronze/: $n"
