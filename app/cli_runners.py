import asyncio
import json
import os
import shutil
import socket
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from .database import GENERATED_DIR, UPLOADS_DIR, WORKSPACES_DIR
from .vpn_guard import apply_proxy_env, assert_vpn_safe, check_vpn_status

CODEX_GENERATED_DIR = Path.home() / ".codex" / "generated_images"
GEN_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}


def get_conv_workspace_dir(conv_id: str) -> Path:
    """Return a persistent per-conversation shared workspace dir for Claude & Codex scripts/data."""
    safe_id = Path(conv_id).name if conv_id else "misc"
    ws = WORKSPACES_DIR / safe_id
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def _collect_and_persist_generated_images(
    conv_id: str,
    work_dir: Optional[Path],
    thread_id: Optional[str] = None,
    since_epoch: float = 0.0,
) -> List[Dict[str, Any]]:
    """Collect images created during THIS turn by Codex (~/.codex/generated_images/<thread_id>/) or inside work_dir."""
    candidates: List[Path] = []
    if thread_id:
        gdir = CODEX_GENERATED_DIR / thread_id
        if gdir.is_dir():
            for f in sorted(gdir.rglob("*")):
                if f.is_file() and f.suffix.lower() in GEN_IMAGE_EXTS:
                    candidates.append(f)
    if work_dir and work_dir.is_dir():
        for f in sorted(work_dir.rglob("*")):
            if f.is_file() and f.suffix.lower() in GEN_IMAGE_EXTS:
                try:
                    if since_epoch > 0 and f.stat().st_mtime < since_epoch - 1.0:
                        continue
                except OSError:
                    continue
                candidates.append(f)

    if not candidates:
        return []

    dest_dir = GENERATED_DIR / (conv_id or "misc")
    dest_dir.mkdir(parents=True, exist_ok=True)
    saved: List[Dict[str, Any]] = []
    seen = set()
    for src in candidates[:6]:
        rp = src.resolve()
        if rp in seen:
            continue
        seen.add(rp)
        try:
            if src.stat().st_size == 0 or src.stat().st_size > 100 * 1024 * 1024:
                continue
            safe_name = f"{uuid.uuid4().hex[:8]}_{src.name}"
            dest = dest_dir / safe_name
            shutil.copy2(src, dest)
            saved.append(
                {
                    "filename": src.name,
                    "stored_name": safe_name,
                    "url": f"api/generated/{conv_id or 'misc'}/{safe_name}",
                }
            )
        except Exception:
            continue
    return saved

# Track active running subprocesses per stream_id so users can cancel mid-generation
ACTIVE_PROCS: Dict[str, List[asyncio.subprocess.Process]] = {}

_NETWORK_ERR_KEYWORDS = (
    "os error 11001",
    "不知道这样的主机",
    "getaddrinfo",
    "name or service not known",
    "nodename nor servname",
    "stream disconnected",
    "reconnecting",
    "connection reset",
    "connection refused",
    "connection aborted",
    "connection closed",
    "broken pipe",
    "unexpected eof",
    "timed out",
    "timeout",
    "network is unreachable",
    "host is unreachable",
    "no route to host",
    "econnreset",
    "etimedout",
    "enotfound",
    "eai_again",
    "fetch failed",
    "socket hang up",
    "failed to connect",
    "unable to connect",
    "dns",
    "502 bad gateway",
    "503 service unavailable",
    "504 gateway",
    "remote host closed",
    "proxy error",
)

_AUTH_ERR_KEYWORDS = (
    "not logged in",
    "unauthorized",
    "invalid api key",
    "authentication_error",
    "oauth",
    "please run `claude",
    "codex login",
)


def _is_transient_reconnect_notice(msg: str) -> bool:
    low = (msg or "").lower()
    return "reconnecting" in low and ("1/" in low or "2/" in low or "3/" in low or "4/" in low or "..." in low)


def _is_network_error(msg: str) -> bool:
    low = (msg or "").lower()
    if not low:
        return False
    if any(a in low for a in _AUTH_ERR_KEYWORDS):
        return False
    return any(k in low for k in _NETWORK_ERR_KEYWORDS)


def _probe_egress_reachable(provider: str, settings: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Check if VPN is safe AND the provider API host is reachable via DNS/TCP.
    Never sends any external packet when VPN kill switch is enabled and VPN is down.
    """
    vpn = check_vpn_status(settings)
    if vpn["enabled"] and not vpn["safe"]:
        return False, "⏸ 断网 / VPN 已断开，已暂停等待 VPN 恢复"

    proxy_url = (settings.get("proxy_url") or "").strip()
    if proxy_url:
        try:
            parsed = urlparse(proxy_url)
            host = parsed.hostname or "127.0.0.1"
            port = parsed.port or 7890
            with socket.create_connection((host, port), timeout=3.0):
                return True, ""
        except Exception:
            return False, "⏸ 本地代理暂不可达，已暂停等待恢复"

    target_host = "api.anthropic.com" if provider == "claude" else "api.openai.com"
    try:
        with socket.create_connection((target_host, 443), timeout=3.5):
            return True, ""
    except Exception:
        return False, "⏸ 网络已断开，已暂停等待通网后自动续跑"


async def _wait_for_network_recovery(
    provider: str,
    settings: Dict[str, Any],
    max_wait_sec: float = 7200.0,
) -> AsyncGenerator[Dict[str, Any], None]:
    """Pause cleanly while network/VPN is down, yielding live status updates until restored."""
    pause_t0 = time.monotonic()
    while True:
        ok, reason = await asyncio.to_thread(_probe_egress_reachable, provider, settings)
        if ok:
            yield {"type": "status", "provider": provider, "text": "🌐 网络已恢复，正在自动断点续跑"}
            return
        waited = int(time.monotonic() - pause_t0)
        if waited >= max_wait_sec:
            yield {"type": "error", "provider": provider, "error": "断网等待超时（超过 2 小时），已停止自动续跑。"}
            return
        yield {"type": "status", "provider": provider, "text": f"{reason} ({waited}s)"}
        await asyncio.sleep(4.0)


async def _iter_stdout_lines(stream: asyncio.StreamReader) -> AsyncGenerator[bytes, None]:
    """Read newline-delimited stdout lines of arbitrary length without asyncio's 64 KiB readline() limit."""
    buf = bytearray()
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            if buf:
                yield bytes(buf)
            break
        buf.extend(chunk)
        while True:
            nl = buf.find(b"\n")
            if nl == -1:
                break
            line = bytes(buf[:nl])
            del buf[: nl + 1]
            yield line


def _refresh_windows_path() -> str:
    """Include WinGet Links and user-level PATH entries even if started from an older shell."""
    parts = [os.environ.get("PATH", "")]
    if os.name != "nt":
        return parts[0]
    local_app = os.environ.get("LOCALAPPDATA", "")
    user_profile = os.environ.get("USERPROFILE", "")
    extra_dirs = [
        os.path.join(local_app, "Microsoft", "WinGet", "Links"),
        os.path.join(local_app, "Microsoft", "WindowsApps"),
        os.path.join(user_profile, ".local", "bin"),
        os.path.join(os.environ.get("APPDATA", ""), "npm"),
    ]
    # Also scan WinGet Packages for Anthropic.ClaudeCode and OpenAI.Codex
    winget_pkgs = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
    if winget_pkgs.exists():
        for pattern in ("Anthropic.ClaudeCode*", "OpenAI.Codex*"):
            for d in winget_pkgs.glob(pattern):
                extra_dirs.append(str(d))
    for d in extra_dirs:
        if d and os.path.isdir(d) and d not in parts[0]:
            parts.append(d)
    return os.pathsep.join(parts)


def find_cli_binary(name: str, custom_path: str = "") -> Optional[str]:
    if custom_path and Path(custom_path).is_file():
        return custom_path
    search_path = _refresh_windows_path()
    found = shutil.which(name, path=search_path)
    if found:
        return found
    if os.name != "nt":
        return None
    # Fallback search inside WinGet Packages (prefer top-level package binaries)
    local_app = os.environ.get("LOCALAPPDATA", "")
    winget_pkgs = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
    if winget_pkgs.exists():
        pat = "Anthropic.ClaudeCode*" if name == "claude" else "OpenAI.Codex*"
        skip_words = ("runner", "sandbox", "helper", "askpass", "proxy", "voice", "host")
        for pkg in winget_pkgs.glob(pat):
            candidates = []
            for exe in list(pkg.glob(f"{name}*.exe")) + list(pkg.rglob(f"{name}*.exe")):
                lname = exe.name.lower()
                if any(skip in lname for skip in skip_words):
                    continue
                if exe not in candidates:
                    candidates.append(exe)
            if candidates:
                # Prefer direct children of package root, then shorter name
                candidates.sort(key=lambda p: (len(p.relative_to(pkg).parts), len(p.name)))
                return str(candidates[0])
    return None


async def check_cli_status(settings: Dict[str, Any]) -> Dict[str, Any]:
    async def _run_quick(exe: str, args: List[str], timeout: float = 6.0) -> Tuple[int, str]:
        env = os.environ.copy()
        env["PATH"] = _refresh_windows_path()
        proc = await asyncio.create_subprocess_exec(
            exe,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        txt = ((out or b"") + b"\n" + (err or b"")).decode("utf-8", errors="replace").strip()
        return proc.returncode or 0, txt

    async def _probe_claude(custom_path: str) -> Dict[str, Any]:
        exe = find_cli_binary("claude", custom_path)
        if not exe:
            return {"installed": False, "logged_in": False, "path": "", "version": "", "hint": "未安装 claude CLI"}
        try:
            _, ver_txt = await _run_quick(exe, ["--version"])
            ver = ver_txt.splitlines()[0] if ver_txt else ""
            _, auth_txt = await _run_quick(exe, ["auth", "status"])
            logged_in = False
            auth_method = ""
            try:
                # Extract JSON object from stdout
                jstart = auth_txt.find("{")
                jend = auth_txt.rfind("}")
                if jstart != -1 and jend != -1:
                    auth_obj = json.loads(auth_txt[jstart : jend + 1])
                    logged_in = bool(auth_obj.get("loggedIn"))
                    auth_method = str(auth_obj.get("authMethod") or "")
            except Exception:
                logged_in = '"loggedIn": true' in auth_txt
            return {
                "installed": True,
                "logged_in": logged_in,
                "path": exe,
                "version": ver,
                "hint": f"已登录 ({auth_method or 'Claude 会员'})" if logged_in else "未登录（点击登录）",
            }
        except Exception as exc:
            return {"installed": True, "logged_in": False, "path": exe, "version": "", "hint": f"检测异常: {exc}"}

    async def _probe_codex(custom_path: str) -> Dict[str, Any]:
        exe = find_cli_binary("codex", custom_path)
        if not exe:
            return {"installed": False, "logged_in": False, "path": "", "version": "", "hint": "未安装 codex CLI"}
        try:
            _, ver_txt = await _run_quick(exe, ["--version"])
            ver = ver_txt.splitlines()[0] if ver_txt else ""
            _, login_txt = await _run_quick(exe, ["login", "status"])
            low = login_txt.lower()
            logged_in = "logged in" in low and "not logged in" not in low
            hint = login_txt.splitlines()[0] if login_txt else ("已登录" if logged_in else "未登录")
            if "chatgpt" in hint.lower():
                hint = "ChatGPT 会员已登录"
            return {
                "installed": True,
                "logged_in": logged_in,
                "path": exe,
                "version": ver,
                "hint": hint,
            }
        except Exception as exc:
            return {"installed": True, "logged_in": False, "path": exe, "version": "", "hint": f"检测异常: {exc}"}

    claude_info, codex_info = await asyncio.gather(
        _probe_claude(settings.get("claude_cli_path", "")),
        _probe_codex(settings.get("codex_cli_path", "")),
    )
    return {"claude": claude_info, "codex": codex_info}


def discover_local_models() -> Dict[str, Any]:
    """
    Read the user's actual available Claude & Codex models and real context windows
    directly from ~/.claude/settings.json, ~/.codex/config.toml, and ~/.codex/models_cache.json.
    """
    home = Path.home()

    # --- 1. Claude models (prefer live ~/.claude/cache/model-catalog/*.json, fallback settings.json) ---
    claude_models: List[Dict[str, Any]] = []
    claude_seen = set()
    claude_default = ""
    claude_settings_path = home / ".claude" / "settings.json"
    if claude_settings_path.is_file():
        try:
            data = json.loads(claude_settings_path.read_text(encoding="utf-8"))
            if isinstance(data.get("model"), str):
                claude_default = data["model"]
        except Exception:
            pass

    cat_dir = home / ".claude" / "cache" / "model-catalog"
    if cat_dir.is_dir():
        for cf in sorted(cat_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                cd = json.loads(cf.read_text(encoding="utf-8"))
                items = cd.get("catalog", {}).get("config", {}).get("models", [])
                for m in items:
                    if not isinstance(m, dict):
                        continue
                    mid = m.get("id")
                    if not mid or mid in claude_seen:
                        continue
                    claude_seen.add(mid)
                    rt = m.get("runtime") or {}
                    ctx = int(rt.get("max_input_tokens") or 1000000)
                    label = m.get("name") or mid
                    efforts = rt.get("effort_levels") or ["low", "medium", "high", "xhigh", "max"]
                    def_eff = rt.get("default_effort") or "medium"
                    claude_models.append({
                        "id": mid,
                        "label": label,
                        "context_window": ctx,
                        "effort_levels": efforts,
                        "default_effort": def_eff,
                    })
                if claude_models:
                    break
            except Exception:
                continue

    if not claude_models and claude_settings_path.is_file():
        try:
            data = json.loads(claude_settings_path.read_text(encoding="utf-8"))
            ms = data.get("modelSettings")
            if isinstance(ms, dict):
                for mid, cfg in ms.items():
                    if mid in claude_seen:
                        continue
                    claude_seen.add(mid)
                    ctx = 200000
                    if isinstance(cfg, dict):
                        ctx = int(cfg.get("autoCompactWindow") or cfg.get("contextWindow") or 200000)
                    claude_models.append({"id": mid, "label": mid, "context_window": ctx})
        except Exception:
            pass

    if not claude_models:
        claude_models = [
            {"id": "opus", "label": "Opus (最新)", "context_window": 1000000},
            {"id": "sonnet", "label": "Sonnet (最新)", "context_window": 1000000},
            {"id": "haiku", "label": "Haiku (快速)", "context_window": 200000},
        ]

    # --- 2. Codex models ---
    codex_models: List[Dict[str, Any]] = []
    codex_default = ""
    codex_default_effort = ""
    codex_cfg_path = home / ".codex" / "config.toml"
    if codex_cfg_path.is_file():
        try:
            for line in codex_cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if s.startswith("model") and "=" in s and not s.startswith("model_"):
                    val = s.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        codex_default = val
                elif s.startswith("model_reasoning_effort") and "=" in s:
                    val = s.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        codex_default_effort = val
        except Exception:
            pass

    codex_cache_path = home / ".codex" / "models_cache.json"
    if codex_cache_path.is_file():
        try:
            raw = json.loads(codex_cache_path.read_text(encoding="utf-8"))
            items = raw.get("models") if isinstance(raw, dict) else raw
            if isinstance(items, list):
                seen = set()
                for m in items:
                    if not isinstance(m, dict):
                        continue
                    slug = m.get("slug") or m.get("id")
                    if not slug or slug in seen or slug == "codex-auto-review":
                        continue
                    vis = str(m.get("visibility") or "list").lower()
                    if vis == "hide" and slug != codex_default:
                        continue
                    seen.add(slug)
                    ctx = int(m.get("context_window") or m.get("max_context_tokens") or 272000)
                    disp = m.get("display_name") or slug
                    sup = m.get("supported_reasoning_levels") or []
                    efforts = [x.get("effort") for x in sup if isinstance(x, dict) and x.get("effort")]
                    if not efforts:
                        efforts = ["low", "medium", "high", "xhigh", "max"]
                    def_eff = codex_default_effort or m.get("default_reasoning_level") or "high"
                    codex_models.append({
                        "id": slug,
                        "label": disp,
                        "context_window": ctx,
                        "effort_levels": efforts,
                        "default_effort": def_eff,
                    })
        except Exception:
            pass

    if codex_default and not any(m["id"] == codex_default for m in codex_models):
        codex_models.insert(0, {
            "id": codex_default,
            "label": codex_default,
            "context_window": 272000,
            "effort_levels": ["low", "medium", "high", "xhigh", "max"],
            "default_effort": codex_default_effort or "high",
        })

    if not codex_models:
        codex_models = [{
            "id": "default",
            "label": "Codex",
            "context_window": 272000,
            "effort_levels": ["low", "medium", "high", "xhigh", "max"],
            "default_effort": codex_default_effort or "high",
        }]

    return {
        "claude": {"default": claude_default, "default_effort": "medium", "models": claude_models},
        "codex": {"default": codex_default, "default_effort": codex_default_effort or "high", "models": codex_models},
    }


def register_proc(stream_id: str, proc: asyncio.subprocess.Process) -> None:
    ACTIVE_PROCS.setdefault(stream_id, []).append(proc)


def unregister_proc(stream_id: str, proc: asyncio.subprocess.Process) -> None:
    lst = ACTIVE_PROCS.get(stream_id)
    if lst and proc in lst:
        lst.remove(proc)
    if lst == []:
        ACTIVE_PROCS.pop(stream_id, None)


def cancel_stream(stream_id: str) -> int:
    procs = ACTIVE_PROCS.pop(stream_id, [])
    killed = 0
    for p in procs:
        if p.returncode is None:
            try:
                p.kill()
                killed += 1
            except Exception:
                pass
    return killed


async def run_claude_stream(
    prompt: str,
    model: str,
    settings: Dict[str, Any],
    stream_id: str,
    image_paths: Optional[List[str]] = None,
    effort: str = "default",
    web_search: bool = True,
    conv_id: str = "",
) -> AsyncGenerator[Dict[str, Any], None]:
    try:
        assert_vpn_safe(settings)
    except PermissionError as exc:
        yield {"type": "error", "provider": "claude", "error": str(exc)}
        return

    exe = find_cli_binary("claude", settings.get("claude_cli_path", ""))
    if not exe:
        yield {
            "type": "error",
            "provider": "claude",
            "error": "未找到云端 claude CLI。请先安装 Claude Code CLI 或在设置中指定路径。",
        }
        return

    # Unlock all academic tools in isolated per-request temp dir:
    # alphaXiv, SciSpace, PubMed, bioRxiv, ChEMBL, Clinical Trials, WebSearch, WebFetch,
    # ToolSearch, Task (web-fetch/deep-research), Skill, Read, and sandboxed Python numerical/plotting.
    disallowed = ["CronCreate", "CronDelete", "CronList", "RemoteTrigger", "SavePlugin", "ScheduleWakeup"]
    if not web_search:
        disallowed.extend([
            "WebSearch",
            "WebFetch",
            "mcp__claude_ai_alphaXiv",
            "mcp__claude_ai_SciSpace",
            "mcp__claude_ai_PubMed",
            "mcp__claude_ai_bioRxiv",
            "mcp__claude_ai_ChEMBL",
            "mcp__claude_ai_Clinical_Trials",
            "mcp__claude_ai_OpenAlex",
        ])

    cmd = [
        exe,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--permission-mode",
        "bypassPermissions",
        "--add-dir",
        str(UPLOADS_DIR),
        "--disallowedTools",
        ",".join(disallowed),
    ]
    if model and model != "default":
        cmd.extend(["--model", model])
    if effort and effort != "default":
        cmd.extend(["--effort", effort])

    env = os.environ.copy()
    env["PATH"] = _refresh_windows_path()
    env["PYTHONIOENCODING"] = "utf-8"
    apply_proxy_env(env, settings)

    work_dir = get_conv_workspace_dir(conv_id)
    turn_start_epoch = time.time()
    t0 = time.monotonic()
    creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW

    full_text = ""
    thinking_text = ""
    detected_model = model if model != "default" else "claude"
    usage_info: Dict[str, int] = {}
    claude_session_id: Optional[str] = None
    max_resume_attempts = 12

    for attempt in range(max_resume_attempts + 1):
        run_cmd = list(cmd)
        run_prompt = prompt
        if attempt > 0 and claude_session_id:
            run_cmd.extend(["--resume", claude_session_id])
            run_prompt = (
                "刚才因网络短暂中断暂停，现在网络已恢复。"
                "请直接接着刚才中断前的进度继续完成推导与回答（工作区中已保存的脚本与文件均在），无需重复已输出的内容。"
            )
            if full_text and not full_text.endswith("\n"):
                full_text += "\n\n"
                yield {"type": "delta", "provider": "claude", "text": "\n\n"}

        proc = await asyncio.create_subprocess_exec(
            *run_cmd,
            cwd=str(work_dir),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            limit=16 * 1024 * 1024,
            creationflags=creationflags,
        )
        register_proc(stream_id, proc)

        attempt_text = ""
        attempt_error = ""

        try:
            assert proc.stdin is not None
            proc.stdin.write(run_prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()

            assert proc.stdout is not None
            async for raw_line in _iter_stdout_lines(proc.stdout):
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue

                sid = evt.get("session_id")
                if isinstance(sid, str) and sid.strip():
                    claude_session_id = sid.strip()

                etype = evt.get("type", "")
                if etype == "stream_event":
                    inner = evt.get("event", {})
                    itype = inner.get("type", "")
                    if itype == "message_start":
                        m = inner.get("message", {}).get("model")
                        if m:
                            detected_model = m
                    elif itype == "content_block_start":
                        cb = inner.get("content_block") or {}
                        cb_type = cb.get("type", "")
                        if cb_type == "thinking":
                            yield {"type": "status", "provider": "claude", "text": "正在深度思考"}
                        elif cb_type == "tool_use":
                            tname = str(cb.get("name") or "")
                            low = tname.lower()
                            if "alphaxiv" in low:
                                yield {"type": "status", "provider": "claude", "text": "正在查阅 alphaXiv 论文"}
                            elif "scispace" in low:
                                yield {"type": "status", "provider": "claude", "text": "正在检索 SciSpace 文献"}
                            elif "pubmed" in low or "biorxiv" in low or "chembl" in low or "openalex" in low:
                                yield {"type": "status", "provider": "claude", "text": f"正在检索学术库 ({tname.split('__')[1] if '__' in tname else tname})"}
                            elif "web" in low or "search" in low or tname.startswith("mcp__"):
                                yield {"type": "status", "provider": "claude", "text": "正在联网检索"}
                            elif tname in ("Bash", "PowerShell", "Write", "Edit"):
                                yield {"type": "status", "provider": "claude", "text": "正在数值计算 / 绘图"}
                            elif tname:
                                yield {"type": "status", "provider": "claude", "text": f"正在调用 {tname}"}
                    elif itype == "content_block_delta":
                        delta = inner.get("delta", {})
                        dtype = delta.get("type", "")
                        if dtype == "text_delta":
                            chunk = delta.get("text", "")
                            if chunk:
                                attempt_text += chunk
                                full_text += chunk
                                yield {"type": "delta", "provider": "claude", "text": chunk}
                        elif dtype == "thinking_delta":
                            tchunk = delta.get("thinking", "")
                            if tchunk:
                                thinking_text += tchunk
                                yield {"type": "thinking", "provider": "claude", "text": tchunk}

                elif etype == "assistant":
                    msg_obj = evt.get("message", {})
                    if msg_obj.get("model"):
                        detected_model = msg_obj["model"]
                    if not attempt_text:
                        for blk in msg_obj.get("content", []):
                            if blk.get("type") == "text" and blk.get("text"):
                                attempt_text += blk["text"]
                                full_text += blk["text"]
                                yield {"type": "delta", "provider": "claude", "text": blk["text"]}

                elif etype == "result":
                    raw_u = evt.get("usage") or {}
                    if isinstance(raw_u, dict) and raw_u:
                        in_tok = int(raw_u.get("input_tokens", 0) or 0)
                        cache_read = int(raw_u.get("cache_read_input_tokens", 0) or 0)
                        cache_create = int(raw_u.get("cache_creation_input_tokens", 0) or 0)
                        out_tok = int(raw_u.get("output_tokens", 0) or 0)
                        out_det = raw_u.get("output_tokens_details") or {}
                        reason_tok = int(out_det.get("reasoning_tokens", 0) or 0)
                        total_in = in_tok + cache_read + cache_create
                        usage_info = {
                            "inputTokens": int(usage_info.get("inputTokens", 0)) + total_in,
                            "cachedInputTokens": int(usage_info.get("cachedInputTokens", 0)) + cache_read,
                            "outputTokens": int(usage_info.get("outputTokens", 0)) + out_tok,
                            "reasoningTokens": int(usage_info.get("reasoningTokens", 0)) + reason_tok,
                            "totalTokens": int(usage_info.get("totalTokens", 0)) + total_in + out_tok,
                        }
                    if evt.get("is_error"):
                        attempt_error = str(evt.get("result") or "Claude CLI 返回错误")
                        break
                    if not attempt_text and evt.get("result"):
                        attempt_text = str(evt["result"])
                        full_text += attempt_text
                        yield {"type": "delta", "provider": "claude", "text": attempt_text}

            await proc.wait()
            stderr_txt = ""
            if proc.stderr:
                stderr_txt = (await proc.stderr.read()).decode("utf-8", errors="replace").strip()

            err_combined = attempt_error or (stderr_txt if proc.returncode != 0 else "")
            if err_combined and (attempt_error or not attempt_text):
                if _is_network_error(err_combined) and attempt < max_resume_attempts:
                    # Pause cleanly until VPN & internet return, then auto-resume!
                    timed_out = False
                    async for wait_evt in _wait_for_network_recovery("claude", settings):
                        if wait_evt.get("type") == "error":
                            timed_out = True
                            yield wait_evt
                            return
                        yield wait_evt
                    if not timed_out:
                        continue

                hint = err_combined or f"Claude CLI 退出码 {proc.returncode}"
                if "login" in hint.lower() or "auth" in hint.lower() or "sign in" in hint.lower():
                    hint = f"Claude CLI 尚未登录，请先在终端运行 `claude` 完成订阅登录后重试。\n详情: {hint}"
                yield {"type": "error", "provider": "claude", "error": hint}
                return

            # Success!
            gen_imgs = _collect_and_persist_generated_images(conv_id, work_dir, None, since_epoch=turn_start_epoch)
            label_model = f"{detected_model} ({effort})" if (effort and effort != "default") else detected_model
            yield {
                "type": "done",
                "provider": "claude",
                "model_name": label_model,
                "content": full_text,
                "thinking": thinking_text,
                "usage": usage_info,
                "generated_images": gen_imgs,
                "duration_ms": int((time.monotonic() - t0) * 1000),
            }
            return
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            unregister_proc(stream_id, proc)


async def run_codex_stream(
    prompt: str,
    model: str,
    settings: Dict[str, Any],
    stream_id: str,
    image_paths: Optional[List[str]] = None,
    effort: str = "default",
    web_search: bool = True,
    conv_id: str = "",
) -> AsyncGenerator[Dict[str, Any], None]:
    try:
        assert_vpn_safe(settings)
    except PermissionError as exc:
        yield {"type": "error", "provider": "codex", "error": str(exc)}
        return

    exe = find_cli_binary("codex", settings.get("codex_cli_path", ""))
    if not exe:
        yield {
            "type": "error",
            "provider": "codex",
            "error": "未找到云端 codex CLI。请先安装 OpenAI Codex CLI 或在设置中指定路径。",
        }
        return

    cmd = [
        exe,
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--dangerously-bypass-approvals-and-sandbox",
        "--add-dir",
        str(UPLOADS_DIR),
        "--read-memories",
        "--web-search",
        "live" if web_search else "disabled",
    ]
    if model and model != "default":
        cmd.extend(["-m", model])
    if effort and effort != "default":
        cmd.extend(["--effort", effort])
    for img in (image_paths or []):
        if Path(img).is_file():
            cmd.extend(["-i", str(img)])
    # '-' tells codex exec to read prompt from stdin
    cmd.append("-")

    env = os.environ.copy()
    env["PATH"] = _refresh_windows_path()
    env["PYTHONIOENCODING"] = "utf-8"
    apply_proxy_env(env, settings)

    work_dir = get_conv_workspace_dir(conv_id)
    turn_start_epoch = time.time()
    t0 = time.monotonic()
    creationflags = 0x08000000 if os.name == "nt" else 0

    full_text = ""
    thinking_text = ""
    detected_model = model if model != "default" else "codex"
    codex_thread_id: Optional[str] = None
    usage_info: Dict[str, int] = {}
    max_resume_attempts = 12

    for attempt in range(max_resume_attempts + 1):
        if attempt > 0 and codex_thread_id:
            run_cmd = [
                exe,
                "exec",
                "resume",
                "--json",
                "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox",
                "--web-search",
                "live" if web_search else "disabled",
            ]
            if model and model != "default":
                run_cmd.extend(["-m", model])
            if effort and effort != "default":
                run_cmd.extend(["--effort", effort])
            run_cmd.extend([codex_thread_id, "-"])
            run_prompt = (
                "刚才因网络短暂中断暂停，现在网络已恢复。"
                "请直接接着刚才中断前的进度继续完成推导与回答（工作区中已保存的脚本与文件均在），无需重复已输出的内容。"
            )
            if full_text and not full_text.endswith("\n"):
                full_text += "\n\n"
                yield {"type": "delta", "provider": "codex", "text": "\n\n"}
        else:
            run_cmd = list(cmd)
            run_prompt = prompt

        proc = await asyncio.create_subprocess_exec(
            *run_cmd,
            cwd=str(work_dir),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            limit=16 * 1024 * 1024,
            creationflags=creationflags,
        )
        register_proc(stream_id, proc)

        attempt_text = ""
        emitted_via_delta = False
        attempt_error = ""
        turn_completed = False

        try:
            assert proc.stdin is not None
            proc.stdin.write(run_prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()

            assert proc.stdout is not None
            async for raw_line in _iter_stdout_lines(proc.stdout):
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue

                etype = evt.get("type", "")
                if etype == "thread.started":
                    tid = str(evt.get("thread_id") or "").strip()
                    if tid:
                        codex_thread_id = tid
                elif etype == "turn.completed":
                    turn_completed = True
                    raw_u = evt.get("usage") or {}
                    if isinstance(raw_u, dict) and raw_u:
                        in_tok = int(raw_u.get("input_tokens", 0) or 0)
                        cached_tok = int(raw_u.get("cached_input_tokens", 0) or 0)
                        out_tok = int(raw_u.get("output_tokens", 0) or 0)
                        reason_tok = int(raw_u.get("reasoning_output_tokens", 0) or 0)
                        usage_info = {
                            "inputTokens": int(usage_info.get("inputTokens", 0)) + in_tok,
                            "cachedInputTokens": int(usage_info.get("cachedInputTokens", 0)) + cached_tok,
                            "outputTokens": int(usage_info.get("outputTokens", 0)) + out_tok,
                            "reasoningTokens": int(usage_info.get("reasoningTokens", 0)) + reason_tok,
                            "totalTokens": int(usage_info.get("totalTokens", 0)) + in_tok + out_tok,
                        }
                elif etype == "item.started":
                    item = evt.get("item") or {}
                    itype = item.get("type", "")
                    if itype == "reasoning":
                        yield {"type": "status", "provider": "codex", "text": "正在深度思考"}
                    elif "search" in itype.lower() or "web" in itype.lower():
                        yield {"type": "status", "provider": "codex", "text": "正在联网检索"}
                    elif itype == "mcp_tool_call":
                        srv = str(item.get("server") or item.get("tool") or "学术工具")
                        yield {"type": "status", "provider": "codex", "text": f"正在调用 {srv}"}
                    elif itype in ("command_execution", "tool_call"):
                        yield {"type": "status", "provider": "codex", "text": "正在执行本机计算 / 工具"}
                elif etype in ("item.agent_message.delta", "agent_message.delta", "response.output_text.delta"):
                    chunk = evt.get("delta") or evt.get("text") or ""
                    if chunk:
                        emitted_via_delta = True
                        attempt_text += chunk
                        full_text += chunk
                        yield {"type": "delta", "provider": "codex", "text": chunk}

                elif etype in ("item.reasoning.delta", "reasoning.delta"):
                    tchunk = evt.get("delta") or evt.get("text") or ""
                    if tchunk:
                        thinking_text += tchunk
                        yield {"type": "thinking", "provider": "codex", "text": tchunk}

                elif etype == "item.completed":
                    item = evt.get("item", {})
                    itype = item.get("type", "")
                    if itype in ("agent_message", "message"):
                        txt = item.get("text", "")
                        if not txt and isinstance(item.get("content"), list):
                            txt = "".join(
                                c.get("text", "") for c in item["content"] if isinstance(c, dict)
                            )
                        if txt and not emitted_via_delta:
                            attempt_text += txt
                            full_text += txt
                            yield {"type": "delta", "provider": "codex", "text": txt}
                    elif itype == "reasoning":
                        rtxt = item.get("text", "")
                        if rtxt and not thinking_text:
                            thinking_text += rtxt
                            yield {"type": "thinking", "provider": "codex", "text": rtxt}

                elif etype == "error":
                    err_obj = evt.get("error") or evt.get("message") or ""
                    if isinstance(err_obj, dict):
                        err_obj = err_obj.get("message", str(err_obj))
                    err_str = str(err_obj)
                    # Do NOT kill Codex on transient "Reconnecting... 1/5 .. 5/5" status notices!
                    if _is_transient_reconnect_notice(err_str):
                        yield {"type": "status", "provider": "codex", "text": "网络波动，Codex 正在自动重连"}
                        continue
                    attempt_error = err_str or "Codex CLI 返回错误"
                    break

                elif etype == "turn.failed":
                    err_obj = evt.get("error") or evt.get("message") or "Codex CLI 返回错误"
                    if isinstance(err_obj, dict):
                        err_obj = err_obj.get("message", str(err_obj))
                    attempt_error = str(err_obj)
                    break

            await proc.wait()
            stderr_txt = ""
            if proc.stderr:
                stderr_txt = (await proc.stderr.read()).decode("utf-8", errors="replace").strip()

            err_combined = attempt_error or (stderr_txt if (proc.returncode != 0 and not turn_completed) else "")
            if err_combined and not turn_completed:
                if _is_network_error(err_combined) and attempt < max_resume_attempts:
                    # Pause cleanly until VPN & internet return, then auto-resume exact thread_id!
                    timed_out = False
                    async for wait_evt in _wait_for_network_recovery("codex", settings):
                        if wait_evt.get("type") == "error":
                            timed_out = True
                            yield wait_evt
                            return
                        yield wait_evt
                    if not timed_out:
                        continue

                hint = err_combined or f"Codex CLI 退出码 {proc.returncode}"
                if "login" in hint.lower() or "auth" in hint.lower() or "unauthorized" in hint.lower():
                    hint = f"Codex CLI 尚未登录，请先在终端运行 `codex login` 完成订阅登录后重试。\n详情: {hint}"
                yield {"type": "error", "provider": "codex", "error": hint}
                return

            # Success!
            gen_imgs = _collect_and_persist_generated_images(conv_id, work_dir, codex_thread_id, since_epoch=turn_start_epoch)
            label_model = f"{detected_model} ({effort})" if (effort and effort != "default") else detected_model
            yield {
                "type": "done",
                "provider": "codex",
                "model_name": label_model,
                "content": full_text,
                "thinking": thinking_text,
                "usage": usage_info,
                "generated_images": gen_imgs,
                "duration_ms": int((time.monotonic() - t0) * 1000),
            }
            return
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            unregister_proc(stream_id, proc)
