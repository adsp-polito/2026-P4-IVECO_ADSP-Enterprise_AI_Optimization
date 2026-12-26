#!/usr/bin/env bash
# Daily incremental snapshot of the VM OS disk. Keeps the newest $KEEP auto snapshots.
# Auth: VM system-assigned managed identity (no secrets on disk).
set -euo pipefail

KEEP="${KEEP:-5}"
LOG=/var/log/iveco-backup.log
exec >>"$LOG" 2>&1
echo "== $(date -Is) vm_snapshot start"

az login --identity --output none

# Discover own VM from the instance metadata service
META=$(curl -s -H Metadata:true "http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01")
RG=$(echo "$META" | jq -r .resourceGroupName)
VM=$(echo "$META" | jq -r .name)
LOC=$(echo "$META" | jq -r .location | tr '[:upper:]' '[:lower:]')   # VM region (RG may live elsewhere)

DISK_ID=$(az vm show -g "$RG" -n "$VM" --query storageProfile.osDisk.managedDisk.id -o tsv)
[ -n "$DISK_ID" ] || { echo "ERROR: could not read OS disk id (identity role missing?)"; exit 1; }
NAME="snap-auto-$(date +%Y%m%d-%H%M)"

az snapshot create -g "$RG" -n "$NAME" -l "$LOC" \
  --source "$DISK_ID" --incremental true --sku Standard_LRS \
  --tags backup=auto project=iveco-ai-runtime --output none
echo "created $NAME"

# Retention: delete auto snapshots beyond the newest $KEEP
az snapshot list -g "$RG" --query "[?tags.backup=='auto'] | sort_by(@, &timeCreated)[].name" -o tsv \
  | head -n -"$KEEP" | while read -r old; do
      [ -n "$old" ] && az snapshot delete -g "$RG" -n "$old" --no-wait && echo "deleted $old"
    done

echo "== $(date -Is) vm_snapshot done"
