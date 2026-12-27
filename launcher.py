import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Fix pythonw.exe where sys.stdout / sys.stderr are None
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import uvicorn

from app import main as app_main
from app.main import app

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
EDGE_PROFILE_DIR = DATA_DIR / "edge_app_profile"
LOG_FILE = DATA_DIR / "launcher.log"
WINDOW_STATE_FILE = DATA_DIR / "window_state.json"

logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    encoding="utf-8",
)

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

SW_SHOWNORMAL = 1
SW_SHOWMINIMIZED = 2
SW_SHOWMAXIMIZED = 3
SW_RESTORE = 9
SPI_GETWORKAREA = 0x0030
STARTF_USESHOWWINDOW = 0x00000001
CREATE_NEW_PROCESS_GROUP = 0x00000200


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wt.UINT),
        ("flags", wt.UINT),
        ("showCmd", wt.UINT),
        ("ptMinPosition", wt.POINT),
        ("ptMaxPosition", wt.POINT),
        ("rcNormalPosition", wt.RECT),
    ]


# ---------- Win32 Window & Geometry Helpers ----------
def get_work_area() -> Tuple[int, int, int, int]:
    """Return (left, top, width, height) of primary monitor work area (excluding taskbar)."""
    if os.name != "nt":
        return 0, 0, 1440, 900
    rect = wt.RECT()
    ok = ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    if ok and (rect.right - rect.left) >= 640 and (rect.bottom - rect.top) >= 480:
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    return 0, 0, 1440, 900


def get_default_centered_geometry() -> Dict[str, Any]:
    wl, wt_y, ww, wh = get_work_area()
    # Comfortable, focused academic width (not overly wide) centered in work area
    w = min(1160, max(900, int(ww * 0.76)))
    h = min(820, max(640, int(wh * 0.84)))
    left = wl + max(0, (ww - w) // 2)
    top = wt_y + max(0, (wh - h) // 2)
    return {"left": left, "top": top, "width": w, "height": h, "maximized": False}


def load_window_state() -> Dict[str, Any]:
    default = get_default_centered_geometry()
    if not WINDOW_STATE_FILE.is_file():
        return default
    try:
        data = json.loads(WINDOW_STATE_FILE.read_text(encoding="utf-8"))
        w = int(data.get("width", default["width"]))
        h = int(data.get("height", default["height"]))
        left = int(data.get("left", default["left"]))
        top = int(data.get("top", default["top"]))
        maximized = bool(data.get("maximized", False))

        # Clamp to reasonable bounds in case display resolution changed
        wl, wt_y, ww, wh = get_work_area()
        w = max(720, min(w, ww))
        h = max(520, min(h, wh))
        if left < wl - 200 or left > wl + ww - 160:
            left = wl + max(0, (ww - w) // 2)
        if top < wt_y - 40 or top > wt_y + wh - 120:
            top = wt_y + max(0, (wh - h) // 2)

        return {"left": left, "top": top, "width": w, "height": h, "maximized": maximized}
    except Exception:
        return default


def read_window_placement(hwnd: int) -> Optional[Dict[str, Any]]:
    """Read real normal rect & maximized state via GetWindowPlacement (safe even when minimized)."""
    if os.name != "nt":
        return None
    try:
        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
        if not ctypes.windll.user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            return None
        rc = wp.rcNormalPosition
        w = rc.right - rc.left
        h = rc.bottom - rc.top
        if w < 400 or h < 300:
            return None
        # Note: if currently minimized from maximized, WPF_RESTORETOMAXIMIZED (0x2) is set in wp.flags
        is_max = (wp.showCmd == SW_SHOWMAXIMIZED) or (
            wp.showCmd == SW_SHOWMINIMIZED and bool(wp.flags & 0x0002)
        )
        return {
            "left": int(rc.left),
            "top": int(rc.top),
            "width": int(w),
            "height": int(h),
            "maximized": bool(is_max),
        }
    except Exception:
        return None


def save_window_state(state: Dict[str, Any]) -> None:
    try:
        WINDOW_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def find_scholar_windows(target_pid: Optional[int] = None) -> List[int]:
    """Return HWNDs of top-level visible/minimized Scholar app windows."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    found: List[int] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def _cb(hwnd, _lparam):
        ln = user32.GetWindowTextLengthW(hwnd)
        if ln <= 0:
            return True
        buf = ctypes.create_unicode_buffer(ln + 1)
        user32.GetWindowTextW(hwnd, buf, ln + 1)
        title = buf.value.strip()
        if title == "Scholar" or title.startswith("Scholar - ") or "127.0.0.1:18765" in title:
            if target_pid is not None:
                pid = wt.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value != target_pid:
                    return True
            if user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                found.append(int(hwnd))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return found


def apply_window_geometry_and_focus(hwnd: int, geom: Optional[Dict[str, Any]] = None) -> None:
    if os.name != "nt":
        return
    try:
        user32 = ctypes.windll.user32
        if geom:
            if geom.get("maximized"):
                user32.ShowWindow(hwnd, SW_SHOWMAXIMIZED)
            else:
                user32.ShowWindow(hwnd, SW_SHOWNORMAL)
                user32.MoveWindow(hwnd, geom["left"], geom["top"], geom["width"], geom["height"], True)
        else:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOWNORMAL)

        # Reliable foreground focus on Windows
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
    except Exception as exc:
        logging.warning("apply_window_geometry_and_focus failed: %s", exc)


def cleanup_orphan_profile_browsers() -> None:
    """If no visible Scholar window exists, kill any ghost msedge holding our private profile dir."""
    if os.name != "nt":
        return
    if find_scholar_windows():
        return
    try:
        prof_marker = str(EDGE_PROFILE_DIR).lower().replace("'", "''")
        ps = (
            "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
            f"Where-Object {{ $_.CommandLine -and $_.CommandLine.ToLower().Contains('{prof_marker}') }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        )
    except Exception as exc:
        logging.warning("cleanup_orphan_profile_browsers error: %s", exc)


# ---------- Server Helpers ----------
def is_server_alive(port: int) -> bool:
    try:
        with _DIRECT_OPENER.open(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def find_free_port(preferred: int = 18765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_server(url: str, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with _DIRECT_OPENER.open(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def find_browser_exe() -> Optional[Path]:
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def launch_standalone_window(url: str) -> Optional[subprocess.Popen]:
    exe = find_browser_exe()
    if not exe:
        return None
    EDGE_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    geom = load_window_state()

    cmd = [
        str(exe),
        f"--app={url}",
        f"--user-data-dir={EDGE_PROFILE_DIR}",
        f"--window-position={geom['left']},{geom['top']}",
        f"--window-size={geom['width']},{geom['height']}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-mode",
    ]
    if geom.get("maximized"):
        cmd.append("--start-maximized")
    logging.info("Launching standalone window with geom=%s", geom)

    si = subprocess.STARTUPINFO()
    si.dwFlags |= STARTF_USESHOWWINDOW
    si.wShowWindow = SW_SHOWMAXIMIZED if geom.get("maximized") else SW_SHOWNORMAL

    proc = subprocess.Popen(
        cmd,
        startupinfo=si,
        creationflags=CREATE_NEW_PROCESS_GROUP,
    )

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        wins = find_scholar_windows()
        if wins:
            apply_window_geometry_and_focus(wins[0], geom)
            logging.info("Positioned & focused Scholar window hwnd=%s geom=%s", wins[0], geom)
            break
        time.sleep(0.25)

    return proc


def main() -> None:
    # 1. If Scholar server is already running: wake existing window or open using saved/centered geometry
    if is_server_alive(18765):
        try:
            _DIRECT_OPENER.open("http://127.0.0.1:18765/api/ping", timeout=1.0).close()
        except Exception:
            pass
        existing = find_scholar_windows()
        if existing:
            logging.info("Waking existing Scholar window hwnd=%s", existing[0])
            apply_window_geometry_and_focus(existing[0], None)
            return
        logging.info("Server alive at 18765 with no visible window; launching window")
        cleanup_orphan_profile_browsers()
        launch_standalone_window("http://127.0.0.1:18765")
        return

    # 2. Fresh launch
    cleanup_orphan_profile_browsers()

    port = find_free_port(18765)
    url = f"http://127.0.0.1:{port}"
    logging.info("Starting Scholar server at %s", url)

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, access_log=False)
    server = uvicorn.Server(config)

    def _run_server():
        try:
            server.run()
        except Exception as exc:
            logging.exception("Uvicorn server crashed: %s", exc)

    t = threading.Thread(target=_run_server, daemon=True)
    t.start()

    if not wait_for_server(f"{url}/api/ping"):
        logging.error("Backend failed to start within timeout.")
        sys.exit(1)

    app_main.touch_activity()
    proc = launch_standalone_window(url)
    if proc is not None:
        last_saved: Optional[Dict[str, Any]] = None
        time.sleep(2.5)
        while t.is_alive():
            wins = find_scholar_windows()
            if wins:
                cur = read_window_placement(wins[0])
                if cur and cur != last_saved:
                    save_window_state(cur)
                    last_saved = cur
            else:
                idle_sec = time.monotonic() - app_main.LAST_ACTIVITY_TS
                if idle_sec > 60.0:
                    logging.info("No Scholar windows and idle %.1fs, shutting down server.", idle_sec)
                    break
            time.sleep(1.5)
        server.should_exit = True
    else:
        import webbrowser

        webbrowser.open(url)
        try:
            while t.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.should_exit = True


if __name__ == "__main__":
    main()
