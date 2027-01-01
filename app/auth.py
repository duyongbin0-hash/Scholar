"""
Password gate for the cloud version of Scholar.

The password is never stored: only a salted scrypt hash, in SCHOLAR_AUTH_FILE.
Without that file every request is refused (fail closed).

Set or change the password (prompts on the terminal, nothing is echoed):
    python -m app.auth
"""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

AUTH_FILE = Path(os.environ.get("SCHOLAR_AUTH_FILE", "/etc/scholar/auth.json"))
BASE_PATH = "/" + os.environ.get("SCHOLAR_BASE_PATH", "/scholar/").strip("/") + "/"
BASE_PATH = BASE_PATH.replace("//", "/")
COOKIE_NAME = "scholar_session"
SESSION_SECONDS = 30 * 86400
MIN_PASSWORD_LENGTH = 12

_SCRYPT = {"n": 2**14, "r": 8, "p": 1}
_WINDOW_SECONDS = 600
_MAX_FAILS_PER_IP = 8
_MAX_FAILS_TOTAL = 60

_lock = threading.Lock()
_fails: Dict[str, List[float]] = {}
_cache: Dict[str, Any] = {"mtime": None, "data": None}


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, **_SCRYPT)


def _load() -> Optional[Dict[str, str]]:
    try:
        mtime = AUTH_FILE.stat().st_mtime_ns
        if _cache["mtime"] != mtime:
            _cache["data"] = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
            _cache["mtime"] = mtime
        return _cache["data"]
    except (OSError, ValueError):
        return None


def is_configured() -> bool:
    return _load() is not None


def _recent(ip: str, now: float) -> List[float]:
    kept = [t for t in _fails.get(ip, []) if now - t < _WINDOW_SECONDS]
    if kept:
        _fails[ip] = kept
    else:
        _fails.pop(ip, None)
    return kept


def is_rate_limited(ip: str) -> bool:
    now = time.monotonic()
    with _lock:
        for key in list(_fails):
            _recent(key, now)
        total = sum(len(v) for v in _fails.values())
        return len(_fails.get(ip, [])) >= _MAX_FAILS_PER_IP or total >= _MAX_FAILS_TOTAL


def verify_password(password: str, ip: str) -> bool:
    data = _load()
    if not data:
        return False
    ok = hmac.compare_digest(_hash(password, bytes.fromhex(data["salt"])), bytes.fromhex(data["hash"]))
    with _lock:
        if ok:
            _fails.pop(ip, None)
        else:
            _fails.setdefault(ip, []).append(time.monotonic())
    return ok


def _sign(body: str, data: Dict[str, str]) -> str:
    # The hash is part of the key, so changing the password ends every session.
    key = bytes.fromhex(data["secret"]) + bytes.fromhex(data["hash"])
    return hmac.new(key, body.encode("ascii"), hashlib.sha256).hexdigest()


def make_session() -> str:
    data = _load()
    if not data:
        raise RuntimeError("password not configured")
    raw = json.dumps({"e": int(time.time()) + SESSION_SECONDS, "r": secrets.token_hex(8)}).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).decode("ascii")
    return f"{body}.{_sign(body, data)}"


def is_valid_session(token: str) -> bool:
    data = _load()
    if not data or "." not in (token or ""):
        return False
    body, sig = token.rsplit(".", 1)
    try:
        if not hmac.compare_digest(sig, _sign(body, data)):
            return False
        return int(json.loads(base64.urlsafe_b64decode(body.encode("ascii")))["e"]) > time.time()
    except (ValueError, KeyError, TypeError, UnicodeEncodeError):
        return False


def write_password(password: str, path: Path = AUTH_FILE) -> None:
    salt = secrets.token_bytes(16)
    payload = {"salt": salt.hex(), "hash": _hash(password, salt).hex(), "secret": secrets.token_hex(32)}
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    if os.name != "nt":
        # Keep the directory's group (scholar) so the service can read the file.
        os.chown(tmp, 0, path.parent.stat().st_gid)
        os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def main() -> int:
    print(f"设置 Scholar 访问密码（至少 {MIN_PASSWORD_LENGTH} 位，输入时不显示）")
    first = getpass.getpass("新密码: ")
    if len(first) < MIN_PASSWORD_LENGTH:
        print(f"密码太短，至少需要 {MIN_PASSWORD_LENGTH} 位。没有做任何修改。")
        return 1
    if first != getpass.getpass("再输入一次: "):
        print("两次输入不一致。没有做任何修改。")
        return 1
    write_password(first)
    print("密码已设置，所有设备需要重新登录。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
