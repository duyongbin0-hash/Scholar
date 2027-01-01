"""
Root helper behind Scholar's "整台服务器" storage view.

systemd starts it once per connection on /run/scholar-disk.sock, which only root and
the scholar service can open. One JSON line in, one JSON line out:
    {"op": "scan"}
    {"op": "delete", "ids": ["..."], "password": "..."}
    {"op": "set_password", "password": "<current>", "new": "..."}

The web app and the models it runs share one account, so this helper does not trust
its caller: it never accepts a path, it deletes only items that its own rules list as
cleanable at that moment, and it checks the access password itself.
"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Set

HOME = "/home/admin"
DOWNLOADS = f"{HOME}/下载"
TMP = "/tmp"
APT = "/var/cache/apt/archives"
MIN_LISTED = 5 * 1024**2
MIN_CLEANABLE = 10 * 1024**2
TMP_MIN_AGE = 7 * 86400
# Leftovers of finished releases in the admin home, recognised by name.
LEFTOVER = re.compile(r"\.(tar|tgz|tar\.gz|tar\.xz|zip|7z)$|release-|-stage(-|$)|-backup-", re.I)
CONFIG_DIRS = [
    "/etc/systemd/system", "/etc/nginx", "/etc/cron.d", "/etc/cron.daily", "/etc/crontab",
    "/var/spool/cron", f"{HOME}/.config/systemd", "/usr/local/bin", "/usr/local/sbin",
]


def scan_sizes() -> Dict[str, int]:
    out = subprocess.run(
        ["du", "-xa", "-B1", "--max-depth=5", "-t", str(MIN_LISTED), "-0", "/"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=100,
    ).stdout.decode("utf-8", "replace")
    sizes = {}
    for line in out.split("\0"):
        if "\t" in line:
            size, path = line.split("\t", 1)
            sizes[path] = int(size)
    return sizes


def paths_in_use() -> Set[str]:
    """Every file or folder that a running process has open, runs from or stands in."""
    found = set()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        links = [proc / "cwd", proc / "exe"]
        try:
            links += list((proc / "fd").iterdir())
        except OSError:
            pass
        for link in links:
            try:
                found.add(os.readlink(link))
            except OSError:
                pass
        try:
            found.update(re.findall(r"/\S+$", (proc / "maps").read_text(errors="replace"), re.M))
        except OSError:
            pass
    return found


def configured_text() -> str:
    """All service, cron and web server configuration, to spot folders they rely on."""
    parts = []
    for root in map(Path, CONFIG_DIRS):
        for f in [root] if root.is_file() else root.rglob("*") if root.is_dir() else []:
            try:
                if f.is_file() and f.stat().st_size < 1024**2:
                    parts.append(f.read_text(errors="replace"))
            except OSError:
                pass
    # Links from the sites into these folders count as well.
    links = subprocess.run(
        ["find", "/var/www", "/opt", "/usr/local", "-xdev", "-maxdepth", "6", "-type", "l", "-printf", "%l\n"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
    ).stdout.decode("utf-8", "replace")
    return "\n".join(parts) + "\n" + links


def item_id(path: str) -> str:
    return hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def find_cleanable(sizes: Dict[str, int]) -> List[Dict[str, Any]]:
    now = time.time()
    used, config = paths_in_use(), configured_text()

    def busy(path: str) -> bool:
        inside = path + "/"
        return (
            os.path.ismount(path)
            or any(p == path or p.startswith(inside) for p in used)
            or re.search(re.escape(path) + r"(?![\w.-])", config) is not None
        )

    rules: List[tuple] = [
        (TMP, "临时目录里的旧文件", lambda name, st: now - st.st_mtime > TMP_MIN_AGE and not name.startswith("systemd-private")),
        (HOME, "旧的发布包和备份", lambda name, st: not name.startswith(".") and LEFTOVER.search(name) is not None),
        (DOWNLOADS, "云桌面的下载文件夹", lambda name, st: not name.startswith(".")),
    ]
    items = []
    for parent, kind, wanted in rules:
        try:
            entries = list(os.scandir(parent))
        except OSError:
            continue
        for e in entries:
            size = sizes.get(e.path, 0)
            if size < MIN_CLEANABLE or e.is_symlink():
                continue
            st = e.stat(follow_symlinks=False)
            if wanted(e.name, st) and not busy(e.path):
                items.append({"path": e.path, "kind": kind, "bytes": size, "mtime": int(st.st_mtime)})
    if sizes.get(APT, 0) >= MIN_CLEANABLE:
        items.append({"path": APT, "kind": "软件安装包缓存", "bytes": sizes[APT], "mtime": int(os.stat(APT).st_mtime)})
    for i in items:
        i["id"] = item_id(i["path"])
    return sorted(items, key=lambda i: -i["bytes"])


def scan() -> Dict[str, Any]:
    sizes = scan_sizes()
    disk = shutil.disk_usage("/")
    return {
        "ok": True,
        "scanned_at": int(time.time()),
        "disk": {"total": disk.total, "used": disk.total - disk.free, "free": disk.free},
        "entries": [
            {"path": p, "bytes": b, "dir": os.path.isdir(p) and not os.path.islink(p)}
            for p, b in sorted(sizes.items(), key=lambda x: -x[1])
        ],
        "cleanable": find_cleanable(sizes),
    }


def remove(path: str) -> None:
    if path == APT:
        subprocess.run(["apt-get", "clean"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    elif os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


def delete(ids: List[str], password: str, check: Callable[[str], bool]) -> Dict[str, Any]:
    if not check(password):
        time.sleep(2)
        return {"ok": False, "code": "password", "error": "密码不正确，没有删除任何文件"}
    # Judge every item again now: it may have come into use since the page was loaded.
    current = {i["id"]: i for i in find_cleanable(scan_sizes())}
    before = shutil.disk_usage("/").free
    deleted, failed = [], []
    for wanted in dict.fromkeys(ids):
        item = current.get(wanted)
        if item is None:
            failed.append({"id": wanted, "error": "已不在可清理列表里"})
            continue
        try:
            remove(item["path"])
            deleted.append(item["path"])
            print(f"deleted {item['path']} ({item['bytes']} bytes)", file=sys.stderr)
        except (OSError, subprocess.SubprocessError) as exc:
            failed.append({"id": wanted, "error": f"{item['path']}: {exc}"})
    return {"ok": True, "deleted": deleted, "failed": failed, "freed": max(0, shutil.disk_usage("/").free - before)}


def set_password(current: str, new: str, auth: Any) -> Dict[str, Any]:
    """The password file belongs to root, so the web app cannot change it without the current password."""
    if not auth.verify_password(current, "local"):
        time.sleep(2)
        return {"ok": False, "code": "password", "error": "当前密码不正确"}
    if len(new) < auth.MIN_PASSWORD_LENGTH:
        return {"ok": False, "error": f"新密码至少需要 {auth.MIN_PASSWORD_LENGTH} 位"}
    auth.write_password(new)
    print("access password changed", file=sys.stderr)
    return {"ok": True}


def main() -> None:
    sys.path.insert(0, "/opt/scholar/site")
    from app import auth

    os.nice(10)
    try:
        req = json.loads(sys.stdin.buffer.readline(64 * 1024))
        with open("/run/scholar-disk.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if req.get("op") == "scan":
                res = scan()
            elif req.get("op") == "delete":
                ids = [str(i) for i in req.get("ids", [])]
                res = delete(ids, str(req.get("password", "")), lambda p: auth.verify_password(p, "local"))
            elif req.get("op") == "set_password":
                res = set_password(str(req.get("password", "")), str(req.get("new", "")), auth)
            else:
                res = {"ok": False, "error": "unknown request"}
    except Exception as exc:
        print(f"failed: {exc!r}", file=sys.stderr)
        res = {"ok": False, "error": "服务器没有完成这个操作"}
    sys.stdout.buffer.write((json.dumps(res) + "\n").encode("ascii"))


if __name__ == "__main__":
    main()
