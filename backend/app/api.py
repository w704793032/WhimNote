import json
import mimetypes
import re
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import ai_document, db, document_data, html_export, jobs, summarize
from .auth import require_token
from .config import AUTO_SUMMARY_OPTIONS, get_settings
from .db import next_ulid, now, read_conn, write_tx
from .llm import test_connection
from .settings_service import get_llm_config, public_llm_config, update_llm_config

router = APIRouter(prefix="/api", dependencies=[Depends(require_token)])

TEXT_EXTS = {"txt", "md", "markdown", "json", "csv", "log", "yaml", "yml"}
IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff", "heic", "svg"}


def _is_image(filename: str, mime: str) -> bool:
    ext = Path(filename).suffix.lower().lstrip(".")
    return mime.startswith("image/") or ext in IMAGE_EXTS


class SessionCreate(BaseModel):
    title: Optional[str] = None
    context: Optional[str] = Field(default=None, max_length=2000)
    archive_current: bool = False


class SessionPatch(BaseModel):
    title: Optional[str] = None
    context: Optional[str] = Field(default=None, max_length=2000)
    auto_summary_seconds: Optional[int] = None


class MessageAttachmentInput(BaseModel):
    id: str
    usage_mode: str = "auto"


class MessageCreate(BaseModel):
    text: Optional[str] = Field(default=None, max_length=200_000)
    attachment_ids: list[str] = Field(default_factory=list)
    attachments: list[MessageAttachmentInput] = Field(default_factory=list)
    capture_session_id: Optional[str] = None
    client_msg_id: Optional[str] = None


class ExportCreate(BaseModel):
    format: str = "html"
    engine: str = "standard"


class AiPreviewCreate(BaseModel):
    force: bool = False


class LLMSettingsUpdate(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model_fast: Optional[str] = None
    model_strong: Optional[str] = None
    model_vision: Optional[str] = None
    mock: Optional[bool] = None
    supports_images: Optional[bool] = None


def _json_loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def _session_json(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "context": row["context_text"] or None,
        "status": row["status"],
        "head_seq": int(row["head_seq"] or 0),
        "last_covered_seq": int(row["last_covered_seq"] or 0),
        "draft_version": int(row["draft_version"] or 0),
        "auto_summary_seconds": int(row["auto_summary_seconds"] or 0),
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "archived_at": row["archived_at"],
    }


def _role_for_usage(usage_mode: str, vision_status: str, vision_recommendation: str) -> str:
    """按单条消息的用途模式计算图片角色；auto 在分析完成前先按插图处理。"""
    if usage_mode == "source":
        return "source"
    if usage_mode == "illustration":
        return "illustration"
    if vision_status == "ready" and vision_recommendation == "source":
        return "source"
    return "illustration"


def _attachment_json(
    row: Any,
    usage_mode: str | None = None,
    resolved_role: str | None = None,
) -> dict[str, Any]:
    return {
        "id": row["id"],
        "filename": row["orig_name"],
        "mime": row["mime"],
        "size": int(row["size_bytes"] or 0),
        "parse_status": row["parse_status"],
        "usage_mode": usage_mode if usage_mode is not None else row["usage_mode"],
        "resolved_role": resolved_role if resolved_role is not None else row["resolved_role"],
        "vision_status": row["vision_status"],
        "caption": row["caption"],
    }


def _message_json(conn: Any, row: Any) -> dict[str, Any]:
    attachments = conn.execute(
        "SELECT a.*, ma.usage_mode AS ma_usage_mode, ma.resolved_role AS ma_resolved_role "
        "FROM message_attachment ma JOIN attachment a ON a.id = ma.attachment_id "
        "WHERE ma.message_id = ? ORDER BY ma.ordinal",
        (row["id"],),
    ).fetchall()
    return {
        "id": row["id"],
        "seq": row["seq"],
        "kind": row["kind"],
        "text": row["text"],
        "created_at": row["created_at"],
        "attachments": [
            _attachment_json(item, item["ma_usage_mode"], item["ma_resolved_role"])
            for item in attachments
        ],
    }


def _artifact_json(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "version": int(row["version"] or 0),
        "status": row["status"],
        "content_json": _json_loads(row["content_json"], {}),
        "md": row["md"] or "",
        "created_at": row["created_at"],
        "covered_from_seq": row["covered_from_seq"],
        "covered_to_seq": row["covered_to_seq"],
        "prompt_version": row["prompt_version"],
        "model": row["model"],
    }


def _minutes_json(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "status": row["status"],
        "version": int(row["version"] or 0),
        "title": row["title"],
        "head_artifact_id": row["head_artifact_id"],
    }


def _load_session(conn: Any, session_id: str) -> Any:
    return conn.execute("SELECT * FROM capture_session WHERE id = ?", (session_id,)).fetchone()


def _fetch_session_json(session_id: str) -> dict[str, Any]:
    with read_conn() as conn:
        row = _load_session(conn, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="纪要不存在")
    return _session_json(row)


@router.get("/config")
async def get_config() -> dict[str, Any]:
    settings = get_settings()
    llm = get_llm_config()
    return {
        "llm": {
            "model_fast": llm.model_fast,
            "model_strong": llm.model_strong,
            "model_vision": llm.model_vision,
            "mock": llm.mock,
            "configured": llm.configured,
        },
        "limits": {"max_upload_mb": settings.max_upload_mb},
        "capabilities": {"supports_images": llm.supports_images},
        "summary": {
            "min_records": settings.min_summary_records,
            "default_auto_seconds": settings.default_auto_summary_seconds,
            "auto_options": list(AUTO_SUMMARY_OPTIONS),
        },
    }


@router.get("/settings/llm")
async def get_llm_settings() -> dict[str, Any]:
    return public_llm_config()


@router.put("/settings/llm")
async def put_llm_settings(body: LLMSettingsUpdate) -> dict[str, Any]:
    payload = body.model_dump(exclude_unset=True)
    if "base_url" in payload and payload["base_url"] is not None:
        payload["base_url"] = str(payload["base_url"]).strip()
    update_llm_config(payload)
    return public_llm_config()


@router.post("/settings/llm/test")
async def test_llm_settings() -> dict[str, Any]:
    return await test_connection()


@router.post("/sessions")
async def create_session(body: SessionCreate) -> dict[str, Any]:
    title = (body.title or "").strip() or "未命名纪要"
    context = (body.context or "").strip()
    timestamp = now()
    session_id = next_ulid()
    archived_id: Optional[str] = None
    default_interval = get_settings().default_auto_summary_seconds
    with write_tx() as conn:
        live = conn.execute(
            "SELECT id, title FROM capture_session WHERE owner_id = ? AND status = 'active' LIMIT 1",
            (db.get_owner_id(),),
        ).fetchone()
        if live is not None:
            if not body.archive_current:
                raise HTTPException(
                    status_code=409,
                    detail=f"已有记录中的纪要「{live['title']}」。请先归档，或勾选归档后新建。",
                )
            archived_id = live["id"]
            conn.execute(
                "UPDATE capture_session SET status = 'archived', archived_at = ?, updated_at = ? WHERE id = ?",
                (timestamp, timestamp, archived_id),
            )
        conn.execute(
            "INSERT INTO capture_session (id, owner_id, title, context_text, status, started_at, auto_summary_seconds, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)",
            (
                session_id, db.get_owner_id(), title, context, timestamp,
                default_interval, timestamp, timestamp,
            ),
        )
    if archived_id:
        jobs.cancel_rolling_jobs(archived_id)
    return {"session": _fetch_session_json(session_id)}


@router.get("/sessions")
async def list_sessions() -> dict[str, Any]:
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM capture_session ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
    return {"items": [_session_json(row) for row in rows]}


@router.get("/sessions/{session_id}")
async def get_session(session_id: str) -> dict[str, Any]:
    return {"session": _fetch_session_json(session_id)}


@router.patch("/sessions/{session_id}")
async def patch_session(session_id: str, body: SessionPatch) -> dict[str, Any]:
    update_fields: dict[str, Any] = {}
    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="标题不能为空")
        update_fields["title"] = title
    if body.context is not None:
        update_fields["context_text"] = body.context.strip()
    interval = body.auto_summary_seconds
    if interval is not None:
        if int(interval) not in AUTO_SUMMARY_OPTIONS:
            raise HTTPException(
                status_code=400,
                detail="自动总结间隔只能选择：不自动、30、60、120 或 600 秒",
            )
        update_fields["auto_summary_seconds"] = int(interval)
    if not update_fields:
        return {"session": _fetch_session_json(session_id)}
    updates = ", ".join(f"{key} = ?" for key in update_fields.keys())
    timestamp = now()
    with write_tx() as conn:
        session = _load_session(conn, session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="纪要不存在")
        conn.execute(
            f"UPDATE capture_session SET {updates}, updated_at = ? WHERE id = ?",
            (*update_fields.values(), timestamp, session_id),
        )
    if interval is not None:
        with read_conn() as conn:
            session = _load_session(conn, session_id)
        if session is not None and session["status"] == "active":
            jobs.reset_rolling_job(session_id)
    return {"session": _fetch_session_json(session_id)}


@router.post("/sessions/{session_id}/archive")
async def archive_session(session_id: str) -> dict[str, Any]:
    with write_tx() as conn:
        session = _load_session(conn, session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="纪要不存在")
        if session["status"] == "discarded":
            raise HTTPException(status_code=409, detail="纪要已丢弃")
        conn.execute(
            "UPDATE capture_session SET status = 'archived', archived_at = COALESCE(archived_at, ?), updated_at = ? "
            "WHERE id = ?",
            (now(), now(), session_id),
        )
    jobs.cancel_rolling_jobs(session_id)
    return {"session": _fetch_session_json(session_id)}


@router.post("/sessions/{session_id}/refresh-summary")
async def refresh_summary(session_id: str) -> dict[str, Any]:
    settings = get_settings()
    with read_conn() as conn:
        session = _load_session(conn, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="纪要不存在")
    if session["status"] != "active":
        raise HTTPException(status_code=409, detail="纪要已归档，只能查看和导出")
    head_seq = int(session["head_seq"] or 0)
    if head_seq < settings.min_summary_records:
        raise HTTPException(
            status_code=409,
            detail=f"至少需要 {settings.min_summary_records} 条记录才能生成总结（还差 {settings.min_summary_records - head_seq} 条）",
        )
    pending = head_seq - int(session["last_covered_seq"] or 0)
    live = jobs.get_live_rolling_job(session_id)
    if live is not None and jobs.is_summarizing_job(live):
        # 模型正在总结或任务已到点马上开始：忽略新的手动触发，不重复排队。
        return {
            "job_id": live["id"],
            "scheduled_at": int(live["scheduled_at"] or now()),
            "summarizing": True,
            "ignored": True,
            "refresh_all": False,
            "message": "模型正在总结中，本次触发已忽略；完成后可以再次手动总结。",
        }
    refresh_all = pending <= 0
    job_id = jobs.ensure_rolling_job(session_id, force=True, refresh_all=refresh_all)
    if job_id is None:
        raise HTTPException(status_code=409, detail="暂时无法提交总结任务，请稍后重试")
    job = jobs.get_job(job_id)
    return {
        "job_id": job_id,
        "scheduled_at": int(job["scheduled_at"]) if job is not None else now(),
        "summarizing": True,
        "ignored": False,
        "refresh_all": refresh_all,
        "message": "已提交重新总结任务，完成后会生成新版本。" if refresh_all else "已提交总结任务。",
    }


@router.get("/sessions/{session_id}/minutes")
async def get_minutes(session_id: str) -> dict[str, Any]:
    with read_conn() as conn:
        session = _load_session(conn, session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="纪要不存在")
        minutes = conn.execute(
            "SELECT * FROM minutes WHERE session_id = ?", (session_id,)
        ).fetchone()
        artifact = None
        head_artifact_id = None
        if minutes is not None and minutes["head_artifact_id"]:
            head_artifact_id = minutes["head_artifact_id"]
        if head_artifact_id is None and session["head_artifact_id"]:
            head_artifact_id = session["head_artifact_id"]
        if head_artifact_id:
            artifact = conn.execute(
                "SELECT * FROM summary_artifact WHERE id = ?", (head_artifact_id,)
            ).fetchone()
        versions = conn.execute(
            "SELECT id, kind, version, status, created_at, prompt_version FROM summary_artifact "
            "WHERE scope = 'session' AND target_id = ? ORDER BY created_at DESC LIMIT 20",
            (session_id,),
        ).fetchall()
    live_job = jobs.get_live_rolling_job(session_id)
    summarizing = session["status"] == "active" and jobs.is_summarizing_job(live_job)
    return {
        "session_status": session["status"],
        "head_seq": int(session["head_seq"] or 0),
        "auto_summary_seconds": int(session["auto_summary_seconds"] or 0),
        "summarizing": bool(summarizing),
        "summary_job_status": live_job["status"] if live_job is not None else None,
        "minutes": _minutes_json(minutes) if minutes is not None else None,
        "artifact": _artifact_json(artifact) if artifact is not None else None,
        "versions": [dict(row) for row in versions],
    }


@router.get("/sessions/{session_id}/preview")
async def preview_session(session_id: str) -> dict[str, Any]:
    """右侧纪要预览：返回与导出一致的图文排布、配图清单和全部原始输入。"""
    context = document_data.load_document_context(session_id, with_data_url=False)
    if context is None:
        raise HTTPException(status_code=404, detail="纪要不存在")
    session = context["session"]
    artifact = context["artifact"]
    return {
        "session_id": session_id,
        "session_status": session["status"],
        "head_seq": int(session["head_seq"] or 0),
        "artifact_id": artifact["id"] if artifact is not None else None,
        "artifact_version": int(artifact["version"] or 0) if artifact is not None else None,
        "figures": context["figures"],
        "raw_messages": context["raw_messages"],
        "counts": {"messages": len(context["raw_messages"]), "illustrations": len(context["figures"])},
    }


def _safe_filename(title: str, key: str, finalized_at: int | None, extension: str, suffix: str = "纪要") -> str:
    date_part = time.strftime("%Y-%m-%d", time.localtime(finalized_at or now()))
    safe = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", title).strip(" .")[:60]
    if not safe:
        safe = "纪要"
    return f"{date_part}_{safe}_{key[:6]}_{suffix}.{extension}"


def _compose_http_error(exc: Exception) -> HTTPException:
    message = str(exc).strip() or "模型未返回有效结果"
    if "纪要不存在" in message:
        return HTTPException(status_code=404, detail=message)
    if "还没有可排版" in message:
        return HTTPException(status_code=409, detail=message)
    if "未配置" in message:
        return HTTPException(status_code=400, detail=f"AI 排版需要先配置大模型：{message}。可先使用标准排版导出。")
    return HTTPException(status_code=502, detail=f"AI 排版失败：{message}。可改用标准排版导出。")


def _ai_document_meta(blueprint: dict[str, Any]) -> dict[str, Any]:
    return {
        "layout": blueprint.get("layout"),
        "layout_label": blueprint.get("layout_label"),
        "kicker": blueprint.get("kicker"),
        "tabs": [tab.get("label") for tab in (blueprint.get("tabs") or []) if isinstance(tab, dict)],
        "artifact_id": blueprint.get("artifact_id"),
        "head_seq": blueprint.get("head_seq"),
        "prompt_version": blueprint.get("prompt_version"),
        "model": blueprint.get("model"),
        "created_at": blueprint.get("created_at"),
        "cached": bool(blueprint.get("cached")),
    }


async def _ensure_fresh_ai_document(session_id: str, force: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """确保 AI 排版与当前总结/记录数一致；生成期间若内容变化会自动再生成一次。"""
    blueprint: dict[str, Any] | None = None
    context: dict[str, Any] | None = None
    for attempt in range(2):
        context = document_data.load_document_context(session_id, with_data_url=False)
        if context is None:
            raise HTTPException(status_code=404, detail="纪要不存在")
        artifact = context["artifact"]
        if artifact is None:
            raise HTTPException(status_code=409, detail="还没有可排版的总结，请先点击「手动总结」或等待自动总结")
        try:
            blueprint = await ai_document.ensure_document(session_id, force=force or attempt > 0)
        except ai_document.ComposeError as exc:
            raise _compose_http_error(exc) from exc
        if (
            blueprint.get("artifact_id") == artifact["id"]
            and int(blueprint.get("head_seq") or 0) == int(context["session"].get("head_seq") or 0)
        ):
            return blueprint, context
    assert blueprint is not None and context is not None
    return blueprint, context


async def _render_ai_document_html(session_id: str, force: bool = False) -> tuple[str, str, dict[str, Any]]:
    blueprint, _context = await _ensure_fresh_ai_document(session_id, force=force)
    context = document_data.load_document_context(session_id, with_data_url=True)
    if context is None:
        raise HTTPException(status_code=404, detail="纪要不存在")
    session = context["session"]
    artifact = context["artifact"]
    if artifact is None:
        raise HTTPException(status_code=409, detail="还没有可排版的总结，请先点击「手动总结」或等待自动总结")
    html_text = html_export.render_ai_html_minutes(
        session["title"],
        context["content"],
        session,
        int(artifact["version"] or 0),
        context["illustrations"],
        context["raw_messages"],
        blueprint,
    )
    filename = _safe_filename(
        session["title"], session_id, session["archived_at"] or now(), "html", suffix="AI排版纪要"
    )
    return html_text, filename, _ai_document_meta(blueprint)


@router.post("/sessions/{session_id}/ai-document/preview")
async def preview_ai_document(session_id: str, body: AiPreviewCreate) -> dict[str, Any]:
    """让大模型按内容类型生成 HTML 排版，并返回可直接在弹窗中预览的完整 HTML（图片已内嵌）。"""
    html_text, filename, meta = await _render_ai_document_html(session_id, force=body.force)
    return {"html": html_text, "filename": filename, "document": meta}


@router.post("/sessions/{session_id}/export")
async def export_session(session_id: str, body: ExportCreate) -> dict[str, Any]:
    settings = get_settings()
    if (body.format or "").lower() not in ("html", "html5"):
        raise HTTPException(
            status_code=400,
            detail="导出已改为 HTML（可内嵌插图），不再支持 Markdown",
        )
    engine = (body.engine or "standard").strip().lower()
    if engine not in ("standard", "ai"):
        raise HTTPException(status_code=400, detail="不支持的导出引擎，可选 standard 或 ai")
    if engine == "ai":
        html_text, filename, meta = await _render_ai_document_html(session_id, force=False)
        artifact_id = str(meta["artifact_id"])
    else:
        context = document_data.load_document_context(session_id, with_data_url=True)
        if context is None:
            raise HTTPException(status_code=404, detail="纪要不存在")
        session = context["session"]
        artifact = context["artifact"]
        if artifact is None:
            raise HTTPException(status_code=409, detail="还没有可导出的总结，请先点击「手动总结」或等待自动总结")
        html_text = html_export.render_html_minutes(
            session["title"],
            context["content"],
            session,
            int(artifact["version"] or 0),
            context["illustrations"],
            raw_messages=context["raw_messages"],
        )
        filename = _safe_filename(session["title"], session_id, session["archived_at"] or now(), "html")
        artifact_id = str(artifact["id"])
    target = Path(settings.exports_dir) / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html_text, encoding="utf-8")
    export_id = next_ulid()
    timestamp = now()
    with write_tx() as conn:
        conn.execute(
            "UPDATE export SET stale = 1 WHERE target_type = 'session' AND target_id = ?",
            (session_id,),
        )
        conn.execute(
            "INSERT INTO export (id, owner_id, target_type, target_id, artifact_id, format, status, "
            "file_path, filename, size_bytes, stale, created_at, finished_at) "
            "VALUES (?, ?, 'session', ?, ?, 'html', 'ready', ?, ?, ?, 0, ?, ?)",
            (
                export_id, db.get_owner_id(), session_id, artifact_id,
                str(target), filename, target.stat().st_size, timestamp, timestamp,
            ),
        )
    return {
        "export": {
            "id": export_id,
            "filename": filename,
            "download_url": f"/api/exports/{export_id}/download",
            "engine": engine,
        }
    }


@router.get("/attachments/{attachment_id}/content")
async def get_attachment_content(attachment_id: str) -> FileResponse:
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM attachment WHERE id = ?", (attachment_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    path = Path(row["storage_path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="附件文件已丢失")
    return FileResponse(
        str(path),
        media_type=row["mime"] or "application/octet-stream",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/exports/{export_id}/download")
async def download_export(export_id: str) -> FileResponse:
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM export WHERE id = ?", (export_id,)).fetchone()
    if row is None or not row["file_path"]:
        raise HTTPException(status_code=404, detail="导出文件不存在")
    path = Path(row["file_path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="导出文件已丢失")
    media_type = "text/html; charset=utf-8" if row["format"] == "html" else "text/markdown; charset=utf-8"
    return FileResponse(
        str(path),
        media_type=media_type,
        filename=row["filename"] or path.name,
    )


def _detect_text(filename: str, mime: str, size: int) -> tuple[str, str, str]:
    ext = Path(filename).suffix.lower().lstrip(".")
    is_text = mime.startswith("text/") or ext in TEXT_EXTS or mime in (
        "application/json", "application/x-yaml",
    )
    if is_text and size <= 2 * 1024 * 1024:
        return ext, "parsed", ""
    return ext, "pending", ""


@router.post("/uploads")
async def upload_file(file: UploadFile = File(...), usage_mode: str = Form("auto")) -> dict[str, Any]:
    import hashlib

    settings = get_settings()
    llm = get_llm_config()
    usage_mode = (usage_mode or "auto").strip().lower()
    if usage_mode not in ("auto", "source", "illustration"):
        raise HTTPException(status_code=400, detail="图片用途只能是自动判断 / 内容来源 / 纪要插图")
    max_bytes = settings.max_upload_mb * 1024 * 1024
    filename = file.filename or "upload.bin"
    mime = file.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if _is_image(filename, mime) and not llm.supports_images:
        raise HTTPException(
            status_code=400,
            detail="当前大模型能力设置为「仅文本」，不支持图片上传；可在右上角设置中把模型能力改为「文本 + 图片」。",
        )
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status_code=413, detail=f"文件超过 {settings.max_upload_mb}MB 上限")
        chunks.append(chunk)
    data = b"".join(chunks)
    sha = hashlib.sha256(data).hexdigest()
    with read_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM attachment WHERE owner_id = ? AND sha256 = ?",
            (db.get_owner_id(), sha),
        ).fetchone()
    if existing is not None:
        # 相同内容的图片复用二进制与视觉分析结果；用途模式按本次上传/本次消息单独生效。
        role = _role_for_usage(usage_mode, existing["vision_status"], existing["vision_recommendation"])
        return {
            "attachment": _attachment_json(existing, usage_mode=usage_mode, resolved_role=role),
            "deduped": True,
        }

    ext, parse_status, parse_error = _detect_text(filename, mime, total)
    text_content = ""
    if parse_status == "parsed":
        try:
            text_content = data.decode("utf-8")[:50_000]
        except UnicodeDecodeError:
            parse_status = "failed"
            parse_error = "文本解码失败，请以 UTF-8 保存后重传"

    storage_dir = Path(settings.files_dir) / sha[:2]
    storage_dir.mkdir(parents=True, exist_ok=True)
    storage_path = storage_dir / sha
    if not storage_path.exists():
        storage_path.write_bytes(data)

    attachment_id = next_ulid()
    is_image = _is_image(filename, mime)
    initial_role = "source" if (is_image and usage_mode == "source") else "illustration"
    # 所有图片都会做一次视觉分析：来源图提取内容，插图生成图注（不进入总结）。
    initial_vision_status = "pending" if is_image else "skipped"
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO attachment (id, owner_id, sha256, size_bytes, mime, ext, storage_path, orig_name, "
            "parse_status, parse_error, text_content, usage_mode, resolved_role, vision_text, vision_status, "
            "vision_recommendation, ref_count, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, '', 0, ?)",
            (
                attachment_id, db.get_owner_id(), sha, total, mime, ext,
                str(storage_path), filename, parse_status, parse_error, text_content,
                usage_mode, initial_role, initial_vision_status, now(),
            ),
        )
        row = conn.execute("SELECT * FROM attachment WHERE id = ?", (attachment_id,)).fetchone()
    return {"attachment": _attachment_json(row), "deduped": False}


@router.post("/messages")
async def create_message(body: MessageCreate) -> dict[str, Any]:
    text = (body.text or "").strip()
    # 每个附件带独立用途：兼容旧的 attachment_ids（沿用上传时的 usage_mode），新的 attachments 可逐个指定。
    requested: dict[str, str | None] = {}
    for attachment_id in body.attachment_ids:
        requested.setdefault(attachment_id, None)
    for item in body.attachments:
        mode = (item.usage_mode or "auto").strip().lower()
        if mode not in ("auto", "source", "illustration"):
            raise HTTPException(status_code=400, detail="图片用途只能是自动判断 / 内容来源 / 纪要插图")
        requested[item.id] = mode
    if not text and not requested:
        raise HTTPException(status_code=400, detail="请输入文字或选择文件")
    with read_conn() as conn:
        existing = None
        if body.client_msg_id:
            existing = conn.execute(
                "SELECT * FROM message WHERE owner_id = ? AND client_msg_id = ?",
                (db.get_owner_id(), body.client_msg_id),
            ).fetchone()
        if existing is not None:
            session_row = _load_session(conn, existing["capture_session_id"]) if existing["capture_session_id"] else None
            return {
                "message": _message_json(conn, existing),
                "session": _session_json(session_row) if session_row is not None else None,
            }
    
        target_session_id = body.capture_session_id
        session_row = None
        if target_session_id:
            session_row = _load_session(conn, target_session_id)
            if session_row is None:
                raise HTTPException(status_code=404, detail="纪要不存在")
            if session_row["status"] != "active":
                raise HTTPException(status_code=409, detail="纪要已归档，不能继续追加记录")
        else:
            session_row = conn.execute(
                "SELECT * FROM capture_session WHERE owner_id = ? AND status = 'active' LIMIT 1",
                (db.get_owner_id(),),
            ).fetchone()
            target_session_id = session_row["id"] if session_row is not None else None

    attachments = []
    usage_by_id: dict[str, str] = {}
    if requested:
        llm = get_llm_config()
        with read_conn() as conn:
            for attachment_id, requested_mode in requested.items():
                row = conn.execute(
                    "SELECT * FROM attachment WHERE id = ? AND owner_id = ?",
                    (attachment_id, db.get_owner_id()),
                ).fetchone()
                if row is None:
                    raise HTTPException(status_code=400, detail=f"附件不存在：{attachment_id}")
                if _is_image(row["orig_name"], row["mime"]) and not llm.supports_images:
                    raise HTTPException(
                        status_code=400,
                        detail="当前大模型能力设置为「仅文本」，不支持发送图片附件；可在右上角设置中开启图片能力。",
                    )
                attachments.append(row)
                fallback_mode = row["usage_mode"] if row["usage_mode"] in ("auto", "source", "illustration") else "auto"
                usage_by_id[attachment_id] = requested_mode or fallback_mode

    attachment_usage = {
        row["id"]: (usage_by_id[row["id"]] if _is_image(row["orig_name"], row["mime"]) else "auto")
        for row in attachments
    }
    attachment_roles = {
        row["id"]: _role_for_usage(
            attachment_usage[row["id"]], row["vision_status"], row["vision_recommendation"]
        )
        for row in attachments
    }
    timestamp = now()
    message_id = next_ulid()
    kind = "text" if text and not attachments else ("attachment" if attachments and not text else "mixed")
    derived_text = "\n".join(
        (row["text_content"] or "") for row in attachments if row["text_content"]
    )[:50_000]

    with write_tx() as conn:
        seq: Optional[int] = None
        if target_session_id:
            updated = conn.execute(
                "UPDATE capture_session SET head_seq = head_seq + 1, updated_at = ? WHERE id = ? "
                "RETURNING head_seq",
                (timestamp, target_session_id),
            ).fetchone()
            seq = int(updated["head_seq"])
            session_row = _load_session(conn, target_session_id)
        conn.execute(
            "INSERT INTO message (id, owner_id, capture_session_id, seq, client_msg_id, role, kind, text, "
            "derived_text, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'user', ?, ?, ?, 'ready', ?, ?)",
            (
                message_id, db.get_owner_id(), target_session_id, seq,
                body.client_msg_id, kind, text, derived_text, timestamp, timestamp,
            ),
        )
        for ordinal, attachment in enumerate(attachments):
            conn.execute(
                "INSERT INTO message_attachment (message_id, attachment_id, ordinal, usage_mode, resolved_role) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    message_id,
                    attachment["id"],
                    ordinal,
                    attachment_usage[attachment["id"]],
                    attachment_roles[attachment["id"]],
                ),
            )
            conn.execute(
                "UPDATE attachment SET ref_count = ref_count + 1 WHERE id = ?",
                (attachment["id"],),
            )
        created = conn.execute("SELECT * FROM message WHERE id = ?", (message_id,)).fetchone()

    # 图片分析不依赖会话：即使只是随手记录，也判断它适合作为内容来源还是插图。
    # 会话内先安排图片分析、再安排总结；分析完成后会触发一次总结重算，确保图片内容进入总结。
    for attachment in attachments:
        if not _is_image(attachment["orig_name"], attachment["mime"]):
            continue
        mode = attachment_usage[attachment["id"]]
        # 图片需要分析/补图注的场景：
        # - 尚未分析（来源/自动/插图首次使用都会分析；插图分析仅用于图注，不进总结）；
        # - 旧数据已分析过但缺少图注，这次作为插图使用，需要补图注。
        needs_analysis = attachment["vision_status"] != "ready" or (
            mode == "illustration" and not (attachment["caption"] or "")
        )
        if needs_analysis:
            jobs.enqueue_job(
                "analyze_image",
                f"img:{attachment['id']}:{message_id}",
                {
                    "attachment_id": attachment["id"],
                    "message_id": message_id,
                    "session_id": target_session_id,
                },
                run_at=timestamp,
            )
    if target_session_id:
        jobs.ensure_rolling_job(target_session_id)

    with read_conn() as conn:
        session_data = _load_session(conn, target_session_id) if target_session_id else None
        payload_message = _message_json(conn, created)
    return {
        "message": payload_message,
        "session": _session_json(session_data) if session_data is not None else None,
    }


@router.get("/messages")
async def list_messages(session_id: Optional[str] = None, limit: int = 100) -> dict[str, Any]:
    limit = max(1, min(limit, 500))
    with read_conn() as conn:
        if session_id:
            session = _load_session(conn, session_id)
            if session is None:
                raise HTTPException(status_code=404, detail="纪要不存在")
            rows = conn.execute(
                "SELECT * FROM message WHERE capture_session_id = ? ORDER BY seq ASC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM message ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
            rows = list(reversed(rows))
        items = [_message_json(conn, row) for row in rows]
    return {"items": items}