import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import appearance, auth, outputs, retention, server_disk, storage, trash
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
from .job_manager import (
    ChatJob,
    cancel_job,
    finish_job,
    get_active_job_for_conv,
    get_job,
    has_active_jobs,
    list_active_jobs,
    register_job,
)
from .quota import fetch_all_quotas
from .skills_manager import delete_local_skill, list_skills, save_local_skill
from .vpn_guard import apply_proxy_env, assert_vpn_safe, check_vpn_status

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Scholar", docs_url=None, redoc_url=None, openapi_url=None)

# Each answer can hold one or two CLI processes, so cap how many run at once.
MAX_ACTIVE_JOBS = int(os.environ.get("SCHOLAR_MAX_ACTIVE_JOBS", "2"))
HEARTBEAT_SECONDS = 15

LAST_ACTIVITY_TS = time.monotonic()
def touch_activity() -> None:
    global LAST_ACTIVITY_TS
    LAST_ACTIVITY_TS = time.monotonic()


_PUBLIC_PATHS = {"/api/login", "/static/login.js", "/static/scholar_dual.ico"}
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def _client_ip(request: Request) -> str:
    # Only nginx can reach the app's socket, and it always sets X-Real-IP.
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")


@app.middleware("http")
async def _gate(request: Request, call_next):
    path = request.url.path
    if path in _PUBLIC_PATHS or path.startswith("/download") or auth.is_valid_session(request.cookies.get(auth.COOKIE_NAME, "")):
        touch_activity()
        response = await call_next(request)
    elif path == "/" and request.method == "GET":
        response = HTMLResponse(await asyncio.to_thread(appearance.login_page))
    else:
        response = JSONResponse({"detail": "请先登录"}, status_code=401)
    response.headers["Content-Security-Policy"] = _CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    else:
        response.headers.setdefault("Cache-Control", "private, no-store")
    return response


class LoginReq(BaseModel):
    password: str


def _set_session(response: JSONResponse) -> None:
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.make_session(),
        max_age=auth.SESSION_SECONDS,
        path=auth.BASE_PATH,
        secure=True,
        httponly=True,
        samesite="lax",
    )


@app.post("/api/login")
async def api_login(req: LoginReq, request: Request):
    ip = _client_ip(request)
    if not auth.is_configured():
        raise HTTPException(status_code=503, detail="还没有设置访问密码，请先在服务器上运行 scholar-password")
    if auth.is_rate_limited(ip):
        raise HTTPException(status_code=429, detail="尝试次数过多，请 10 分钟后再试")
    if not await asyncio.to_thread(auth.verify_password, req.password, ip):
        raise HTTPException(status_code=401, detail="密码不正确")
    response = JSONResponse({"ok": True})
    _set_session(response)
    return response


@app.post("/api/logout")
def api_logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.COOKIE_NAME, path=auth.BASE_PATH, secure=True, httponly=True, samesite="lax")
    return response


async def _with_heartbeat(queue: asyncio.Queue):
    """Yield queue items; yield "" when idle so proxies keep a silent stream open."""
    while True:
        try:
            evt = await asyncio.wait_for(queue.get(), HEARTBEAT_SECONDS)
        except asyncio.TimeoutError:
            yield ""
            continue
        if evt is None:
            return
        yield evt


@app.get("/api/storage")
def api_storage():
    return storage.report()


class RetentionReq(BaseModel):
    days: int


def _checked_days(days: int) -> int:
    if not retention.valid_days(days):
        raise HTTPException(status_code=400, detail=f"天数应在 0 到 {retention.MAX_DAYS} 之间")
    return days


@app.get("/api/retention")
def api_retention(days: Optional[int] = None):
    """What a cleanup would delete now, for the saved number of days or for the given one."""
    return retention.status(retention.days_setting() if days is None else _checked_days(days))


@app.put("/api/retention")
def api_set_retention(req: RetentionReq):
    db.update_settings({"file_retention_days": _checked_days(req.days)})
    return retention.status(req.days)


@app.post("/api/retention/clean")
def api_clean_now(req: RetentionReq):
    return retention.clean(_checked_days(req.days))


# ---------- Admin: page design and password ----------
@app.get("/api/appearance")
def api_get_appearance():
    return {"design": appearance.load(), "defaults": appearance.DEFAULTS, "build": appearance.BUILD}


@app.put("/api/appearance")
def api_put_appearance(payload: Dict[str, Any]):
    return {"design": appearance.save(payload)}


class PasswordReq(BaseModel):
    current: str
    new: str


@app.post("/api/password")
def api_change_password(req: PasswordReq, request: Request):
    ip = _client_ip(request)
    if auth.is_rate_limited(ip):
        raise HTTPException(status_code=429, detail="密码错误次数过多，请 10 分钟后再试")
    if len(req.new) < auth.MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"新密码至少需要 {auth.MIN_PASSWORD_LENGTH} 位")
    if not auth.verify_password(req.current, ip):
        raise HTTPException(status_code=403, detail="当前密码不正确，没有做任何修改")
    try:
        res = server_disk.set_password(req.current, req.new)
    except (OSError, ValueError):
        raise HTTPException(status_code=503, detail="暂时无法修改密码，请稍后重试")
    if not res.get("ok"):
        raise HTTPException(status_code=403, detail=res.get("error", "修改失败"))
    # The change ended every session, so give this device a new one.
    response = JSONResponse({"ok": True})
    _set_session(response)
    return response


# ---------- App downloads (public: the files contain nothing private) ----------
DOWNLOADS_DIR = BASE_DIR / "downloads"
_DOWNLOADS = {
    "Scholar.apk": "application/vnd.android.package-archive",
    "Scholar-Setup.exe": "application/octet-stream",
}


@app.get("/download")
def download_redirect():
    return RedirectResponse("download/")


@app.get("/download/")
def download_page():
    page = (STATIC_DIR / "download.html").read_text(encoding="utf-8")
    for name in _DOWNLOADS:
        f = DOWNLOADS_DIR / name
        size = f"{f.stat().st_size / 1024:.0f} KB" if f.is_file() else "暂未提供"
        page = page.replace("{{" + name + "}}", size)
    return HTMLResponse(page)


@app.get("/download/{name}")
def download_file(name: str):
    if name == "icon.png":
        return FileResponse(STATIC_DIR / "icon-192.png", media_type="image/png")
    if name not in _DOWNLOADS or not (DOWNLOADS_DIR / name).is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(DOWNLOADS_DIR / name, media_type=_DOWNLOADS[name], filename=name)


# ---------- Whole-server storage ----------
@app.get("/api/server-storage")
def api_server_storage(refresh: bool = False):
    try:
        return server_disk.scan(refresh)
    except (OSError, ValueError):
        raise HTTPException(status_code=503, detail="暂时无法扫描服务器，请稍后重试")


class ServerDeleteReq(BaseModel):
    ids: List[str]
    password: str


@app.post("/api/server-storage/delete")
def api_server_storage_delete(req: ServerDeleteReq, request: Request):
    # A session alone is not enough to remove files outside Scholar: ask for the password again.
    ip = _client_ip(request)
    if auth.is_rate_limited(ip):
        raise HTTPException(status_code=429, detail="密码错误次数过多，请 10 分钟后再试")
    if not auth.verify_password(req.password, ip):
        raise HTTPException(status_code=403, detail="密码不正确，没有删除任何文件")
    try:
        res = server_disk.delete(req.ids, req.password)
    except (OSError, ValueError):
        raise HTTPException(status_code=503, detail="删除没有完成，请重新扫描后再看")
    if not res.get("ok"):
        raise HTTPException(status_code=403, detail=res.get("error", "删除失败"))
    return res


# ---------- Files produced by the models ----------
@app.get("/api/conversations/{conv_id}/files")
def api_conv_files(conv_id: str):
    return {"files": outputs.list_for_conversation(conv_id)}


def _output_path(conv_id: str, area: str, path: str) -> Path:
    try:
        return outputs.resolve(conv_id, area, path)
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="文件不存在")


@app.get("/api/files/{conv_id}/{area}/{path:path}")
def api_download_output(conv_id: str, area: str, path: str):
    full = _output_path(conv_id, area, path)
    name = outputs._PREFIX.sub("", full.name) if area == "generated" else full.name
    # Always a download, never a page: the models decide what is in these files.
    return FileResponse(full, media_type="application/octet-stream", filename=name)


@app.delete("/api/files/{conv_id}/{area}/{path:path}")
def api_delete_output(conv_id: str, area: str, path: str):
    _output_path(conv_id, area, path).unlink()
    return {"ok": True}


@app.on_event("startup")
def _startup() -> None:
    db.init_db()
    list_skills()  # Ensure default academic skills exist


async def _clean_regularly() -> None:
    while True:
        await asyncio.sleep(60)
        for task in (trash.purge_expired, lambda: retention.clean(retention.days_setting())):
            try:
                await asyncio.to_thread(task)
            except Exception:
                logging.getLogger("uvicorn.error").exception("cleanup failed")
        await asyncio.sleep(3600)


@app.on_event("startup")
async def _start_cleanup() -> None:
    app.state.cleanup = asyncio.create_task(_clean_regularly())


@app.on_event("shutdown")
async def _stop_cleanup() -> None:
    app.state.cleanup.cancel()


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- Pydantic Schemas ----------
class CreateConvReq(BaseModel):
    title: str = "新学术研究对话"
    folder: str = "默认研究"
    project_id: str = ""
    tags: List[str] = []
    system_prompt: str = ""
    active_skills: List[str] = []
    preferred_mode: str = "claude"


class UpdateConvReq(BaseModel):
    title: Optional[str] = None
    folder: Optional[str] = None
    project_id: Optional[str] = None
    project_order: Optional[int] = None
    tags: Optional[List[str]] = None
    system_prompt: Optional[str] = None
    active_skills: Optional[List[str]] = None
    preferred_mode: Optional[str] = None
    claude_model: Optional[str] = None
    codex_model: Optional[str] = None
    claude_effort: Optional[str] = None
    codex_effort: Optional[str] = None


class CreateProjectReq(BaseModel):
    name: str
    description: str = ""
    color: str = "#5b8cff"


class UpdateProjectReq(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    color: Optional[str] = None
    collapsed: Optional[bool] = None
    sort_order: Optional[int] = None


class ReorderProjectsReq(BaseModel):
    project_ids: List[str]


class ReorderProjectConvsReq(BaseModel):
    conversation_ids: List[str]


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
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(page.replace("{{build}}", appearance.BUILD).replace("{{theme}}", appearance.theme()))


@app.get("/api/ping")
def api_ping():
    touch_activity()
    return {"ok": True, "active_jobs": list_active_jobs()}


@app.get("/api/jobs")
def api_list_jobs():
    return {"jobs": list_active_jobs()}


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
    """The CLIs need an interactive terminal to sign in, so tell the user which command to run."""
    if provider not in ("claude", "codex"):
        raise HTTPException(status_code=400, detail="未知 CLI 提供商")
    return {"ok": True, "message": f"请在电脑的终端运行：ssh -t <你的服务器> sudo scholar-login {provider}"}


# CLI paths and proxy are fixed by the server and cannot be changed from the web page.
_EDITABLE_SETTINGS = {"default_system_prompt", "claude_context_limit", "codex_context_limit", "theme"}


@app.get("/api/settings")
def api_get_settings():
    return db.get_settings()


@app.put("/api/settings")
def api_put_settings(payload: Dict[str, Any]):
    return db.update_settings({k: v for k, v in payload.items() if k in _EDITABLE_SETTINGS})


# ---------- Projects ----------
@app.get("/api/projects")
def api_list_projects():
    return {"projects": db.list_projects()}


@app.post("/api/projects")
def api_create_project(req: CreateProjectReq):
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="项目名称不能为空")
    p = db.create_project(req.name, req.description, req.color)
    return {"project": p}


@app.post("/api/projects/reorder")
def api_reorder_projects(req: ReorderProjectsReq):
    projs = db.reorder_projects(req.project_ids)
    return {"projects": projs}


@app.patch("/api/projects/{project_id}")
def api_update_project(project_id: str, req: UpdateProjectReq):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    if "name" in updates and not str(updates["name"]).strip():
        raise HTTPException(status_code=400, detail="项目名称不能为空")
    proj = db.update_project(project_id, updates)
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    return {"project": proj}


@app.delete("/api/projects/{project_id}")
def api_delete_project(project_id: str):
    if not db.delete_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    return {"ok": True}


@app.post("/api/projects/{project_id}/reorder")
def api_reorder_project_convs(project_id: str, req: ReorderProjectConvsReq):
    if not db.reorder_project_conversations(project_id, req.conversation_ids):
        raise HTTPException(status_code=404, detail="项目不存在")
    return {"ok": True}


# ---------- Conversations ----------
@app.get("/api/folders")
def api_folders():
    return {"folders": db.list_folders()}


@app.get("/api/conversations")
def api_list_convs(q: str = "", folder: str = "ALL", project_id: str = "ALL"):
    found = db.list_conversations(query=q, folder=folder, project_id=project_id)
    return {"conversations": found, "trash_count": len(db.list_trashed())}


@app.post("/api/conversations")
def api_create_conv(req: CreateConvReq):
    return db.create_conversation(
        title=req.title,
        folder=req.folder,
        project_id=req.project_id,
        tags=req.tags,
        system_prompt=req.system_prompt,
        active_skills=req.active_skills,
        preferred_mode=req.preferred_mode,
    )


class FreshConvReq(BaseModel):
    folder: str = "默认研究"
    project_id: str = ""


@app.post("/api/conversations/fresh")
def api_fresh_conv(req: FreshConvReq):
    return db.fresh_conversation(req.folder or "默认研究", req.project_id)


@app.get("/api/conversations/{conv_id}")
def api_get_conv(conv_id: str, mode: str = ""):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    messages = db.list_messages(conv_id)
    attachments = db.list_attachments(conv_id)
    settings = db.get_settings()
    stats = compute_context_stats(conv, messages, attachments, settings, active_mode=mode)
    active_job = get_active_job_for_conv(conv_id)
    return {
        "conversation": conv,
        "messages": messages,
        "attachments": attachments,
        "context_stats": stats,
        "active_job": active_job.snapshot() if active_job else None,
    }


@app.patch("/api/conversations/{conv_id}")
def api_update_conv(conv_id: str, req: UpdateConvReq):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    conv = db.update_conversation(conv_id, updates)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    db.remember_choice(updates)
    messages = db.list_messages(conv_id)
    attachments = db.list_attachments(conv_id)
    stats = compute_context_stats(conv, messages, attachments, db.get_settings())
    return {"conversation": conv, "context_stats": stats}


@app.delete("/api/conversations/{conv_id}")
def api_delete_conv(conv_id: str):
    """Into the trash, where it stays restorable for a few days."""
    if not db.set_trashed(conv_id, True):
        raise HTTPException(status_code=404, detail="对话不存在")
    return {"ok": True, "days": trash.KEEP_DAYS}


# ---------- Trash ----------
@app.get("/api/trash")
def api_trash():
    return {"days": trash.KEEP_DAYS, "conversations": trash.listing()}


@app.post("/api/trash/{conv_id}/restore")
def api_restore(conv_id: str):
    if not db.set_trashed(conv_id, False):
        raise HTTPException(status_code=404, detail="这个对话已不在回收站")
    return {"ok": True}


@app.delete("/api/trash")
def api_empty_trash(conv_id: str = ""):
    """Delete one trashed conversation for good, or all of them."""
    ids = [c["id"] for c in db.list_trashed() if conv_id in ("", c["id"])]
    if any(get_active_job_for_conv(i) for i in ids):
        raise HTTPException(status_code=409, detail="有对话还在生成回答，请稍后再试")
    try:
        for i in ids:
            trash.purge(i)
    except Exception as exc:
        logging.getLogger("uvicorn.error").exception("trash")
        raise HTTPException(status_code=500, detail="有内容没能删除，系统会自动重试") from exc
    return {"ok": True, "count": len(ids)}


# ---------- Attachments ----------
async def _save_upload(f: UploadFile, dest: Path) -> int:
    """Copy an upload to disk in chunks, refusing files that are too big or would fill the disk."""
    limit_mb = storage.MAX_UPLOAD_BYTES // (1024 * 1024)
    size = 0
    try:
        with dest.open("wb") as out:
            while chunk := await f.read(1024 * 1024):
                size += len(chunk)
                if size > storage.MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=f"「{f.filename}」超过单个文件 {limit_mb} MB 的上限")
                if storage.free_bytes() - len(chunk) < storage.MIN_FREE_BYTES:
                    raise HTTPException(status_code=507, detail="云服务器剩余空间不足，已停止上传。请先在「存储占用」里清理文件")
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return size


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
        size = await _save_upload(f, dest)

        mime_type, file_kind, extracted_text, tok = await asyncio.to_thread(parse_uploaded_file, dest, orig_name)
        att = db.add_attachment(
            conversation_id=conv_id,
            filename=orig_name,
            stored_path=db.to_stored_path(dest),
            mime_type=mime_type,
            file_kind=file_kind,
            size_bytes=size,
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
    killed = cancel_job(stream_id, cancel_stream)
    return {"ok": True, "killed": killed}


@app.get("/api/stream/{stream_id}/events")
async def api_reattach_stream(stream_id: str):
    """Reattach a refreshed/reopened browser tab to an already-running background chat job."""
    job = get_job(stream_id)
    if not job:
        async def _already_done():
            yield f"data: {json.dumps({'type': 'complete', 'already_finished': True}, ensure_ascii=False)}\n\n"
        return StreamingResponse(_already_done(), media_type="text/event-stream")

    # Subscribe BEFORE reading snapshot synchronously -> zero missed or duplicated events
    q = job.subscribe()
    snap = job.snapshot()
    already_ended = job.status != "running"

    async def reattach_generator():
        def sse(payload: Dict[str, Any]) -> str:
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        try:
            yield sse({"type": "snapshot", "job": snap})
            if already_ended:
                yield sse({"type": "complete", "context_stats": job.context_stats, "already_finished": True})
                return
            async for evt in _with_heartbeat(q):
                yield sse(evt) if evt else ": ping\n\n"
        finally:
            # Detaching only unsubscribes this viewer; background generation keeps running!
            job.unsubscribe(q)

    return StreamingResponse(reattach_generator(), media_type="text/event-stream")


@app.post("/api/conversations/{conv_id}/chat")
async def api_chat(conv_id: str, req: ChatReq):
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")

    existing_job = get_active_job_for_conv(conv_id)
    if existing_job is not None:
        raise HTTPException(status_code=409, detail="该对话正在后台生成回答中，请等待完成或先点击停止。")
    if len(list_active_jobs()) >= MAX_ACTIVE_JOBS:
        raise HTTPException(
            status_code=429, detail=f"已有 {MAX_ACTIVE_JOBS} 个对话在生成回答。为防止服务器内存不足，请等其中一个完成。"
        )

    settings = db.get_settings()
    try:
        assert_vpn_safe(settings)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))

    all_messages = db.list_messages(conv_id)
    all_attachments = db.list_attachments(conv_id)

    # Save conversation's model & effort preference
    choice = {
        "preferred_mode": req.mode,
        "claude_model": req.claude_model,
        "codex_model": req.codex_model,
        "claude_effort": req.claude_effort,
        "codex_effort": req.codex_effort,
    }
    db.update_conversation(conv_id, choice)
    db.remember_choice(choice)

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

    # Always keep Codex on the left and Claude on the right in dual mode
    providers = ["codex", "claude"] if req.mode == "both" else [req.mode]
    stream_id = str(uuid.uuid4())

    job = ChatJob(
        stream_id=stream_id,
        conv_id=conv_id,
        turn_group_id=turn_group_id,
        user_message=user_msg,
        title=conv["title"],
        mode=req.mode,
        providers=providers,
        is_second_opinion=bool(req.reply_to_user_msg_id),
    )
    register_job(job)

    # Subscribe initial HTTP caller BEFORE spawning detached background execution
    initial_q = job.subscribe()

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
                if job.cancelled:
                    break
                touch_activity()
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
                job.apply_event(evt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not job.cancelled:
                job.apply_event({"type": "error", "provider": prov, "error": str(exc)})

    async def _coordinate_job():
        try:
            job.tasks = [asyncio.create_task(_run_provider(p)) for p in providers]
            await asyncio.gather(*job.tasks, return_exceptions=True)
            if not job.cancelled:
                updated_conv = db.get_conversation(conv_id)
                updated_stats = (
                    compute_context_stats(
                        updated_conv,
                        db.list_messages(conv_id),
                        db.list_attachments(conv_id),
                        db.get_settings(),
                        active_mode=req.mode,
                    )
                    if updated_conv
                    else None
                )
                finish_job(job, context_stats=updated_stats, cancelled=False)
        except asyncio.CancelledError:
            for t in job.tasks:
                if not t.done():
                    t.cancel()
            finish_job(job, context_stats=None, cancelled=True)
        finally:
            touch_activity()

    # Detached background task: keeps running to completion even if browser closes or refreshes!
    job.coordinator_task = asyncio.create_task(_coordinate_job())

    async def event_generator():
        def sse(payload: Dict[str, Any]) -> str:
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        try:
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
            async for evt in _with_heartbeat(initial_q):
                yield sse(evt) if evt else ": ping\n\n"
        finally:
            # Closing window / refreshing ONLY detaches this viewer; background task keeps running!
            job.unsubscribe(initial_q)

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
        project_id=conv.get("project_id", ""),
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
    if storage.free_bytes() < storage.MIN_FREE_BYTES:
        raise HTTPException(status_code=507, detail="云服务器剩余空间不足，请先在「存储占用」里清理文件")
    raw = await file.read()
    kw_list = [k.strip() for k in keywords.replace("，", ",").split(",") if k.strip()]
    try:
        result = await asyncio.to_thread(
            import_export_bundle,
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

