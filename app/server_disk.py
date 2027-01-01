"""Client for the root helper that measures and cleans the whole server (deploy/scholar_disk.py)."""

import json
import os
import socket
import threading
from typing import Any, Dict, List, Optional

SOCKET_PATH = os.environ.get("SCHOLAR_DISK_SOCKET", "/run/scholar-disk.sock")

_lock = threading.Lock()
_last: Optional[Dict[str, Any]] = None


def _ask(request: Dict[str, Any]) -> Dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(150)
        s.connect(SOCKET_PATH)
        s.sendall(json.dumps(request).encode("ascii") + b"\n")
        with s.makefile("rb") as reply:
            return json.loads(reply.readline())


def scan(refresh: bool = False) -> Dict[str, Any]:
    """A scan reads the whole disk, so keep the last result until a refresh is asked for."""
    global _last
    with _lock:
        if _last is None or refresh:
            res = _ask({"op": "scan"})
            if not res.get("ok"):
                raise OSError(res.get("error", "scan failed"))
            _last = res
        return _last


def set_password(current: str, new: str) -> Dict[str, Any]:
    return _ask({"op": "set_password", "password": current, "new": new})


def delete(ids: List[str], password: str) -> Dict[str, Any]:
    global _last
    res = _ask({"op": "delete", "ids": ids, "password": password})
    with _lock:
        _last = None
    return res
