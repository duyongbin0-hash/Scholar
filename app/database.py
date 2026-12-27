import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
GENERATED_DIR = DATA_DIR / "generated"
DB_PATH = DATA_DIR / "scholar_dual.db"

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
GENERATED_DIR.mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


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

            CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_attachments_conv ON attachments(conversation_id, created_at);
            """
        )
        # Safe schema migration for existing DBs: add claude_effort / codex_effort
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
        if "claude_effort" not in cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN claude_effort TEXT NOT NULL DEFAULT 'default'")
        if "codex_effort" not in cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN codex_effort TEXT NOT NULL DEFAULT 'default'")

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
    return {
        "id": row["id"],
        "title": row["title"],
        "folder": row["folder"],
        "tags": json.loads(row["tags_json"] or "[]"),
        "system_prompt": row["system_prompt"],
        "active_skills": json.loads(row["active_skills_json"] or "[]"),
        "preferred_mode": row["preferred_mode"],
        "claude_model": row["claude_model"],
        "codex_model": row["codex_model"],
        "claude_effort": row["claude_effort"] if "claude_effort" in row.keys() else "default",
        "codex_effort": row["codex_effort"] if "codex_effort" in row.keys() else "default",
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
        "stored_path": row["stored_path"],
        "mime_type": row["mime_type"],
        "file_kind": row["file_kind"],
        "size_bytes": row["size_bytes"],
        "extracted_text": row["extracted_text"],
        "token_estimate": row["token_estimate"],
        "created_at": row["created_at"],
    }


def create_conversation(
    title: str = "新学术研究对话",
    folder: str = "默认研究",
    tags: Optional[List[str]] = None,
    system_prompt: str = "",
    active_skills: Optional[List[str]] = None,
    preferred_mode: str = "claude",
) -> Dict[str, Any]:
    conv_id = str(uuid.uuid4())
    ts = now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO conversations(
                id, title, folder, tags_json, system_prompt, active_skills_json,
                preferred_mode, claude_model, codex_model, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'default', 'default', ?, ?)
            """,
            (
                conv_id,
                title,
                folder,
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


def list_conversations(query: str = "", folder: str = "") -> List[Dict[str, Any]]:
    sql = "SELECT DISTINCT c.* FROM conversations c LEFT JOIN messages m ON c.id = m.conversation_id WHERE 1=1"
    params: List[Any] = []
    if folder and folder != "ALL":
        sql += " AND c.folder = ?"
        params.append(folder)
    if query.strip():
        like = f"%{query.strip()}%"
        sql += " AND (c.title LIKE ? OR c.tags_json LIKE ? OR m.content LIKE ?)"
        params.extend([like, like, like])
    sql += " ORDER BY c.updated_at DESC"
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
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
    return _row_to_conv(row) if row else None


def update_conversation(conv_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {
        "title": "title",
        "folder": "folder",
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
    for key, col in allowed.items():
        if key in updates:
            val = updates[key]
            if col.endswith("_json"):
                val = json.dumps(val, ensure_ascii=False)
            sets.append(f"{col} = ?")
            params.append(val)
    if not sets:
        return get_conversation(conv_id)
    sets.append("updated_at = ?")
    params.append(now_iso())
    params.append(conv_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE conversations SET {', '.join(sets)} WHERE id = ?", params)
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
    return _row_to_conv(row) if row else None


def delete_conversation(conv_id: str) -> bool:
    with get_conn() as conn:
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

