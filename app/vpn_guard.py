import ctypes
import os
import socket
import struct
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

# Representative public IPs for Anthropic, OpenAI, and general internet egress
PROBE_TARGETS = [
    ("Anthropic", "160.79.104.10"),
    ("OpenAI", "172.66.0.243"),
    ("Public", "1.1.1.1"),
]

# Interface alias keywords that indicate a real VPN tunnel (excluding Tailscale mesh & physical NICs)
VPN_KEYWORDS = (
    "tun",
    "tap",
    "vpn",
    "wintun",
    "wireguard",
    "wg",
    "clash",
    "mihomo",
    "sing",
    "meta",
    "v2ray",
    "xray",
    "nekobox",
    "nekoray",
    "hiddify",
    "shadowsocks",
    "outline",
    "mullvad",
    "proton",
    "nord",
    "surfshark",
    "express",
    "openvpn",
    "ppp",
    "utun",
)

PHYSICAL_OR_EXCLUDED = (
    "wlan",
    "wi-fi",
    "wifi",
    "ethernet",
    "以太网",
    "本地连接",
    "tailscale",
    "loopback",
    "bluetooth",
)


class _MIB_IPFORWARDROW(ctypes.Structure):
    _fields_ = [
        ("dwForwardDest", ctypes.c_uint32),
        ("dwForwardMask", ctypes.c_uint32),
        ("dwForwardPolicy", ctypes.c_uint32),
        ("dwForwardNextHop", ctypes.c_uint32),
        ("dwForwardIfIndex", ctypes.c_uint32),
        ("dwForwardType", ctypes.c_uint32),
        ("dwForwardProto", ctypes.c_uint32),
        ("dwForwardAge", ctypes.c_uint32),
        ("dwForwardNextHopAS", ctypes.c_uint32),
        ("dwForwardMetric1", ctypes.c_uint32),
        ("dwForwardMetric2", ctypes.c_uint32),
        ("dwForwardMetric3", ctypes.c_uint32),
        ("dwForwardMetric4", ctypes.c_uint32),
        ("dwForwardMetric5", ctypes.c_uint32),
    ]


def _query_windows_best_route(ip_str: str) -> Tuple[bool, str, str]:
    """Query Windows kernel routing table via iphlpapi.GetBestRoute (<0.3ms, zero network traffic)."""
    iphlp = ctypes.windll.iphlpapi
    dst = struct.unpack("<I", socket.inet_aton(ip_str))[0]
    row = _MIB_IPFORWARDROW()
    ret = iphlp.GetBestRoute(dst, 0, ctypes.byref(row))
    if ret != 0:
        return False, "", ""
    luid = ctypes.c_uint64(0)
    iphlp.ConvertInterfaceIndexToLuid(row.dwForwardIfIndex, ctypes.byref(luid))
    alias_buf = ctypes.create_unicode_buffer(257)
    iphlp.ConvertInterfaceLuidToAlias(ctypes.byref(luid), alias_buf, 257)
    next_hop = socket.inet_ntoa(struct.pack("<I", row.dwForwardNextHop))
    return True, alias_buf.value.strip(), next_hop


def _is_vpn_interface(alias: str, allowed_custom: List[str]) -> bool:
    low = (alias or "").strip().lower()
    if not low:
        return False
    if allowed_custom:
        return any(low == a or low.startswith(a) for a in allowed_custom)
    if any(bad in low for bad in PHYSICAL_OR_EXCLUDED):
        return False
    return any(kw in low for kw in VPN_KEYWORDS)


def _check_local_proxy_reachable(proxy_url: str) -> Tuple[bool, str]:
    try:
        parsed = urlparse(proxy_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port
        if not port:
            return False, "代理地址缺少端口号"
        with socket.create_connection((host, port), timeout=1.0):
            return True, f"{parsed.scheme}://{host}:{port}"
    except Exception as exc:
        return False, f"本地代理端口不可达 ({exc})"


def check_vpn_status(settings: Dict[str, Any]) -> Dict[str, Any]:
    """
    Inspect current egress path without sending any external packets.
    Returns dict: {enabled, safe, mode, interface, detail, routes}
    """
    enabled = bool(settings.get("vpn_kill_switch", True))
    proxy_url = (settings.get("proxy_url") or "").strip()
    custom_raw = (settings.get("vpn_allowed_interfaces") or "").strip()
    allowed_custom = [x.strip().lower() for x in custom_raw.replace("，", ",").split(",") if x.strip()]

    # 1. If user explicitly configured a local proxy URL (e.g. http://127.0.0.1:7890)
    if proxy_url:
        ok, msg = _check_local_proxy_reachable(proxy_url)
        return {
            "enabled": enabled,
            "safe": ok,
            "mode": "proxy",
            "interface": msg if ok else "未连接",
            "detail": f"强制通过代理出口 {msg}" if ok else f"代理未运行：{msg}",
            "routes": [],
        }

    # 2. Check Windows kernel routing table for Anthropic / OpenAI / Public egress
    if os.name != "nt":
        return {
            "enabled": enabled,
            "safe": True,
            "mode": "non-windows",
            "interface": "unknown",
            "detail": "非 Windows 环境",
            "routes": [],
        }

    routes = []
    unsafe_routes = []
    interfaces = set()

    for label, ip in PROBE_TARGETS:
        ok, alias, nh = _query_windows_best_route(ip)
        is_vpn = ok and _is_vpn_interface(alias, allowed_custom)
        routes.append({"target": label, "ip": ip, "interface": alias or "无路由", "next_hop": nh, "is_vpn": is_vpn})
        if alias:
            interfaces.add(alias)
        if not is_vpn:
            unsafe_routes.append(f"{label}→{alias or '无路由'}")

    if not unsafe_routes:
        iface_str = ", ".join(sorted(interfaces)) or "VPN"
        return {
            "enabled": enabled,
            "safe": True,
            "mode": "tun",
            "interface": iface_str,
            "detail": f"内核路由已锁定经由 VPN 隧道 ({iface_str})，严禁直连",
            "routes": routes,
        }

    bad_str = " / ".join(unsafe_routes)
    return {
        "enabled": enabled,
        "safe": False,
        "mode": "direct-blocked",
        "interface": ", ".join(sorted(interfaces)) or "无VPN",
        "detail": f"检测到非 VPN 路由 ({bad_str})，已熔断禁止直连以保护真实 IP！请先开启 VPN（TUN 模式）或配置本地代理。",
        "routes": routes,
    }


def assert_vpn_safe(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Raise PermissionError if VPN kill switch is enabled and egress is not via VPN/proxy."""
    status = check_vpn_status(settings)
    if status["enabled"] and not status["safe"]:
        raise PermissionError(f"🛡️ VPN 防直连安全锁已拦截：{status['detail']}")
    return status


def apply_proxy_env(env: Dict[str, str], settings: Dict[str, Any]) -> Dict[str, str]:
    """Inject explicit proxy env vars into CLI subprocesses if configured."""
    proxy_url = (settings.get("proxy_url") or "").strip()
    if proxy_url:
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        env["ALL_PROXY"] = proxy_url
        env["http_proxy"] = proxy_url
        env["https_proxy"] = proxy_url
        env["all_proxy"] = proxy_url
        env["NO_PROXY"] = "127.0.0.1,localhost"
    return env
