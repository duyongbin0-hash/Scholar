"""Page design that the user edits in the admin panel. Every device loads it from here."""

import hashlib
import html
import re
from pathlib import Path
from typing import Any, Dict

from . import database as db

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

DEFAULTS: Dict[str, Any] = {
    "name": "Scholar",
    "logo": "Σ",
    "accent": "",
    "codex_color": "",
    "claude_color": "",
    "font": "system",
    "font_size": 14.5,
    "width": "standard",
    "show_quota": True,
    "show_context": True,
    "custom_css": "",
}
_MAX_LENGTH = {"name": 30, "logo": 3, "custom_css": 20000}
_CHOICES = {"font": {"system", "serif", "kai"}, "width": {"standard", "wide", "full"}}
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def clean(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Keep known fields with sane values; anything else becomes the default."""
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = payload.get(key, default)
        if key in _MAX_LENGTH:
            if isinstance(value, str):
                out[key] = value.strip()[: _MAX_LENGTH[key]]
        elif key in _CHOICES:
            if value in _CHOICES[key]:
                out[key] = value
        elif isinstance(default, bool):
            out[key] = bool(value)
        elif key == "font_size":
            if isinstance(value, (int, float)) and not isinstance(value, bool) and 12 <= value <= 24:
                out[key] = value
        elif isinstance(value, str) and _COLOR.match(value):
            out[key] = value.lower()
    out["name"] = out["name"] or DEFAULTS["name"]
    out["logo"] = out["logo"] or DEFAULTS["logo"]
    return out


def load() -> Dict[str, Any]:
    saved = db.get_settings().get("appearance")
    return clean(saved if isinstance(saved, dict) else {})


def save(payload: Dict[str, Any]) -> Dict[str, Any]:
    design = clean(payload)
    db.update_settings({"appearance": design})
    return design


def _build_id() -> str:
    digest = hashlib.sha256()
    for f in sorted(STATIC_DIR.glob("*")):
        if f.is_file():
            digest.update(f.read_bytes())
    return digest.hexdigest()[:12]


# Written into the page. Open pages compare it with the current value, to notice a new version.
BUILD = _build_id()


def theme() -> str:
    """Written into the page, so that it starts in the right colors."""
    return "light" if db.get_settings().get("theme") == "light" else "dark"


def login_page() -> str:
    design = load()
    page = (STATIC_DIR / "login.html").read_text(encoding="utf-8")
    mode = theme()
    accent = design["accent"] or ("#3b6ef5" if mode == "light" else "#7ba3ff")
    return page.replace("{{name}}", html.escape(design["name"])).replace("{{accent}}", accent).replace("{{theme}}", mode)
