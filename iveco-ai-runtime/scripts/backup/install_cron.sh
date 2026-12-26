#!/usr/bin/env bash
# Installs the automatic backup schedule (run once on the VM with sudo).
# The VM runs only while someone works (stopped at night), so the database backup runs every
# 3 hours during the day and the disk snapshot runs in the evening + once at every boot.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
chmod +x "$DIR"/*.sh
touch /var/log/iveco-backup.log && chown azureuser /var/log/iveco-backup.log

cat > /etc/cron.d/iveco-backup <<EOF
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# Postgres + Qdrant at 09:30, 12:30, 15:30, 18:30, 21:30 (Rome time is set on the VM);
# the newest 15 are kept (about 3 working days)
30 9-21/3 * * * azureuser KEEP=15 $DIR/db_backup.sh
45 21 * * * azureuser $DIR/vm_snapshot.sh
# Safety net: 15 min after every boot
@reboot     azureuser sleep 900 && $DIR/vm_snapshot.sh
EOF
echo "Installed /etc/cron.d/iveco-backup"
