import datetime
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from .cli_runners import _refresh_windows_path, find_cli_binary
from .vpn_guard import check_vpn_status

_CODEX_LOCK = threading.Lock()
_CODEX_CACHE: Dict[str, Any] = {"data": None, "fetchedAt": 0.0}

_CLAUDE_LOCK = threading.Lock()
_CLAUDE_CACHE: Dict[str, Any] = {"data": None, "fetchedAt": 0.0}
_CLAUDE_REFRESH_LOCK = threading.Lock()


def _fmt_codex_win(w: dict) -> Optional[Dict[str, Any]]:
    if not isinstance(w, dict) or not w:
        return None
    used = float(w.get("usedPercent", 0) or 0)
    rem = max(0.0, round(100.0 - used, 1))
    return {
        "usedPercent": round(used, 1),
        "remainingPercent": rem,
        "windowMins": int(w.get("windowDurationMins", 0) or 0),
        "resetsAt": int(w.get("resetsAt", 0) or 0),
    }


def fetch_codex_quota(settings: Dict[str, Any], force: bool = False) -> Optional[Dict[str, Any]]:
    """Query live 5-hour & 7-day remaining quota via official `codex app-server` JSON-RPC."""
    exe = find_cli_binary("codex", settings.get("codex_cli_path", ""))
    if not exe:
        return None

    now = time.time()
    with _CODEX_LOCK:
        cached = _CODEX_CACHE["data"]
        age = now - _CODEX_CACHE["fetchedAt"]
        if cached is not None and ((not force and age < 60) or (force and age < 10)):
            return cached

    # Respect VPN kill switch before querying remote quota
    vpn = check_vpn_status(settings)
    if vpn["enabled"] and not vpn["safe"]:
        return _CODEX_CACHE["data"]

    proc = None
    try:
        env = os.environ.copy()
        env["PATH"] = _refresh_windows_path()
        proc = subprocess.Popen(
            [exe, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"clientInfo": {"name": "scholar", "version": "1.0"}},
                }
            )
            + "\n"
        )
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}})
            + "\n"
        )
        proc.stdin.flush()

        deadline = time.monotonic() + 8.0
        result_obj = None
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == 2 and isinstance(msg.get("result"), dict):
                result_obj = msg["result"]
                break

        if not result_obj:
            return _CODEX_CACHE["data"]

        rl = result_obj.get("rateLimits") or {}
        parsed = {
            "planType": str(rl.get("planType") or "plus"),
            "allowed": bool(result_obj.get("ordinaryUsageAllowed", True)),
            "primary": _fmt_codex_win(rl.get("primary") or {}),
            "secondary": _fmt_codex_win(rl.get("secondary") or {}),
            "fetchedAt": int(time.time()),
        }
        with _CODEX_LOCK:
            _CODEX_CACHE["data"] = parsed
            _CODEX_CACHE["fetchedAt"] = time.time()
        return parsed
    except Exception:
        return _CODEX_CACHE["data"]
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def _parse_iso_ts(val: Any) -> int:
    if not val:
        return 0
    try:
        s = str(val).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return int(datetime.datetime.fromisoformat(s).timestamp())
    except Exception:
        return 0


def _fmt_claude_win(w: Any, default_mins: int) -> Optional[Dict[str, Any]]:
    if not isinstance(w, dict):
        return None
    used_raw = w.get("utilization")
    if used_raw is None:
        used_raw = w.get("utilization_precise")
    if used_raw is None:
        return None
    used = float(used_raw or 0)
    rem = max(0.0, round(100.0 - used, 1))
    return {
        "usedPercent": round(used, 1),
        "remainingPercent": rem,
        "windowMins": default_mins,
        "resetsAt": _parse_iso_ts(w.get("resets_at")),
    }


def _urlopen(req: urllib.request.Request, settings: Dict[str, Any], timeout: int = 10):
    proxy_url = (settings.get("proxy_url") or "").strip()
    if proxy_url:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _refresh_claude_oauth_token(
    cred_path: Path, settings: Dict[str, Any], failed_token: str = ""
) -> Optional[str]:
    """
    Ask the official CLI to refresh its own login, then re-read the token.
    Refreshing it here as well could race with a running CLI and end the login.
    """
    with _CLAUDE_REFRESH_LOCK:
        exe = find_cli_binary("claude", settings.get("claude_cli_path", ""))
        if not exe:
            return None
        try:
            subprocess.run(
                [exe, "auth", "status"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            oauth = json.loads(cred_path.read_text(encoding="utf-8")).get("claudeAiOauth") or {}
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        token = str(oauth.get("accessToken") or "").strip()
        fresh = int(oauth.get("expiresAt") or 0) > int(time.time() * 1000) + 60_000
        return token if token and token != failed_token and fresh else None


def fetch_claude_quota(settings: Dict[str, Any], force: bool = False) -> Optional[Dict[str, Any]]:
    """Query live 5-hour & 7-day remaining quota from official Anthropic OAuth usage endpoint."""
    now = time.time()
    with _CLAUDE_LOCK:
        cached = _CLAUDE_CACHE["data"]
        age = now - _CLAUDE_CACHE["fetchedAt"]
        if cached is not None and ((not force and age < 60) or (force and age < 10)):
            return cached

    cred_path = Path.home() / ".claude" / ".credentials.json"
    plan_type = "pro"
    if cred_path.is_file():
        try:
            _c = json.loads(cred_path.read_text(encoding="utf-8"))
            plan_type = str((_c.get("claudeAiOauth") or {}).get("subscriptionType") or "pro")
        except Exception:
            pass

    vpn = check_vpn_status(settings)
    if vpn["enabled"] and not vpn["safe"]:
        return _CLAUDE_CACHE["data"] or {
            "planType": plan_type,
            "unavailable": True,
            "error": "VPN 防直连安全锁已熔断，暂未查询额度",
            "fetchedAt": int(time.time()),
        }

    if not cred_path.is_file():
        return _CLAUDE_CACHE["data"] or {
            "planType": plan_type,
            "unavailable": True,
            "error": "未找到 Claude 登录凭证，请在终端运行 claude 登录",
            "fetchedAt": int(time.time()),
        }

    try:
        creds = json.loads(cred_path.read_text(encoding="utf-8"))
        oauth = creds.get("claudeAiOauth") or {}
        plan_type = str(oauth.get("subscriptionType") or "pro")
        token = str(oauth.get("accessToken") or "").strip()
        expires_at = int(oauth.get("expiresAt") or 0)
        now_ms = int(time.time() * 1000)

        # Proactively refresh if accessToken is missing or expiring within 3 minutes
        if (not token) or (expires_at > 0 and expires_at <= now_ms + 180_000):
            refreshed = _refresh_claude_oauth_token(cred_path, settings, failed_token=token)
            if refreshed:
                token = refreshed

        if not token:
            return _CLAUDE_CACHE["data"] or {
                "planType": plan_type,
                "unavailable": True,
                "error": "Claude 登录凭证已过期，请点击 ↻ 重试或在终端重新登录",
                "fetchedAt": int(time.time()),
            }

        def _query_usage(tok: str) -> Dict[str, Any]:
            req = urllib.request.Request(
                "https://api.anthropic.com/api/oauth/usage",
                headers={
                    "Authorization": f"Bearer {tok}",
                    "anthropic-beta": "oauth-2025-04-20",
                    "User-Agent": "claude-code/2.1",
                    "Accept": "application/json",
                },
                method="GET",
            )
            with _urlopen(req, settings, timeout=8) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))

        try:
            data = _query_usage(token)
        except urllib.error.HTTPError as http_err:
            if http_err.code == 401:
                refreshed = _refresh_claude_oauth_token(cred_path, settings, failed_token=token)
                if refreshed:
                    data = _query_usage(refreshed)
                else:
                    return _CLAUDE_CACHE["data"] or {
                        "planType": plan_type,
                        "unavailable": True,
                        "error": "Claude OAuth 令牌刷新失败，请点击 ↻ 重试或重新登录",
                        "fetchedAt": int(time.time()),
                    }
            elif http_err.code == 429:
                return _CLAUDE_CACHE["data"] or {
                    "planType": plan_type,
                    "unavailable": True,
                    "error": "Anthropic 额度接口限流 (429)，请稍后点击 ↻ 重试",
                    "fetchedAt": int(time.time()),
                }
            else:
                raise

        primary = _fmt_claude_win(data.get("five_hour"), 300)
        secondary = _fmt_claude_win(data.get("seven_day"), 10080)
        if not primary and not secondary:
            return _CLAUDE_CACHE["data"]

        parsed = {
            "planType": plan_type,
            "primary": primary,
            "secondary": secondary,
            "fetchedAt": int(time.time()),
        }
        with _CLAUDE_LOCK:
            _CLAUDE_CACHE["data"] = parsed
            _CLAUDE_CACHE["fetchedAt"] = time.time()
        return parsed
    except Exception:
        return _CLAUDE_CACHE["data"] or {
            "planType": plan_type,
            "unavailable": True,
            "error": "Claude 额度暂时查询失败，请点击重试",
            "fetchedAt": int(time.time()),
        }


def fetch_all_quotas(settings: Dict[str, Any], force: bool = False) -> Dict[str, Any]:
    return {
        "claude": fetch_claude_quota(settings, force=force),
        "codex": fetch_codex_quota(settings, force=force),
    }
