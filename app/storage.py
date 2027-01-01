"""Disk usage report and upload guard, so Scholar cannot quietly fill the server."""

import os
import shutil
from pathlib import Path
from typing import Any, Dict, List

from . import database as db
from . import outputs

GB = 1024**3
MAX_UPLOAD_BYTES = int(os.environ.get("SCHOLAR_MAX_UPLOAD_MB", "100")) * 1024 * 1024
# Uploads are refused once they would leave less than this much free space.
MIN_FREE_BYTES = int(float(os.environ.get("SCHOLAR_MIN_FREE_GB", "2")) * GB)
# The page turns amber below this.
WARN_FREE_BYTES = int(float(os.environ.get("SCHOLAR_WARN_FREE_GB", "5")) * GB)


def tree_size(root: Path) -> int:
    total = 0
    stack = [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def free_bytes() -> int:
    return shutil.disk_usage(db.DATA_DIR).free


def level(free: int) -> str:
    if free < MIN_FREE_BYTES:
        return "full"
    return "warn" if free < WARN_FREE_BYTES else "ok"


def _database_size() -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            total += Path(f"{db.DB_PATH}{suffix}").stat().st_size
        except OSError:
            pass
    return total


def report() -> Dict[str, Any]:
    disk = shutil.disk_usage(db.DATA_DIR)
    titles = {c["id"]: c["title"] for c in db.list_conversations()}
    titles.update({c["id"]: f"{c['title']}（回收站）" for c in db.list_trashed()})

    files: List[Dict[str, Any]] = []
    for a in db.list_all_attachments():
        try:
            size = Path(a["stored_path"]).stat().st_size
            missing = False
        except OSError:
            size, missing = 0, True
        files.append(
            {
                "id": a["id"],
                "filename": a["filename"],
                "file_kind": a["file_kind"],
                "size_bytes": size,
                "missing": missing,
                "created_at": a["created_at"],
                "conversation_id": a["conversation_id"],
                "conversation_title": titles.get(a["conversation_id"], ""),
            }
        )
    files.sort(key=lambda f: f["size_bytes"], reverse=True)

    made = [{**f, "conversation_title": titles.get(f["conversation_id"], "")} for f in outputs.list_all()[:300]]

    # The CLIs keep logins, caches and session logs in the service account's home.
    cli = sum(tree_size(Path.home() / name) for name in (".claude", ".codex", ".cache"))
    parts = [
        {"key": "uploads", "label": "上传的文件", "bytes": tree_size(db.UPLOADS_DIR)},
        {"key": "generated", "label": "生成的图片", "bytes": tree_size(db.GENERATED_DIR)},
        {"key": "workspaces", "label": "模型的工作区文件", "bytes": tree_size(db.WORKSPACES_DIR)},
        {"key": "database", "label": "对话数据库", "bytes": _database_size()},
        {"key": "cli", "label": "Claude / Codex 的缓存和日志", "bytes": cli},
    ]
    return {
        "disk": {"total": disk.total, "used": disk.total - disk.free, "free": disk.free, "level": level(disk.free)},
        "scholar": {"total": sum(p["bytes"] for p in parts), "parts": parts},
        "files": files,
        "outputs": made,
        "limits": {"max_upload_bytes": MAX_UPLOAD_BYTES, "min_free_bytes": MIN_FREE_BYTES},
    }
