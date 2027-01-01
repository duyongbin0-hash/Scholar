import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("SCHOLAR_DATA_DIR") or BASE_DIR / "data").resolve()
UPLOADS_DIR = DATA_DIR / "uploads"
GENERATED_DIR = DATA_DIR / "generated"
WORKSPACES_DIR = DATA_DIR / "workspaces"
DB_PATH = DATA_DIR / "scholar_dual.db"

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
GENERATED_DIR.mkdir(parents=True, exist_ok=True)
WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)


def to_stored_path(path: Path) -> str:
    """Attachments are saved relative to DATA_DIR so the data folder can move between machines."""
    return Path(path).resolve().relative_to(DATA_DIR).as_posix()


def resolve_stored_path(stored: str) -> str:
    """Turn a stored path into a real one, including absolute Windows paths from the desktop version."""
    norm = (stored or "").replace("\\", "/")
    tail = norm.rsplit("/uploads/", 1)[-1] if "/uploads/" in norm else norm.removeprefix("uploads/")
    full = (UPLOADS_DIR / tail).resolve()
    if not full.is_relative_to(UPLOADS_DIR):
        return str(UPLOADS_DIR / "invalid-path")
    return str(full)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Commit on success, roll back on error, and always close the connection."""
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                folder TEXT NOT NULL DEFAULT '默认研究',
                tags_json TEXT NOT NULL DEFAULT '[]',
                system_prompt TEXT NOT NULL DEFAULT '',
                active_skills_json TEXT NOT NULL DEFAULT '[]',
                preferred_mode TEXT NOT NULL DEFAULT 'claude',
                claude_model TEXT NOT NULL DEFAULT 'default',
                codex_model TEXT NOT NULL DEFAULT 'default',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT 'user',
                model_name TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                thinking TEXT NOT NULL DEFAULT '',
                turn_group_id TEXT NOT NULL DEFAULT '',
                attachments_json TEXT NOT NULL DEFAULT '[]',
                adopted INTEGER NOT NULL DEFAULT 1,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                token_estimate INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                file_kind TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                extracted_text TEXT NOT NULL DEFAULT '',
                token_estimate INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '研究背景',
                content TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                token_estimate INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '#5b8cff',
                sort_order INTEGER NOT NULL DEFAULT 0,
                collapsed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_attachments_conv ON attachments(conversation_id, created_at);
            """
        )
        # Safe schema migration for existing DBs
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
        if "claude_effort" not in cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN claude_effort TEXT NOT NULL DEFAULT 'default'")
        if "codex_effort" not in cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN codex_effort TEXT NOT NULL DEFAULT 'default'")
        if "project_id" not in cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN project_id TEXT NOT NULL DEFAULT ''")
        if "project_order" not in cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN project_order INTEGER NOT NULL DEFAULT 0")
        if "deleted_at" not in cols:  # set while a conversation is in the trash
            conn.execute("ALTER TABLE conversations ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_project ON conversations(project_id, project_order, updated_at)"
        )

        mcols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "usage_json" not in mcols:
            conn.execute("ALTER TABLE messages ADD COLUMN usage_json TEXT NOT NULL DEFAULT '{}'")
        if "generated_images_json" not in mcols:
            conn.execute("ALTER TABLE messages ADD COLUMN generated_images_json TEXT NOT NULL DEFAULT '[]'")


def get_settings() -> Dict[str, Any]:
    defaults = {
        "claude_cli_path": "",
        "codex_cli_path": "",
        "claude_context_limit": 200000,
        "codex_context_limit": 272000,
        "default_system_prompt": (
            "你是一位严谨的学术研究助手，擅长数理推导、论文精读、文献综合、实验设计与学术写作。"
            "回答时请保持逻辑严密、论证清晰；数学公式请规范使用 LaTeX（行内公式用 $...$，独立公式块用 $$...$$）；"
            "如需画物理示意图、几何图形、相图或流程图，请直接调用绘图能力生成图片，或输出清晰的矢量 ```svg ... ``` 代码块（含 viewBox 与白色背景），前端会自动原生渲染；"
            "数据对比请优先使用规范 Markdown 表格；涉及不确定或需查证的结论时请明确指出假设与边界条件。"
        ),
        "theme": "dark",
        "vpn_kill_switch": True,
        "vpn_allowed_interfaces": "",
        "proxy_url": "",
    }
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    for row in rows:
        try:
            defaults[row["key"]] = json.loads(row["value"])
        except Exception:
            defaults[row["key"]] = row["value"]
    return defaults


def update_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    with get_conn() as conn:
        for k, v in updates.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, json.dumps(v, ensure_ascii=False)),
            )
    return get_settings()


def _row_to_conv(row: sqlite3.Row) -> Dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "title": row["title"],
        "folder": row["folder"],
        "project_id": row["project_id"] if "project_id" in keys else "",
        "project_order": int(row["project_order"]) if "project_order" in keys and row["project_order"] is not None else 0,
        "tags": json.loads(row["tags_json"] or "[]"),
        "system_prompt": row["system_prompt"],
        "active_skills": json.loads(row["active_skills_json"] or "[]"),
        "preferred_mode": row["preferred_mode"],
        "claude_model": row["claude_model"],
        "codex_model": row["codex_model"],
        "claude_effort": row["claude_effort"] if "claude_effort" in keys else "default",
        "codex_effort": row["codex_effort"] if "codex_effort" in keys else "default",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_project(row: sqlite3.Row, conv_count: int = 0) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "color": row["color"] or "#5b8cff",
        "sort_order": int(row["sort_order"] or 0),
        "collapsed": bool(row["collapsed"]),
        "conversation_count": int(conv_count),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_msg(row: sqlite3.Row) -> Dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "role": row["role"],
        "provider": row["provider"],
        "model_name": row["model_name"],
        "content": row["content"],
        "thinking": row["thinking"],
        "turn_group_id": row["turn_group_id"],
        "attachments": json.loads(row["attachments_json"] or "[]"),
        "usage": json.loads(row["usage_json"] or "{}") if "usage_json" in keys else {},
        "generated_images": json.loads(row["generated_images_json"] or "[]") if "generated_images_json" in keys else [],
        "adopted": bool(row["adopted"]),
        "duration_ms": row["duration_ms"],
        "token_estimate": row["token_estimate"],
        "created_at": row["created_at"],
    }


def _row_to_att(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "filename": row["filename"],
        "stored_path": resolve_stored_path(row["stored_path"]),
        "mime_type": row["mime_type"],
        "file_kind": row["file_kind"],
        "size_bytes": row["size_bytes"],
        "extracted_text": row["extracted_text"],
        "token_estimate": row["token_estimate"],
        "created_at": row["created_at"],
    }


def _next_project_conv_order(conn: sqlite3.Connection, project_id: str) -> int:
    if not project_id:
        return 0
    row = conn.execute(
        "SELECT COALESCE(MAX(project_order), -1) + 1 AS nxt FROM conversations WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    return int(row["nxt"]) if row else 0


def create_conversation(
    title: str = "新学术研究对话",
    folder: str = "默认研究",
    tags: Optional[List[str]] = None,
    system_prompt: str = "",
    active_skills: Optional[List[str]] = None,
    preferred_mode: str = "claude",
    project_id: str = "",
) -> Dict[str, Any]:
    conv_id = str(uuid.uuid4())
    ts = now_iso()
    pid = (project_id or "").strip()
    with get_conn() as conn:
        if pid:
            exists = conn.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone()
            if not exists:
                pid = ""
        proj_order = _next_project_conv_order(conn, pid)
        conn.execute(
            """
            INSERT INTO conversations(
                id, title, folder, project_id, project_order, tags_json, system_prompt, active_skills_json,
                preferred_mode, claude_model, codex_model, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'default', 'default', ?, ?)
            """,
            (
                conv_id,
                title,
                folder,
                pid,
                proj_order,
                json.dumps(tags or [], ensure_ascii=False),
                system_prompt,
                json.dumps(active_skills or [], ensure_ascii=False),
                preferred_mode,
                ts,
                ts,
            ),
        )
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
    return _row_to_conv(row)


CHOICE_KEYS = ("preferred_mode", "claude_model", "codex_model", "claude_effort", "codex_effort")


def remember_choice(updates: Dict[str, Any]) -> None:
    """Keep the last mode, models and efforts the user picked; new conversations start with them."""
    picked = {k: updates[k] for k in CHOICE_KEYS if updates.get(k)}
    for key in ("claude_model", "codex_model"):
        if picked.get(key) == "default":  # not a model
            del picked[key]
    if picked:
        update_settings({"last_choice": {**(get_settings().get("last_choice") or {}), **picked}})


# A new conversation that nobody put anything into. It is not listed, and removed later.
_BLANK = """(c.title = '新学术研究对话' AND c.tags_json = '[]' AND c.system_prompt = ''
    AND NOT EXISTS (SELECT 1 FROM messages x WHERE x.conversation_id = c.id)
    AND NOT EXISTS (SELECT 1 FROM attachments a WHERE a.conversation_id = c.id))"""


def list_blank() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(f"SELECT c.id, c.updated_at FROM conversations c WHERE {_BLANK}")]


def fresh_conversation(folder: str = "默认研究", project_id: str = "") -> Dict[str, Any]:
    """A blank conversation: the unused one if there is one, so that opening the app does not pile up empty rows.
    It starts with the mode and models that were picked last."""
    pid = (project_id or "").strip()
    used = "EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id)"
    with get_conn() as conn:
        blank = conn.execute(
            f"""SELECT c.id FROM conversations c WHERE {_BLANK} AND c.folder = ? AND c.project_id = ?
                AND c.active_skills_json = '[]' AND c.deleted_at = ''
                ORDER BY c.updated_at DESC LIMIT 1""",
            (folder, pid),
        ).fetchone()
        last = conn.execute(f"SELECT * FROM conversations c WHERE {used} ORDER BY c.updated_at DESC, c.rowid DESC LIMIT 1").fetchone()
    conv_id = blank["id"] if blank else create_conversation(folder=folder, project_id=pid)["id"]
    choice = {k: last[k] for k in CHOICE_KEYS} if last else {}
    return update_conversation(conv_id, {**choice, **(get_settings().get("last_choice") or {})})


def list_conversations(query: str = "", folder: str = "", project_id: str = "ALL") -> List[Dict[str, Any]]:
    sql = "SELECT DISTINCT c.* FROM conversations c LEFT JOIN messages m ON c.id = m.conversation_id WHERE c.deleted_at = ''"
    sql += f" AND NOT {_BLANK}"
    params: List[Any] = []
    if folder and folder != "ALL":
        sql += " AND c.folder = ?"
        params.append(folder)
    if project_id and project_id != "ALL":
        if project_id == "NONE":
            sql += " AND (c.project_id IS NULL OR c.project_id = '')"
        else:
            sql += " AND c.project_id = ?"
            params.append(project_id)
    if query.strip():
        like = f"%{query.strip()}%"
        sql += " AND (c.title LIKE ? OR c.tags_json LIKE ? OR m.content LIKE ?)"
        params.extend([like, like, like])
    sql += " ORDER BY CASE WHEN c.project_id != '' THEN c.project_order ELSE 0 END ASC, c.updated_at DESC, c.rowid DESC"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_conv(r) for r in rows]


def list_folders() -> List[str]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT folder FROM conversations ORDER BY folder ASC"
        ).fetchall()
    folders = [r["folder"] for r in rows if r["folder"]]
    if "默认研究" not in folders:
        folders.insert(0, "默认研究")
    return folders


def get_conversation(conv_id: str) -> Optional[Dict[str, Any]]:
    """None also for a conversation in the trash."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ? AND deleted_at = ''", (conv_id,)).fetchone()
    return _row_to_conv(row) if row else None


def update_conversation(conv_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {
        "title": "title",
        "folder": "folder",
        "project_id": "project_id",
        "project_order": "project_order",
        "tags": "tags_json",
        "system_prompt": "system_prompt",
        "active_skills": "active_skills_json",
        "preferred_mode": "preferred_mode",
        "claude_model": "claude_model",
        "codex_model": "codex_model",
        "claude_effort": "claude_effort",
        "codex_effort": "codex_effort",
    }
    sets = []
    params: List[Any] = []
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM conversations WHERE id = ? AND deleted_at = ''", (conv_id,)).fetchone()
        if not existing:
            return None
        upd = dict(updates)
        if "project_id" in upd:
            new_pid = (upd["project_id"] or "").strip()
            if new_pid:
                p_ok = conn.execute("SELECT 1 FROM projects WHERE id = ?", (new_pid,)).fetchone()
                if not p_ok:
                    new_pid = ""
            upd["project_id"] = new_pid
            old_pid = existing["project_id"] or ""
            if new_pid != old_pid and "project_order" not in upd:
                upd["project_order"] = _next_project_conv_order(conn, new_pid) if new_pid else 0

        for key, col in allowed.items():
            if key in upd:
                val = upd[key]
                if col.endswith("_json"):
                    val = json.dumps(val, ensure_ascii=False)
                sets.append(f"{col} = ?")
                params.append(val)
        if not sets:
            return _row_to_conv(existing)
        sets.append("updated_at = ?")
        params.append(now_iso())
        params.append(conv_id)
        conn.execute(f"UPDATE conversations SET {', '.join(sets)} WHERE id = ?", params)
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
    return _row_to_conv(row) if row else None


def set_trashed(conv_id: str, trashed: bool) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE conversations SET deleted_at = ? WHERE id = ? AND deleted_at {'=' if trashed else '!='} ''",
            (now_iso() if trashed else "", conv_id),
        )
    return cur.rowcount > 0


def list_trashed() -> List[Dict[str, Any]]:
    """Newest first."""
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT c.id, c.title, c.deleted_at, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS messages
               FROM conversations c WHERE c.deleted_at != '' ORDER BY c.deleted_at DESC, c.rowid DESC"""
        ).fetchall()
    return [dict(r) for r in rows]


def delete_conversation(conv_id: str) -> bool:
    with get_conn() as conn:
        conn.execute("PRAGMA secure_delete = ON")  # overwrite the text inside the database file
        cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
    return cur.rowcount > 0


def add_message(
    conversation_id: str,
    role: str,
    content: str,
    provider: str = "user",
    model_name: str = "",
    thinking: str = "",
    turn_group_id: str = "",
    attachments: Optional[List[Dict[str, Any]]] = None,
    usage: Optional[Dict[str, Any]] = None,
    generated_images: Optional[List[Dict[str, Any]]] = None,
    adopted: bool = True,
    duration_ms: int = 0,
    token_estimate: int = 0,
) -> Dict[str, Any]:
    msg_id = str(uuid.uuid4())
    ts = now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO messages(
                id, conversation_id, role, provider, model_name, content, thinking,
                turn_group_id, attachments_json, usage_json, generated_images_json,
                adopted, duration_ms, token_estimate, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                msg_id,
                conversation_id,
                role,
                provider,
                model_name,
                content,
                thinking,
                turn_group_id,
                json.dumps(attachments or [], ensure_ascii=False),
                json.dumps(usage or {}, ensure_ascii=False),
                json.dumps(generated_images or [], ensure_ascii=False),
                1 if adopted else 0,
                duration_ms,
                token_estimate,
                ts,
            ),
        )
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (ts, conversation_id),
        )
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    return _row_to_msg(row)


def list_messages(conversation_id: str) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at ASC, rowid ASC",
            (conversation_id,),
        ).fetchall()
    return [_row_to_msg(r) for r in rows]


def get_message(msg_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    return _row_to_msg(row) if row else None


def set_message_adopted(msg_id: str, adopted: bool) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        conn.execute("UPDATE messages SET adopted = ? WHERE id = ?", (1 if adopted else 0, msg_id))
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    return _row_to_msg(row) if row else None


def delete_message(msg_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
    return cur.rowcount > 0


def add_attachment(
    conversation_id: str,
    filename: str,
    stored_path: str,
    mime_type: str,
    file_kind: str,
    size_bytes: int,
    extracted_text: str,
    token_estimate: int,
) -> Dict[str, Any]:
    att_id = str(uuid.uuid4())
    ts = now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO attachments(
                id, conversation_id, filename, stored_path, mime_type,
                file_kind, size_bytes, extracted_text, token_estimate, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                att_id,
                conversation_id,
                filename,
                stored_path,
                mime_type,
                file_kind,
                size_bytes,
                extracted_text,
                token_estimate,
                ts,
            ),
        )
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()
    return _row_to_att(row)


def list_attachments(conversation_id: str) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM attachments WHERE conversation_id = ? ORDER BY created_at DESC",
            (conversation_id,),
        ).fetchall()
    return [_row_to_att(r) for r in rows]


def list_all_attachments() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, conversation_id, filename, stored_path, file_kind, created_at FROM attachments"
        ).fetchall()
    return [{**dict(r), "stored_path": resolve_stored_path(r["stored_path"])} for r in rows]


def get_attachments_by_ids(att_ids: List[str]) -> List[Dict[str, Any]]:
    if not att_ids:
        return []
    placeholders = ",".join("?" for _ in att_ids)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM attachments WHERE id IN ({placeholders})", att_ids
        ).fetchall()
    return [_row_to_att(r) for r in rows]


def get_attachment(att_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()
    return _row_to_att(row) if row else None


def delete_attachment(att_id: str) -> Optional[Dict[str, Any]]:
    att = get_attachment(att_id)
    if not att:
        return None
    with get_conn() as conn:
        conn.execute("DELETE FROM attachments WHERE id = ?", (att_id,))
    return att


def _row_to_memory(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "category": row["category"],
        "content": row["content"],
        "enabled": bool(row["enabled"]),
        "token_estimate": row["token_estimate"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_memories(enabled_only: bool = False) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM memories"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY updated_at DESC"
    with get_conn() as conn:
        rows = conn.execute(sql).fetchall()
    return [_row_to_memory(r) for r in rows]


def save_memory(
    title: str,
    content: str,
    category: str = "研究背景",
    enabled: bool = True,
    token_estimate: int = 0,
    mem_id: Optional[str] = None,
) -> Dict[str, Any]:
    ts = now_iso()
    mid = mem_id or str(uuid.uuid4())
    with get_conn() as conn:
        exists = conn.execute("SELECT 1 FROM memories WHERE id = ?", (mid,)).fetchone()
        if exists:
            conn.execute(
                """
                UPDATE memories
                SET title = ?, category = ?, content = ?, enabled = ?, token_estimate = ?, updated_at = ?
                WHERE id = ?
                """,
                (title, category, content, 1 if enabled else 0, token_estimate, ts, mid),
            )
        else:
            conn.execute(
                """
                INSERT INTO memories(id, title, category, content, enabled, token_estimate, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (mid, title, category, content, 1 if enabled else 0, token_estimate, ts, ts),
            )
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (mid,)).fetchone()
    return _row_to_memory(row)


def toggle_memory(mem_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        conn.execute(
            "UPDATE memories SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, now_iso(), mem_id),
        )
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
    return _row_to_memory(row) if row else None


def delete_memory(mem_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
    return cur.rowcount > 0


# ---------- Projects (Fixed Ordered Conversation Sequences) ----------
def list_projects() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT p.*, COUNT(c.id) AS conv_count
            FROM projects p
            LEFT JOIN conversations c ON c.project_id = p.id AND c.deleted_at = ''
            GROUP BY p.id
            ORDER BY p.sort_order ASC, p.created_at ASC
            """
        ).fetchall()
    return [_row_to_project(r, r["conv_count"]) for r in rows]


def get_project(project_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT p.*, COUNT(c.id) AS conv_count
            FROM projects p
            LEFT JOIN conversations c ON c.project_id = p.id AND c.deleted_at = ''
            WHERE p.id = ?
            GROUP BY p.id
            """,
            (project_id,),
        ).fetchone()
    return _row_to_project(row, row["conv_count"]) if row else None


def create_project(
    name: str,
    description: str = "",
    color: str = "#5b8cff",
) -> Dict[str, Any]:
    pid = str(uuid.uuid4())
    ts = now_iso()
    with get_conn() as conn:
        nxt = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 AS nxt FROM projects").fetchone()
        sort_order = int(nxt["nxt"]) if nxt else 0
        conn.execute(
            """
            INSERT INTO projects(id, name, description, color, sort_order, collapsed, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (pid, name.strip(), description.strip(), color.strip() or "#5b8cff", sort_order, ts, ts),
        )
    return get_project(pid)  # type: ignore


def update_project(project_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    sets = []
    params: List[Any] = []
    if "name" in updates and updates["name"] is not None:
        sets.append("name = ?")
        params.append(str(updates["name"]).strip())
    if "description" in updates and updates["description"] is not None:
        sets.append("description = ?")
        params.append(str(updates["description"]).strip())
    if "color" in updates and updates["color"] is not None:
        sets.append("color = ?")
        params.append(str(updates["color"]).strip() or "#5b8cff")
    if "collapsed" in updates and updates["collapsed"] is not None:
        sets.append("collapsed = ?")
        params.append(1 if updates["collapsed"] else 0)
    if "sort_order" in updates and updates["sort_order"] is not None:
        sets.append("sort_order = ?")
        params.append(int(updates["sort_order"]))
    if not sets:
        return get_project(project_id)
    sets.append("updated_at = ?")
    params.append(now_iso())
    params.append(project_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", params)
    return get_project(project_id)


def delete_project(project_id: str) -> bool:
    with get_conn() as conn:
        conn.execute(
            "UPDATE conversations SET project_id = '', project_order = 0 WHERE project_id = ?",
            (project_id,),
        )
        cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    return cur.rowcount > 0


def reorder_projects(project_ids: List[str]) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        for idx, pid in enumerate(project_ids):
            conn.execute("UPDATE projects SET sort_order = ? WHERE id = ?", (idx, pid))
    return list_projects()


def reorder_project_conversations(project_id: str, conversation_ids: List[str]) -> bool:
    with get_conn() as conn:
        exists = conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not exists:
            return False
        for idx, cid in enumerate(conversation_ids):
            conn.execute(
                "UPDATE conversations SET project_id = ?, project_order = ? WHERE id = ?",
                (project_id, idx, cid),
            )
    return True

