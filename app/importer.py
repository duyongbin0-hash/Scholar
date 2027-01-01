import io
import json
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import database as db
from .file_parser import estimate_tokens


def _extract_chatgpt_parts(content_obj: Any) -> str:
    if isinstance(content_obj, str):
        return content_obj.strip()
    if not isinstance(content_obj, dict):
        return ""
    parts = content_obj.get("parts")
    if isinstance(parts, list):
        texts = []
        for p in parts:
            if isinstance(p, str) and p.strip():
                texts.append(p)
            elif isinstance(p, dict):
                if p.get("text"):
                    texts.append(str(p["text"]))
                elif p.get("content_type") == "image_asset_pointer":
                    texts.append("[历史图片附件]")
        return "\n".join(texts).strip()
    if content_obj.get("text"):
        return str(content_obj["text"]).strip()
    return ""


def _parse_chatgpt_conversations(raw_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    parsed = []
    for item in raw_list:
        if not isinstance(item, dict) or "mapping" not in item:
            continue
        title = (item.get("title") or "ChatGPT 历史对话").strip()
        mapping = item.get("mapping") or {}
        curr = item.get("current_node")

        ordered_nodes = []
        if curr and curr in mapping:
            seen = set()
            node_id = curr
            while node_id and node_id in mapping and node_id not in seen:
                seen.add(node_id)
                ordered_nodes.append(mapping[node_id])
                node_id = mapping[node_id].get("parent")
            ordered_nodes.reverse()
        else:
            ordered_nodes = sorted(
                mapping.values(),
                key=lambda n: ((n.get("message") or {}).get("create_time") or 0),
            )

        msgs = []
        for node in ordered_nodes:
            m = node.get("message")
            if not isinstance(m, dict):
                continue
            role = (m.get("author") or {}).get("role", "")
            if role not in ("user", "assistant"):
                continue
            text = _extract_chatgpt_parts(m.get("content"))
            if not text:
                continue
            model_slug = (m.get("metadata") or {}).get("model_slug", "chatgpt")
            msgs.append(
                {
                    "role": role,
                    "provider": "user" if role == "user" else "codex",
                    "model_name": "" if role == "user" else str(model_slug),
                    "content": text,
                }
            )
        if msgs:
            parsed.append({"title": title, "source": "chatgpt", "messages": msgs, "inline_attachments": []})
    return parsed


def _extract_claude_text(msg: Dict[str, Any]) -> str:
    if isinstance(msg.get("text"), str) and msg["text"].strip():
        return msg["text"].strip()
    content = msg.get("content")
    if isinstance(content, list):
        parts = []
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                parts.append(str(blk["text"]))
        return "\n".join(parts).strip()
    return ""


def _parse_claude_conversations(raw_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    parsed = []
    for item in raw_list:
        if not isinstance(item, dict) or "chat_messages" not in item:
            continue
        title = (item.get("name") or "Claude 历史对话").strip()
        msgs = []
        inline_atts = []
        for cm in item.get("chat_messages") or []:
            sender = cm.get("sender", "")
            role = "user" if sender == "human" else ("assistant" if sender == "assistant" else "")
            if not role:
                continue
            text = _extract_claude_text(cm)
            # Capture Claude inline attachments (extracted_content)
            for att in cm.get("attachments") or []:
                fname = att.get("file_name") or "claude_attachment.txt"
                extracted = att.get("extracted_content") or ""
                if extracted.strip():
                    inline_atts.append({"filename": fname, "extracted_text": extracted})
            if not text:
                continue
            msgs.append(
                {
                    "role": role,
                    "provider": "user" if role == "user" else "claude",
                    "model_name": "" if role == "user" else "claude-imported",
                    "content": text,
                }
            )
        if msgs:
            parsed.append(
                {
                    "title": title,
                    "source": "claude",
                    "messages": msgs,
                    "inline_attachments": inline_atts,
                }
            )
    return parsed


def _parse_json_payload(data: Any) -> Tuple[str, List[Dict[str, Any]]]:
    if isinstance(data, list) and data:
        first = next((x for x in data if isinstance(x, dict)), None)
        if first:
            if "mapping" in first:
                return "chatgpt", _parse_chatgpt_conversations(data)
            if "chat_messages" in first:
                return "claude", _parse_claude_conversations(data)
    if isinstance(data, dict):
        if "mapping" in data:
            return "chatgpt", _parse_chatgpt_conversations([data])
        if "chat_messages" in data:
            return "claude", _parse_claude_conversations([data])
    return "unknown", []


def import_export_bundle(
    filename: str,
    raw_bytes: bytes,
    target_folder: str = "",
    keywords: Optional[List[str]] = None,
    max_conversations: int = 200,
) -> Dict[str, Any]:
    """
    Import ChatGPT / Claude official export (.zip or conversations.json) or .md/.txt note.
    """
    ext = Path(filename).suffix.lower()
    kw_list = [k.strip().lower() for k in (keywords or []) if k.strip()]

    detected_source = "unknown"
    parsed_convs: List[Dict[str, Any]] = []
    extra_files_saved = 0

    if ext == ".zip":
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            # Find conversations.json inside the zip
            json_names = [n for n in zf.namelist() if n.lower().endswith("conversations.json")]
            if not json_names:
                json_names = [n for n in zf.namelist() if n.lower().endswith(".json")]
            for jn in json_names:
                try:
                    data = json.loads(zf.read(jn).decode("utf-8"))
                    src, convs = _parse_json_payload(data)
                    if convs:
                        detected_source = src
                        parsed_convs.extend(convs)
                        break
                except Exception:
                    continue

            # Save non-JSON asset files (e.g. uploaded PDFs/images from export) into data/imported_assets
            asset_dir = db.DATA_DIR / "imported_assets" / Path(filename).stem
            for info in zf.infolist():
                if info.is_dir():
                    continue
                low = info.filename.lower()
                if low.endswith((".json", ".html", ".htm")):
                    continue
                asset_dir.mkdir(parents=True, exist_ok=True)
                dest = asset_dir / Path(info.filename).name
                if not dest.exists():
                    dest.write_bytes(zf.read(info.filename))
                    extra_files_saved += 1

    elif ext == ".json":
        data = json.loads(raw_bytes.decode("utf-8"))
        detected_source, parsed_convs = _parse_json_payload(data)

    elif ext in (".md", ".markdown", ".txt"):
        detected_source = "note"
        text = raw_bytes.decode("utf-8", errors="replace").strip()
        if text:
            parsed_convs = [
                {
                    "title": Path(filename).stem,
                    "source": "note",
                    "messages": [
                        {
                            "role": "assistant",
                            "provider": "claude",
                            "model_name": "imported-note",
                            "content": text,
                        }
                    ],
                    "inline_attachments": [],
                }
            ]
    else:
        raise ValueError("不支持的导入格式，请上传 ChatGPT/Claude 导出的 .zip、conversations.json 或 .md/.txt 文件")

    if not parsed_convs:
        raise ValueError("未在文件中识别到可导入的 ChatGPT 或 Claude 对话记录")

    default_folder = (
        target_folder.strip()
        or ("导入-ChatGPT" if detected_source == "chatgpt" else "导入-Claude" if detected_source == "claude" else "导入-学术笔记")
    )

    imported_count = 0
    skipped_filter = 0
    total_messages = 0
    created_ids: List[str] = []

    for conv_item in parsed_convs:
        if imported_count >= max_conversations:
            break
        if kw_list:
            haystack = conv_item["title"].lower() + "\n" + "\n".join(
                m["content"].lower() for m in conv_item["messages"][:6]
            )
            if not any(kw in haystack for kw in kw_list):
                skipped_filter += 1
                continue

        conv = db.create_conversation(
            title=conv_item["title"],
            folder=default_folder,
            tags=[f"导入:{conv_item['source']}"],
            preferred_mode="codex" if conv_item["source"] == "chatgpt" else "claude",
        )
        for m in conv_item["messages"]:
            db.add_message(
                conversation_id=conv["id"],
                role=m["role"],
                provider=m["provider"],
                model_name=m["model_name"],
                content=m["content"],
                adopted=True,
                token_estimate=estimate_tokens(m["content"]),
            )
            total_messages += 1

        # Save inline attachments extracted from Claude exports
        if conv_item.get("inline_attachments"):
            conv_dir = db.UPLOADS_DIR / conv["id"]
            conv_dir.mkdir(parents=True, exist_ok=True)
            for idx, iatt in enumerate(conv_item["inline_attachments"]):
                fname = Path(iatt["filename"]).name
                dest = conv_dir / f"imp_{idx}_{fname}"
                txt = iatt["extracted_text"]
                dest.write_text(txt, encoding="utf-8")
                db.add_attachment(
                    conversation_id=conv["id"],
                    filename=fname,
                    stored_path=db.to_stored_path(dest),
                    mime_type="text/plain",
                    file_kind="text",
                    size_bytes=len(txt.encode("utf-8")),
                    extracted_text=txt,
                    token_estimate=estimate_tokens(txt),
                )

        imported_count += 1
        created_ids.append(conv["id"])

    return {
        "source": detected_source,
        "folder": default_folder,
        "imported_conversations": imported_count,
        "skipped_by_keywords": skipped_filter,
        "imported_messages": total_messages,
        "extra_files_saved": extra_files_saved,
        "first_conversation_id": created_ids[0] if created_ids else None,
    }
