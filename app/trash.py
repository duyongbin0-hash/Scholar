"""Deleted conversations wait here for a few days; then they are removed with all their files."""

import json
import logging
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from . import database as db
from .cli_runners import find_cli_binary

KEEP_DAYS = 3
DAY = 86400
CLI_HOME = Path.home()
log = logging.getLogger("uvicorn.error")


def _age(stamp: str) -> float:
    return time.time() - datetime.fromisoformat(stamp).timestamp()


def _folders(conv_id: str) -> List[Path]:
    return [root / conv_id for root in (db.UPLOADS_DIR, db.WORKSPACES_DIR, db.GENERATED_DIR)]


def listing() -> List[Dict[str, Any]]:
    items = []
    for c in db.list_trashed():
        size = sum(f.stat().st_size for d in _folders(c["id"]) if d.is_dir() for f in d.rglob("*") if f.is_file())
        left = max(0.0, KEEP_DAYS * DAY - _age(c["deleted_at"]))
        items.append({**c, "bytes": size, "hours_left": int(left // 3600)})
    return items


def _codex_sessions(workspace: str) -> List[str]:
    found = []
    for folder in ("sessions", "archived_sessions"):
        for f in (CLI_HOME / ".codex" / folder).rglob("rollout-*.jsonl"):
            try:
                with f.open(encoding="utf-8") as fh:
                    meta = json.loads(fh.readline()).get("payload", {})
            except (OSError, ValueError):
                continue
            if meta.get("cwd") == workspace and re.fullmatch(r"[0-9a-fA-F-]{36}", str(meta.get("id", ""))):
                found.append(meta["id"])
    return found


def _remove_cli_copies(conv_id: str) -> None:
    """Claude Code and Codex keep their own records of every answer, with the text of the files."""
    workspace = str(db.WORKSPACES_DIR / conv_id)
    project = CLI_HOME / ".claude" / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", workspace)
    if project.is_dir():
        for record in project.glob("*.jsonl"):
            for kind in ("file-history", "session-env"):
                shutil.rmtree(CLI_HOME / ".claude" / kind / record.stem, ignore_errors=True)
        shutil.rmtree(project)
    for session in _codex_sessions(workspace):
        codex = find_cli_binary("codex")
        if not codex:
            raise OSError("codex not found")
        done = subprocess.run([codex, "delete", "--force", session], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        if done.returncode:
            raise OSError(f"codex delete: {done.stderr.decode(errors='replace')[-200:]}")
        shutil.rmtree(CLI_HOME / ".codex" / "generated_images" / session, ignore_errors=True)


def purge(conv_id: str) -> None:
    """Delete for good. The database row goes last, so a failed attempt is repeated later."""
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", conv_id):
        raise ValueError(conv_id)
    _remove_cli_copies(conv_id)
    for folder in _folders(conv_id):
        if folder.exists():
            shutil.rmtree(folder)
    db.delete_conversation(conv_id)


def purge_expired() -> int:
    """Conversations past their days in the trash, and blank ones nobody came back to."""
    due = [c["id"] for c in db.list_trashed() if _age(c["deleted_at"]) >= KEEP_DAYS * DAY]
    due += [c["id"] for c in db.list_blank() if _age(c["updated_at"]) >= DAY]
    count = 0
    for conv_id in due:
        try:
            purge(conv_id)
            count += 1
        except Exception:
            log.exception("trash: could not delete %s, trying again later", conv_id)
    return count
