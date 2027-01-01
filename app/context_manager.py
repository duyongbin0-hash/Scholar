from typing import Any, Dict, List, Tuple

from . import database as db
from .cli_runners import discover_local_models
from .file_parser import estimate_tokens
from .skills_manager import get_skills_by_ids


def _resolve_model_limit(provider: str, model_id: str, fallback: int) -> int:
    catalog = discover_local_models().get(provider, {})
    models = catalog.get("models", [])
    target = model_id if (model_id and model_id != "default") else catalog.get("default", "")
    for m in models:
        if m["id"] == target and m.get("context_window"):
            return int(m["context_window"])
    if models and models[0].get("context_window"):
        return int(models[0]["context_window"])
    return fallback


def compute_context_stats(
    conversation: Dict[str, Any],
    messages: List[Dict[str, Any]],
    attachments: List[Dict[str, Any]],
    settings: Dict[str, Any],
    active_mode: str = "",
) -> Dict[str, Any]:
    """Compute detailed token usage and limit progress bar metrics."""
    sys_prompt = conversation.get("system_prompt") or settings.get("default_system_prompt", "")
    sys_tokens = estimate_tokens(sys_prompt)

    skills = get_skills_by_ids(conversation.get("active_skills", []))
    skill_tokens = sum(s["token_estimate"] for s in skills)

    memories = db.list_memories(enabled_only=True)
    memory_tokens = sum(m.get("token_estimate") or estimate_tokens(m.get("content", "")) for m in memories)

    # Attachments attached to messages or uploaded in conversation
    att_tokens = sum(a.get("token_estimate", 0) for a in attachments)

    # Only count adopted messages (so un-adopted side-by-side duplicates don't inflate context)
    history_tokens = 0
    adopted_count = 0
    for m in messages:
        if m["role"] == "user" or m.get("adopted", True):
            history_tokens += m.get("token_estimate") or estimate_tokens(m.get("content", ""))
            adopted_count += 1

    total_tokens = sys_tokens + skill_tokens + memory_tokens + att_tokens + history_tokens

    mode = active_mode or conversation.get("preferred_mode", "claude")
    claude_limit = _resolve_model_limit(
        "claude", conversation.get("claude_model", "default"), int(settings.get("claude_context_limit", 500000))
    )
    codex_limit = _resolve_model_limit(
        "codex", conversation.get("codex_model", "default"), int(settings.get("codex_context_limit", 500000))
    )

    if mode == "claude":
        limit = claude_limit
        limit_label = "Claude 上下文上限"
    elif mode == "codex":
        limit = codex_limit
        limit_label = "Codex 上下文上限"
    else:
        limit = min(claude_limit, codex_limit)
        limit_label = "双模型安全上限 (取较小值)"

    ratio = min(1.0, total_tokens / max(1, limit))
    percent = round(ratio * 100, 1)

    if percent < 55:
        status = "healthy"
        advice = "上下文充裕，可继续深入追问。"
    elif percent < 78:
        status = "warning"
        advice = "上下文已过半，模型注意力可能开始稀释，建议适时梳理阶段性结论。"
    else:
        status = "danger"
        advice = "已逼近上下文极限！建议点击「提炼续写新对话」，将核心推导无损迁移到新窗口。"

    return {
        "total_tokens": total_tokens,
        "limit_tokens": limit,
        "limit_label": limit_label,
        "percent": percent,
        "status": status,
        "advice": advice,
        "breakdown": {
            "system": sys_tokens,
            "memories": memory_tokens,
            "skills": skill_tokens,
            "attachments": att_tokens,
            "history": history_tokens,
        },
        "message_count": adopted_count,
        "attachment_count": len(attachments),
        "claude_limit": claude_limit,
        "codex_limit": codex_limit,
    }


def build_cross_model_prompt(
    conversation: Dict[str, Any],
    history_messages: List[Dict[str, Any]],
    current_user_text: str,
    current_attachments: List[Dict[str, Any]],
    all_conv_attachments: List[Dict[str, Any]],
    settings: Dict[str, Any],
    target_provider: str,
) -> Tuple[str, List[str]]:
    """
    Build a unified, model-agnostic prompt that carries full conversation history,
    active skills, and parsed attachments across Claude <-> Codex seamlessly.
    Returns (full_prompt, image_paths).
    """
    sections: List[str] = []

    # 1. System prompt
    sys_prompt = (conversation.get("system_prompt") or settings.get("default_system_prompt", "")).strip()
    ws_note = (
        f"\n\n【持久化共享工作区】当前工作目录（`{(db.WORKSPACES_DIR / conversation['id']).as_posix()}`）为本对话的持久化共享目录，"
        "Claude 与 Codex 在本对话各轮次中编写的脚本、数据与计算结果均会持久保留在此目录（不会清空），可直接复用、复跑或核对已有文件。"
        "用户通过网页使用本系统，可以在对话下方的「生成的文件」里下载该目录中的文件；需要交付文件时，把文件保存到该目录并写明文件名。"
    )
    if sys_prompt:
        sections.append(f"<system_instructions>\n{sys_prompt}{ws_note}\n</system_instructions>")
    else:
        sections.append(f"<system_instructions>{ws_note}\n</system_instructions>")

    # 1.5 Long-term cross-model academic memories
    memories = db.list_memories(enabled_only=True)
    if memories:
        mem_blocks = [f"### [{m['category']}] {m['title']}\n{m['content']}" for m in memories]
        sections.append(
            "<long_term_academic_memory>\n以下是用户的长期跨模型学术研究记忆（含研究方向、符号偏好、既有背景与历史迁移记忆），请作为持久背景知识参考：\n\n"
            + "\n\n---\n\n".join(mem_blocks)
            + "\n</long_term_academic_memory>"
        )

    # 2. Active academic skills
    skills = get_skills_by_ids(conversation.get("active_skills", []))
    if skills:
        skill_blocks = []
        for sk in skills:
            skill_blocks.append(f"### Skill: {sk['name']}\n{sk['content']}")
        sections.append(
            "<active_skills>\n以下学术技能协议在本次回答中处于激活状态，请严格遵循：\n\n"
            + "\n\n---\n\n".join(skill_blocks)
            + "\n</active_skills>"
        )

    # 3. Conversation-level attachment contents (prior + current)
    att_map = {a["id"]: a for a in all_conv_attachments}
    for a in current_attachments:
        att_map[a["id"]] = a

    image_paths: List[str] = []
    doc_blocks: List[str] = []

    for att in att_map.values():
        if att["file_kind"] == "image":
            image_paths.append(att["stored_path"])
            doc_blocks.append(
                f"#### 图片附件: {att['filename']}\n"
                f"- 本地文件路径: `{att['stored_path']}`\n"
                f"- 说明: 如果你的工具或视觉能力支持读取图片，请直接查看该图片文件。"
            )
        else:
            extracted = (att.get("extracted_text") or "").strip()
            doc_blocks.append(
                f"#### 文献/文件附件: {att['filename']} ({att['file_kind']})\n"
                f"- 本地文件路径: `{att['stored_path']}`\n"
                f"- 解析内容:\n```\n{extracted}\n```"
            )

    if doc_blocks:
        sections.append(
            "<research_attachments>\n以下为本对话上传的参考资料与附件：\n\n"
            + "\n\n".join(doc_blocks)
            + "\n</research_attachments>"
        )

    # 4. Cross-model conversation history
    if history_messages:
        hist_lines: List[str] = []
        for msg in history_messages:
            if msg["role"] != "user" and not msg.get("adopted", True):
                continue
            if msg["role"] == "user":
                att_note = ""
                if msg.get("attachments"):
                    names = ", ".join(a.get("filename", "") for a in msg["attachments"])
                    att_note = f" [附带文件: {names}]"
                hist_lines.append(f"[User]{att_note}:\n{msg['content']}")
            else:
                prov = msg.get("provider", "assistant").upper()
                hist_lines.append(f"[Assistant ({prov})]:\n{msg['content']}")
        if hist_lines:
            sections.append(
                "<conversation_history>\n以下是本学术会话此前的完整上下文记录（可能包含由 Claude 或 Codex 生成的历史回复，请将其视为同一研究脉络中的既有上下文并连贯延续）：\n\n"
                + "\n\n---\n\n".join(hist_lines)
                + "\n</conversation_history>"
            )

    # 5. Current user request
    curr_att_note = ""
    if current_attachments:
        names = ", ".join(a["filename"] for a in current_attachments)
        curr_att_note = f"\n（本轮新上传附件: {names}）"

    sections.append(
        f"<current_request>\n{current_user_text.strip()}{curr_att_note}\n</current_request>\n\n"
        f"请直接回答 `<current_request>` 中的问题，无需复述系统标签。"
        + (
            " 若涉及本地图片附件，请使用你的文件读取/视觉能力查看上述本地路径中的图片。"
            if image_paths and target_provider == "claude"
            else ""
        )
    )

    return "\n\n".join(sections), image_paths
