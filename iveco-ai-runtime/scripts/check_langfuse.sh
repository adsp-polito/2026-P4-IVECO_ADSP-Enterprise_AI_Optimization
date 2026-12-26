#!/usr/bin/env bash
# Show the latest observations received by Langfuse (the Nebuly AI stand-in): verifies that the
# LLM Engine Adapter reports every model call. Usage: scripts/check_langfuse.sh [minutes, default 60]
# Keys come from Key Vault and reach curl on stdin (-K -), never on the command line.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/lib/kv.sh
PK=$(kv_get langfuse-public-key)
SK=$(kv_get langfuse-secret-key)
HOST=$(kv_get langfuse-host)
FROM=$(date -u -d "-${1:-60} minutes" +%Y-%m-%dT%H:%M:%SZ)
TO=$(date -u +%Y-%m-%dT%H:%M:%SZ)
printf 'user = "%s:%s"\n' "$PK" "$SK" \
  | curl -s -K - "$HOST/api/public/v2/observations?fields=core,basic,usage&fromStartTime=$FROM&toStartTime=$TO" \
  | jq -r '(.data // [])[] | "\(.startTime)  \(.name // "-")  model=\(.model // .providedModelName // "-")  tokens=\(.usageDetails.total // .usage.total // "-")",
           (.message? // empty)'
