#!/bin/bash
# Nightly backup on the office server: database + uploaded files -> Google Drive.
# Run by the erp user's cron through /opt/logika-erp/backup_daily.sh, a symlink
# to this file. See BACKUP_RESTORE.md.
set -e
cd "$(dirname "$(readlink -f "$0")")/.."
FOLDER=16qIO0_ZJlRKti_Jp9RkD-Iioc4ipBjag

./venv/bin/python scripts/backup_db.py --gzip --out-dir backups
rclone copy backups gdrive: --drive-root-folder-id "$FOLDER" --include "*.sql.gz"

# Item photos/PDFs and bill attachments. "copy" never deletes, so a file
# removed in the ERP by mistake can still be found on Drive.
rclone copy app/static/uploads gdrive:uploads --drive-root-folder-id "$FOLDER" --exclude ".gitkeep"

# Everything has reached Drive. The ERP warns admins when this file gets old
# (app/backup_status.py), so it must only be written after both uploads.
date '+%F %T' > backups/last_success.txt

# keep 14 days locally, 60 days on Drive (database files only)
find backups -name "*.sql.gz" -mtime +14 -delete
rclone delete gdrive: --drive-root-folder-id "$FOLDER" --min-age 60d --include "/*.sql.gz"
