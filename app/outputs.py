"""Files that Claude and Codex produced: list them, and resolve one for download or deletion."""

import os
import re
from pathlib import Path
from typing import Any, Dict, List

from . import database as db

AREAS = {"workspace": lambda: db.WORKSPACES_DIR, "generated": lambda: db.GENERATED_DIR}
_SKIP_DIRS = {"__pycache__", "node_modules", "venv"}
# Generated images are stored as "<8 hex>_<original name>".
_PREFIX = re.compile(r"^[0-9a-f]{8}_")


def _walk(area: str, conv_id: str) -> List[Dict[str, Any]]:
    root = AREAS[area]() / conv_id
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS]
        for name in names:
            path = Path(folder) / name
            if name.startswith(".") or path.is_symlink():
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            found.append(
                {
                    "conversation_id": conv_id,
                    "area": area,
                    "path": rel,
                    "filename": _PREFIX.sub("", rel) if area == "generated" else rel,
                    "size_bytes": st.st_size,
                    "modified_at": st.st_mtime,
                }
            )
    return found


def list_for_conversation(conv_id: str) -> List[Dict[str, Any]]:
    """Newest first. An image copied out of the workspace is listed once."""
    conv_id = Path(conv_id).name
    files = _walk("workspace", conv_id)
    seen = {(Path(f["path"]).name, f["size_bytes"]) for f in files}
    files += [f for f in _walk("generated", conv_id) if (f["filename"], f["size_bytes"]) not in seen]
    return sorted(files, key=lambda f: f["modified_at"], reverse=True)


def list_all() -> List[Dict[str, Any]]:
    files = []
    for area, root in AREAS.items():
        for folder in root().iterdir():
            if folder.is_dir() and not folder.is_symlink():
                files += _walk(area, folder.name)
    return sorted(files, key=lambda f: f["size_bytes"], reverse=True)


def resolve(conv_id: str, area: str, rel: str) -> Path:
    """The file on disk, or FileNotFoundError for anything outside this conversation's folder."""
    if area not in AREAS or not conv_id or Path(conv_id).name != conv_id or conv_id in (".", ".."):
        raise FileNotFoundError(rel)
    root = (AREAS[area]() / conv_id).resolve()
    path = root / rel
    if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
        raise FileNotFoundError(rel)
    return path.resolve()
