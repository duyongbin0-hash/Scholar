import asyncio
import ctypes
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import database as db
from .cli_runners import (
    cancel_stream,
    check_cli_status,
    discover_local_models,
    find_cli_binary,
    run_claude_stream,
    run_codex_stream,
)
from .context_manager import build_cross_model_prompt, compute_context_stats
from .exporter import export_latex, export_markdown
from .file_parser import estimate_tokens, parse_uploaded_file
from .importer import import_export_bundle
from .quota import fetch_all_quotas
from .skills_manager import delete_local_skill, list_skills, save_local_skill
from .vpn_guard import apply_proxy_env, assert_vpn_safe, check_vpn_status

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Scholar")

LAST_ACTIVITY_TS = time.monotonic()


def touch_activity() -> None:
    global LAST_ACTIVITY_TS
    LAST_ACTIVITY_TS = time.monotonic()


@app.middleware("http")
async def _track_activity(request: Request, call_next):
    touch_activity()
    return await call_next(request)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _startup() -> None:
    db.init_db()
    list_skills()  # Ensure default academic skills exist


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- Pydantic Schemas ----------
class CreateConvReq(BaseModel):
    title: str = "新学术研究对话"
    folder: str = "默认研究"
    tags: List[str] = []
    system_prompt: str = ""
    active_skills: List[str] = []
    preferred_mode: str = "claude"


class UpdateConvReq(BaseModel):
    title: Optional[str] = None
    folder: Optional[str] = None
    tags: Optional[List[str]] = None
    system_prompt: Optional[str] = None
    active_skills: Optional[List[str]] = None
    preferred_mode: Optional[str] = None
    claude_model: Optional[str] = None
    codex_model: Optional[str] = None
    claude_effort: Optional[str] = None
    codex_effort: Optional[str] = None


class ChatReq(BaseModel):
    message: str = ""
    mode: str = "claude"  # "claude" | "codex" | "both"
    claude_model: str = "default"
    codex_model: str = "default"
    claude_effort: str = "default"
    codex_effort: str = "default"
    web_search: bool = True
    attachment_ids: List[str] = []
    # Optional: ask the other model to answer an existing user message
    reply_to_user_msg_id: Optional[str] = None


class AdoptReq(BaseModel):
    adopted: bool


class SkillReq(BaseModel):
    id: Optional[str] = None
    name: str
    description: str = ""
    content: str


class HandoffReq(BaseModel):
    provider: str = "claude"  # "claude" | "codex"
    model: str = "default"


# ---------- Pages & Status ----------
@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/ping")
def api_ping():
    touch_activity()
    return {"ok": True}


@app.get("/api/status")
async def api_status():
    settings = db.get_settings()
    cli = await check_cli_status(settings)
    vpn = check_vpn_status(settings)
    models = discover_local_models()
    return {"cli": cli, "vpn": vpn, "models": models, "settings": settings}


@app.get("/api/vpn")
def api_vpn():
    return check_vpn_status(db.get_settings())


@app.get("/api/quota")
async def api_quota(force: bool = False):
    settings = db.get_settings()
    return await asyncio.to_thread(fetch_all_quotas, settings, force)


@app.get("/api/generated/{conv_id}/{filename}")
def api_get_generated_image(conv_id: str, filename: str):
    safe_conv = Path(conv_id).name
    safe_file = Path(filename).name
    path = db.GENERATED_DIR / safe_conv / safe_file
    if not path.is_file():
        raise HTTPException(status_code=404, detail="生成图片不存在")
    return FileResponse(path)


@app.post("/api/cli/{provider}/login")
def api_cli_login(provider: str):
    """Open a foreground PowerShell window via Win32 ShellExecuteW to run official subscription login."""
    if provider not in ("claude", "codex"):
        raise HTTPException(status_code=400, detail="未知 CLI 提供商")
    settings = db.get_settings()
    try:
        assert_vpn_safe(settings)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))

    custom = settings.get("claude_cli_path" if provider == "claude" else "codex_cli_path", "")
    exe = find_cli_binary(provider, custom)
    if not exe:
        raise HTTPException(status_code=404, detail=f"未检测到 {provider} CLI 可执行文件")

    sub_args = "auth login" if provider == "claude" else "login"
    # Escape single quotes for PowerShell
    ps_exe = exe.replace("'", "''")
    ps_cmd = (
        f'-NoExit -Command "Write-Host \'正在启动 {provider.upper()} 官方会员登录，请在弹出的浏览器中完成授权...\' -ForegroundColor Cyan; '
        f"& '{ps_exe}' {sub_args}\""
    )

    if os.name == "nt":
        # ShellExecuteW guarantees a real visible foreground terminal window even from pythonw.exe
        rc = ctypes.windll.shell32.ShellExecuteW(None, "open", "powershell.exe", ps_cmd, None, 1)
        if rc <= 32:
            raise HTTPException(status_code=500, detail=f"拉起登录终端失败 (错误码 {rc})")
    else:
        import subprocess
        subprocess.Popen([exe, *sub_args.split()])

    return {"ok": True, "message": f"已为你弹出 {provider.upper()} 官方会员登录窗口，在浏览器确认授权后即可自动生效！"}


@app.get("/api/settings")
def api_get_settings():
    return db.get_settings()


@app.put("/api/settings")
def api_put_settings(payload: Dict[str, Any]):
    return db.update_settings(payload)


# ---------- Conversations ----------
@app.get("/api/folders")
def api_folders():
    return {"folders": db.list_folders()}


@app.get("/api/conversations")
def api_list_convs(q: str = "", folder: str = "ALL"):
    return {"conversations": db.list_conversations(query=q, folder=folder)}


@app.post("/api/conversations")
def api_create_conv(req: CreateConvReq):
    return db.create_conversation(
        title=req.title,
        folder=req.folder,
        tags=req.tags,
        system_prompt=req.system_prompt,
        active_skills=req.active_skills,
        preferred_mode=req.preferred_mode,
    )


@app.get("/api/conversations/{conv_id}")
def api_get_conv(conv_id: str, mode: str = ""):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    messages = db.list_messages(conv_id)
    attachments = db.list_attachments(conv_id)
    settings = db.get_settings()
    stats = compute_context_stats(conv, messages, attachments, settings, active_mode=mode)
    return {
        "conversation": conv,
        "messages": messages,
        "attachments": attachments,
        "context_stats": stats,
    }


@app.patch("/api/conversations/{conv_id}")
def api_update_conv(conv_id: str, req: UpdateConvReq):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    conv = db.update_conversation(conv_id, updates)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    messages = db.list_messages(conv_id)
    attachments = db.list_attachments(conv_id)
    stats = compute_context_stats(conv, messages, attachments, db.get_settings())
    return {"conversation": conv, "context_stats": stats}


@app.delete("/api/conversations/{conv_id}")
def api_delete_conv(conv_id: str):
    ok = db.delete_conversation(conv_id)
    if not ok:
        raise HTTPException(status_code=404, detail="对话不存在")
    upload_subdir = db.UPLOADS_DIR / conv_id
    if upload_subdir.exists():
        shutil.rmtree(upload_subdir, ignore_errors=True)
    return {"ok": True}


# ---------- Attachments ----------
@app.post("/api/conversations/{conv_id}/upload")
async def api_upload(conv_id: str, files: List[UploadFile] = File(...)):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")

    conv_dir = db.UPLOADS_DIR / conv_id
    conv_dir.mkdir(parents=True, exist_ok=True)
    saved = []

    for f in files:
        orig_name = Path(f.filename or "unnamed").name
        safe_name = f"{uuid.uuid4().hex[:8]}_{orig_name}"
        dest = conv_dir / safe_name
        data = await f.read()
        dest.write_bytes(data)

        mime_type, file_kind, extracted_text, tok = parse_uploaded_file(dest, orig_name)
        att = db.add_attachment(
            conversation_id=conv_id,
            filename=orig_name,
            stored_path=str(dest),
            mime_type=mime_type,
            file_kind=file_kind,
            size_bytes=len(data),
            extracted_text=extracted_text,
            token_estimate=tok,
        )
        saved.append(att)

    messages = db.list_messages(conv_id)
    attachments = db.list_attachments(conv_id)
    stats = compute_context_stats(conv, messages, attachments, db.get_settings())
    return {"uploaded": saved, "context_stats": stats}


@app.get("/api/attachments/{att_id}/raw")
def api_get_attachment_raw(att_id: str):
    att = db.get_attachment(att_id)
    if not att or not Path(att["stored_path"]).is_file():
        raise HTTPException(status_code=404, detail="附件不存在")
    return FileResponse(att["stored_path"], media_type=att["mime_type"], filename=att["filename"])


@app.delete("/api/attachments/{att_id}")
def api_delete_attachment(att_id: str):
    att = db.delete_attachment(att_id)
    if not att:
        raise HTTPException(status_code=404, detail="附件不存在")
    p = Path(att["stored_path"])
    if p.exists():
        p.unlink(missing_ok=True)
    conv = db.get_conversation(att["conversation_id"])
    stats = compute_context_stats(
        conv,
        db.list_messages(conv["id"]),
        db.list_attachments(conv["id"]),
        db.get_settings(),
    ) if conv else {}
    return {"ok": True, "context_stats": stats}


# ---------- Messages & Streaming Chat ----------
@app.patch("/api/messages/{msg_id}/adopt")
def api_adopt_message(msg_id: str, req: AdoptReq):
    msg = db.set_message_adopted(msg_id, req.adopted)
    if not msg:
        raise HTTPException(status_code=404, detail="消息不存在")
    conv = db.get_conversation(msg["conversation_id"])
    stats = compute_context_stats(
        conv,
        db.list_messages(conv["id"]),
        db.list_attachments(conv["id"]),
        db.get_settings(),
    )
    return {"message": msg, "context_stats": stats}


@app.delete("/api/messages/{msg_id}")
def api_delete_message(msg_id: str):
    msg = db.get_message(msg_id)
    if not msg:
        raise HTTPException(status_code=404, detail="消息不存在")
    db.delete_message(msg_id)
    conv = db.get_conversation(msg["conversation_id"])
    stats = compute_context_stats(
        conv,
        db.list_messages(conv["id"]),
        db.list_attachments(conv["id"]),
        db.get_settings(),
    )
    return {"ok": True, "context_stats": stats}


@app.post("/api/stream/{stream_id}/cancel")
def api_cancel_stream(stream_id: str):
    killed = cancel_stream(stream_id)
    return {"ok": True, "killed": killed}


@app.post("/api/conversations/{conv_id}/chat")
async def api_chat(conv_id: str, req: ChatReq):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")

    settings = db.get_settings()
    try:
        assert_vpn_safe(settings)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))

    all_messages = db.list_messages(conv_id)
    all_attachments = db.list_attachments(conv_id)

    # Save conversation's model & effort preference
    db.update_conversation(
        conv_id,
        {
            "preferred_mode": req.mode,
            "claude_model": req.claude_model,
            "codex_model": req.codex_model,
            "claude_effort": req.claude_effort,
            "codex_effort": req.codex_effort,
        },
    )

    if req.reply_to_user_msg_id:
        # Cross-model second opinion on an existing user message
        target_user_msg = db.get_message(req.reply_to_user_msg_id)
        if not target_user_msg or target_user_msg["role"] != "user":
            raise HTTPException(status_code=404, detail="目标提问消息不存在")
        user_msg = target_user_msg
        turn_group_id = target_user_msg["turn_group_id"] or target_user_msg["id"]
        # Use history strictly before this user message
        idx = next((i for i, m in enumerate(all_messages) if m["id"] == target_user_msg["id"]), len(all_messages))
        history_before = all_messages[:idx]
        curr_att_ids = [a["id"] for a in target_user_msg.get("attachments", []) if "id" in a]
        current_attachments = db.get_attachments_by_ids(curr_att_ids)
        user_text = target_user_msg["content"]
    else:
        if not req.message.strip() and not req.attachment_ids:
            raise HTTPException(status_code=400, detail="消息内容不能为空")
        turn_group_id = str(uuid.uuid4())
        history_before = all_messages
        current_attachments = db.get_attachments_by_ids(req.attachment_ids)
        att_brief = [
            {
                "id": a["id"],
                "filename": a["filename"],
                "file_kind": a["file_kind"],
                "mime_type": a["mime_type"],
                "size_bytes": a["size_bytes"],
            }
            for a in current_attachments
        ]
        user_text = req.message.strip() or "请分析我刚上传的附件内容。"
        user_msg = db.add_message(
            conversation_id=conv_id,
            role="user",
            provider="user",
            content=user_text,
            turn_group_id=turn_group_id,
            attachments=att_brief,
            token_estimate=estimate_tokens(user_text),
        )
        # Auto-title new conversations from first user message
        if len(all_messages) == 0 and conv["title"] == "新学术研究对话":
            auto_title = user_text.replace("\n", " ")[:32]
            if len(user_text) > 32:
                auto_title += "..."
            db.update_conversation(conv_id, {"title": auto_title})
            conv["title"] = auto_title

    providers = ["claude", "codex"] if req.mode == "both" else [req.mode]
    stream_id = str(uuid.uuid4())

    async def event_generator():
        def sse(payload: Dict[str, Any]) -> str:
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        yield sse(
            {
                "type": "meta",
                "stream_id": stream_id,
                "turn_group_id": turn_group_id,
                "user_message": user_msg,
                "providers": providers,
                "title": conv["title"],
            }
        )

        queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()

        async def _run_provider(prov: str):
            prompt, image_paths = build_cross_model_prompt(
                conversation=conv,
                history_messages=history_before,
                current_user_text=user_text,
                current_attachments=current_attachments,
                all_conv_attachments=all_attachments,
                settings=settings,
                target_provider=prov,
            )
            gen = (
                run_claude_stream(
                    prompt,
                    req.claude_model,
                    settings,
                    stream_id,
                    image_paths,
                    effort=req.claude_effort,
                    web_search=req.web_search,
                    conv_id=conv_id,
                )
                if prov == "claude"
                else run_codex_stream(
                    prompt,
                    req.codex_model,
                    settings,
                    stream_id,
                    image_paths,
                    effort=req.codex_effort,
                    web_search=req.web_search,
                    conv_id=conv_id,
                )
            )
            try:
                async for evt in gen:
                    if evt["type"] == "done":
                        usage_dict = evt.get("usage") or {}
                        gen_imgs = evt.get("generated_images") or []
                        saved_msg = db.add_message(
                            conversation_id=conv_id,
                            role="assistant",
                            provider=prov,
                            model_name=evt.get("model_name", prov),
                            content=evt.get("content", ""),
                            thinking=evt.get("thinking", ""),
                            turn_group_id=turn_group_id,
                            usage=usage_dict,
                            generated_images=gen_imgs,
                            adopted=True,
                            duration_ms=evt.get("duration_ms", 0),
                            token_estimate=estimate_tokens(evt.get("content", "")),
                        )
                        evt["message"] = saved_msg
                    await queue.put(evt)
            except Exception as exc:
                await queue.put({"type": "error", "provider": prov, "error": str(exc)})
            finally:
                await queue.put({"type": "_provider_finished", "provider": prov})

        tasks = [asyncio.create_task(_run_provider(p)) for p in providers]
        finished = 0
        try:
            while finished < len(providers):
                evt = await queue.get()
                if evt is None:
                    break
                if evt.get("type") == "_provider_finished":
                    finished += 1
                    continue
                yield sse(evt)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

        # Recompute updated context progress bar stats
        updated_conv = db.get_conversation(conv_id)
        updated_stats = compute_context_stats(
            updated_conv,
            db.list_messages(conv_id),
            db.list_attachments(conv_id),
            db.get_settings(),
            active_mode=req.mode,
        )
        yield sse({"type": "complete", "context_stats": updated_stats})

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# ---------- Context Handoff (Compact & Start New Chat) ----------
@app.post("/api/conversations/{conv_id}/handoff")
async def api_handoff(conv_id: str, req: HandoffReq):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    messages = db.list_messages(conv_id)
    attachments = db.list_attachments(conv_id)
    settings = db.get_settings()
    try:
        assert_vpn_safe(settings)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))

    handoff_instruction = (
        "请将以上整个学术研究对话浓缩为一份高密度的《研究上下文交接摘要》，以便在新对话中无缝继续研究。\n"
        "请严格包含以下章节：\n"
        "1. **研究问题与核心目标**\n"
        "2. **已确立的符号定义、关键公式与主要结论**（保留完整 LaTeX 公式）\n"
        "3. **已排除的错误思路或关键争议点（含 Claude 与 Codex 的分歧点，如有）**\n"
        "4. **当前尚未解决的问题与下一步研究方向**\n"
        "要求：信息密度高、不遗漏关键数学细节，篇幅控制在 800-1500 字左右。"
    )
    prompt, _ = build_cross_model_prompt(
        conversation=conv,
        history_messages=messages,
        current_user_text=handoff_instruction,
        current_attachments=[],
        all_conv_attachments=attachments,
        settings=settings,
        target_provider=req.provider,
    )

    stream_id = str(uuid.uuid4())
    gen = (
        run_claude_stream(prompt, req.model, settings, stream_id)
        if req.provider == "claude"
        else run_codex_stream(prompt, req.model, settings, stream_id)
    )

    summary_text = ""
    err_text = ""
    async for evt in gen:
        if evt["type"] == "done":
            summary_text = evt.get("content", "")
        elif evt["type"] == "error":
            err_text = evt.get("error", "提炼失败")

    if not summary_text:
        raise HTTPException(status_code=500, detail=err_text or "无法生成交接摘要")

    new_conv = db.create_conversation(
        title=f"[续] {conv['title']}",
        folder=conv["folder"],
        tags=conv["tags"],
        system_prompt=conv["system_prompt"],
        active_skills=conv["active_skills"],
        preferred_mode=conv["preferred_mode"],
    )
    db.add_message(
        conversation_id=new_conv["id"],
        role="assistant",
        provider=req.provider,
        model_name="context-handoff",
        content=f"### 📋 继承自上一对话《{conv['title']}》的研究交接摘要\n\n{summary_text}",
        adopted=True,
        token_estimate=estimate_tokens(summary_text),
    )
    return {"new_conversation": new_conv}


# ---------- Export ----------
@app.get("/api/conversations/{conv_id}/export")
def api_export(conv_id: str, fmt: str = Query("md", pattern="^(md|tex)$")):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    messages = db.list_messages(conv_id)
    if fmt == "tex":
        content = export_latex(conv, messages)
        return PlainTextResponse(
            content,
            media_type="application/x-tex; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="research_{conv_id[:8]}.tex"'},
        )
    content = export_markdown(conv, messages)
    return PlainTextResponse(
        content,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="research_{conv_id[:8]}.md"'},
    )


# ---------- Skills ----------
@app.get("/api/skills")
def api_list_skills():
    return {"skills": list_skills()}


@app.post("/api/skills")
def api_save_skill(req: SkillReq):
    if not req.name.strip() or not req.content.strip():
        raise HTTPException(status_code=400, detail="Skill 名称与内容不能为空")
    saved = save_local_skill(req.name, req.description, req.content, req.id)
    return {"skill": saved}


@app.delete("/api/skills/{skill_id:path}")
def api_delete_skill(skill_id: str):
    ok = delete_local_skill(skill_id)
    if not ok:
        raise HTTPException(status_code=400, detail="只能删除本地可编辑 Skill")
    return {"ok": True}


# ---------- History Import (ChatGPT / Claude / Notes) ----------
@app.post("/api/import")
async def api_import_history(
    file: UploadFile = File(...),
    target_folder: str = Form(""),
    keywords: str = Form(""),
):
    raw = await file.read()
    kw_list = [k.strip() for k in keywords.replace("，", ",").split(",") if k.strip()]
    try:
        result = import_export_bundle(
            filename=file.filename or "export.json",
            raw_bytes=raw,
            target_folder=target_folder,
            keywords=kw_list,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"导入解析失败: {exc}")


# ---------- Long-term Academic Memories ----------
class MemoryReq(BaseModel):
    id: Optional[str] = None
    title: str
    category: str = "研究背景"
    content: str
    enabled: bool = True


class MemoryToggleReq(BaseModel):
    enabled: bool


@app.get("/api/memories")
def api_list_memories():
    return {"memories": db.list_memories()}


@app.post("/api/memories")
def api_save_memory(req: MemoryReq):
    if not req.title.strip() or not req.content.strip():
        raise HTTPException(status_code=400, detail="记忆标题与内容不能为空")
    saved = db.save_memory(
        title=req.title.strip(),
        content=req.content.strip(),
        category=req.category.strip() or "研究背景",
        enabled=req.enabled,
        token_estimate=estimate_tokens(req.content),
        mem_id=req.id,
    )
    return {"memory": saved}


@app.patch("/api/memories/{mem_id}/toggle")
def api_toggle_memory(mem_id: str, req: MemoryToggleReq):
    mem = db.toggle_memory(mem_id, req.enabled)
    if not mem:
        raise HTTPException(status_code=404, detail="记忆条目不存在")
    return {"memory": mem}


@app.delete("/api/memories/{mem_id}")
def api_delete_memory(mem_id: str):
    if not db.delete_memory(mem_id):
        raise HTTPException(status_code=404, detail="记忆条目不存在")
    return {"ok": True}


@app.post("/api/memories/extract/{conv_id}")
async def api_extract_memory_from_conv(conv_id: str, req: HandoffReq):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    messages = db.list_messages(conv_id)
    attachments = db.list_attachments(conv_id)
    settings = db.get_settings()
    try:
        assert_vpn_safe(settings)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))

    extract_instruction = (
        "请从以上学术对话中提炼出值得长期记住的【跨会话学术记忆】（例如：用户的研究领域、核心课题、常用数学符号/公理体系偏好、关键已证实结论或实验设定）。\n"
        "请输出简洁、高密度的 Markdown 要点列表（200-500字），去除临时性的寒暄和过程细节。"
    )
    prompt, _ = build_cross_model_prompt(
        conversation=conv,
        history_messages=messages,
        current_user_text=extract_instruction,
        current_attachments=[],
        all_conv_attachments=attachments,
        settings=settings,
        target_provider=req.provider,
    )
    stream_id = str(uuid.uuid4())
    gen = (
        run_claude_stream(prompt, req.model, settings, stream_id)
        if req.provider == "claude"
        else run_codex_stream(prompt, req.model, settings, stream_id)
    )
    extracted = ""
    err = ""
    async for evt in gen:
        if evt["type"] == "done":
            extracted = evt.get("content", "").strip()
        elif evt["type"] == "error":
            err = evt.get("error", "提炼失败")
    if not extracted:
        raise HTTPException(status_code=500, detail=err or "未能提炼出记忆")

    saved = db.save_memory(
        title=f"提炼自《{conv['title']}》",
        category="提炼记忆",
        content=extracted,
        enabled=True,
        token_estimate=estimate_tokens(extracted),
    )
    return {"memory": saved}

