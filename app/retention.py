"""Delete old files so that the server does not fill up. Conversations and their text stay."""

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from . import database as db
from . import outputs

DEFAULT_DAYS = 60
MAX_DAYS = 3650
DAY = 86400
log = logging.getLogger("uvicorn.error")


def days_setting() -> int:
    """0 means that nothing is deleted automatically."""
    value = db.get_settings().get("file_retention_days", DEFAULT_DAYS)
    return value if valid_days(value) else 0


def valid_days(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_DAYS


def expired(days: int) -> List[Dict[str, Any]]:
    """Files at least this old, in conversations that were not used for as long."""
    if days < 1:
        return []
    limit = time.time() - days * DAY
    old = lambda stamp: datetime.fromisoformat(stamp).timestamp() < limit
    idle = {c["id"] for c in db.list_conversations() if old(c["updated_at"])}
    found = []
    for a in db.list_all_attachments():
        if a["conversation_id"] in idle and old(a["created_at"]):
            path = Path(a["stored_path"])
            found.append({"attachment": a["id"], "path": path, "bytes": path.stat().st_size if path.is_file() else 0})
    for f in outputs.list_all():
        if f["conversation_id"] in idle and f["modified_at"] < limit:
            path = outputs.AREAS[f["area"]]() / f["conversation_id"] / f["path"]
            found.append({"attachment": None, "path": path, "bytes": f["size_bytes"]})
    return found


def status(days: int) -> Dict[str, Any]:
    files = expired(days)
    return {"days": days, "count": len(files), "bytes": sum(f["bytes"] for f in files), "last": db.get_settings().get("last_cleanup")}


def clean(days: int) -> Dict[str, Any]:
    count = size = 0
    for f in expired(days):
        try:
            f["path"].unlink(missing_ok=True)
        except OSError as exc:
            log.warning("cleanup: %s", exc)
            continue
        if f["attachment"]:
            db.delete_attachment(f["attachment"])
        count += 1
        size += f["bytes"]
    if count:
        db.update_settings({"last_cleanup": {"at": db.now_iso(), "count": count, "bytes": size}})
        log.info("cleanup: deleted %d files, %d bytes, older than %d days", count, size, days)
    return {"count": count, "bytes": size}
