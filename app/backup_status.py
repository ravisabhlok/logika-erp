"""Warns admins (banner in base.html) when the nightly backup stops reaching
Google Drive. scripts/backup_daily.sh rewrites backups/last_success.txt after
every successful upload; its modified time is the last good backup."""
import os
import time
from datetime import datetime

from app.formatting import IST_OFFSET

STAMP_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backups", "last_success.txt")
MAX_AGE_HOURS = 26  # the job runs daily; allow a little slack


def overdue_since():
    """Time of the last good backup (IST text) if it is too old, else None.
    No file means this machine has no nightly job (a developer PC): no warning."""
    try:
        last = os.path.getmtime(STAMP_FILE)
    except OSError:
        return None
    if time.time() - last <= MAX_AGE_HOURS * 3600:
        return None
    return (datetime.utcfromtimestamp(last) + IST_OFFSET).strftime("%d-%b-%Y %H:%M")
