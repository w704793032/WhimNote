import asyncio
import json
import mimetypes
import re
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import ai_document, db, diagnostics, document_data, events, html_export, jobs, search_hooks, summarize
from .config import AUTO_SUMMARY_OPTIONS, APP_VERSION, get_settings
from .db import next_ulid, now, read_conn, write_tx
from .labels import LABEL_OPTIONS, is_valid_labels, normalize_labels
from .llm import LLMError, test_connection
from .prompts import (
    CHECKPOINT_PROMPT_VERSION,
    ROLLING_PROMPT_VERSION,
    ROLLUP_PROMPT_VERSION,
    SEGMENT_PROMPT_VERSION,
)
from .settings_service import get_llm_config, public_llm_config, update_llm_config

# v0.5.1：访问口令已移除；本机单人服务默认免鉴权（仅监听 127.0.0.1，请勿直接暴露到公网）。
router = APIRouter(prefix="/api")

TEXT_EXTS = {"txt", "md", "markdown", "json", "csv", "log", "yaml", "yml"}
IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff", "heic", "svg"}


def _is_image(filename: str, mime: str) -> bool:
    ext = Path(filename).suffix.lower().lstrip(".")
    return mime.startswith("image/") or ext in IMAGE_EXTS


class SessionCreate(BaseModel):
    title: Optional[str] = None
    context: Optional[str] = Field(default=None, max_length=2000)
    archive_current: bool = False
    continue_from: Optional[str] = None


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
    context_window: Optional[int] = Field(default=None, ge=1024, le=1_000_000)
    summary_preference: Optional[str] = Field(default=None, max_length=2000)


class LabelsUpdate(BaseModel):
    labels: list[str] = Field(default_factory=list)


class ImportUrlCreate(BaseModel):
    url: str = Field(min_length=1, max_length=4000)
    session_id: Optional[str] = None
    title: Optional[str] = Field(default=None, max_length=200)


class CheckpointCreate(BaseModel):
    force: bool = False


def _json_loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def _session_json(row: Any, continued_from_title: str | None = None) -> dict[str, Any]:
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
        "continued_from": row["continued_from"] if "continued_from" in row.keys() else "",
        "continued_from_title": continued_from_title,
    }


def _continued_from_title(conn: Any, row: Any) -> str | None:
    source_id = row["continued_from"] if "continued_from" in row.keys() else ""
    if not source_id:
        return None
    source = conn.execute("SELECT title FROM capture_session WHERE id = ?", (source_id,)).fetchone()
    return str(source["title"]) if source is not None else None


def _session_json_with_conn(conn: Any, row: Any) -> dict[str, Any]:
    return _session_json(row, _continued_from_title(conn, row))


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
        "parse_error": row["parse_error"] or "",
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
    labels = [label_row["label"] for label_row in conn.execute(
        "SELECT label FROM message_label WHERE message_id = ?", (row["id"],)
    ).fetchall()]
    return {
        "id": row["id"],
        "seq": row["seq"],
        "kind": row["kind"],
        "text": row["text"],
        "source_url": row["source_url"] if "source_url" in row.keys() else "",
        "source_title": row["source_title"] if "source_title" in row.keys() else "",
        "labels": normalize_labels(labels),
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
        "parent_id": row["parent_id"] if "parent_id" in row.keys() else None,
        "source_refs": _json_loads(row["source_refs_json"] if "source_refs_json" in row.keys() else None, []),
        "anchors": _json_loads(row["anchors_json"] if "anchors_json" in row.keys() else None, []),
        "meta": _json_loads(row["meta_json"] if "meta_json" in row.keys() else None, {}),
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
        return _session_json_with_conn(conn, row)


@router.get("/config")
async def get_config() -> dict[str, Any]:
    settings = get_settings()
    llm = get_llm_config()
    return {
        "version": APP_VERSION,
        "llm": {
            "model_fast": llm.model_fast,
            "model_strong": llm.model_strong,
            "model_vision": llm.model_vision,
            "mock": llm.mock,
            "configured": llm.configured,
            "context_window": llm.context_window,
        },
        "limits": {"max_upload_mb": settings.max_upload_mb},
        "capabilities": {
            "supports_images": llm.supports_images,
            "url_import": settings.url_import_enabled,
            "document_extract": True,
            "labels": True,
            "jsonl": True,
            "sse": True,
            "hierarchical_summary": True,
            "agent_core": True,
            "tasks": True,
            "reminders": True,
            "calendar": True,
            "memory": True,
            "recall": True,
            "trips": True,
            "briefing": True,
            "smtp": settings.smtp_configured,
            "amap": settings.amap_configured,
            "tool_calling": True,
            "jsonl_v2": True,
        },
        "assistant": {
            "timezone": settings.timezone,
            "max_turns": settings.agent_max_turns,
            "reminder_poll_seconds": settings.reminder_poll_seconds,
            "brief_time": settings.brief_time,
            "inbox_extract_enabled": settings.inbox_extract_enabled,
            "tool_protocol": settings.llm_tool_protocol,
            "amap_configured": settings.amap_configured,
            "amap_js_key": settings.amap_js_key,
            "smtp_configured": settings.smtp_configured,
        },
        "summary": {
            "min_records": settings.min_summary_records,
            "default_auto_seconds": settings.default_auto_summary_seconds,
            "auto_options": list(AUTO_SUMMARY_OPTIONS),
            "direct_max_tokens": settings.summary_direct_max_tokens,
            "map_max_tokens": settings.summary_map_max_tokens,
            "reduce_max_tokens": settings.summary_reduce_max_tokens,
            "reduce_fanout": settings.summary_reduce_fanout,
        },
        "labels": {"options": LABEL_OPTIONS},
        "prompt_versions": {
            "rolling": ROLLING_PROMPT_VERSION,
            "segment": SEGMENT_PROMPT_VERSION,
            "rollup": ROLLUP_PROMPT_VERSION,
            "checkpoint": CHECKPOINT_PROMPT_VERSION,
        },
        "url_import": {
            "enabled": settings.url_import_enabled,
            "max_chars": settings.url_import_max_chars,
            "timeout_seconds": settings.url_import_timeout_seconds,
        },
    }


@router.get("/settings/llm")
async def get_llm_settings() -> dict[str, Any]:
    return public_llm_config()


@router.put("/settings/llm")
async def put_llm_settings(body: LLMSettingsUpdate) -> dict[str, Any]:
    raw = body.model_dump(exclude_unset=True)
    payload = {key: value for key, value in raw.items() if value is not None or key == "summary_preference"}
    if "base_url" in payload and payload["base_url"] is not None:
        payload["base_url"] = str(payload["base_url"]).strip()
    try:
        update_llm_config(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return public_llm_config()


@router.post("/settings/llm/test")
async def test_llm_settings() -> dict[str, Any]:
    return await test_connection()


@router.get("/diagnostics")
async def get_diagnostics() -> dict[str, Any]:
    """系统自检：配置占位符、目录权限、任务队列、近期模型错误与预算（不返回任何密钥明文）。"""
    return diagnostics.build_diagnostics()


async def _prepare_inherited_context(source_id: str, user_context: str) -> tuple[str, dict[str, Any] | None, list[str]]:
    """为「继承上一场」生成/复用 checkpoint，并把要点并入新会话背景。"""
    with read_conn() as conn:
        source = _load_session(conn, source_id)
        if source is None:
            raise HTTPException(status_code=404, detail="要继承的纪要不存在")
        artifact = None
        if source["head_artifact_id"]:
            artifact = conn.execute(
                "SELECT * FROM summary_artifact WHERE id = ?", (source["head_artifact_id"],)
            ).fetchone()
        if artifact is None:
            artifact = conn.execute(
                "SELECT * FROM summary_artifact WHERE scope = 'session' AND target_id = ? "
                "ORDER BY version DESC LIMIT 1",
                (source_id,),
            ).fetchone()
        if artifact is None:
            raise HTTPException(
                status_code=400,
                detail=f"纪要「{source['title']}」还没有可继承的总结；请先生成总结或选择其它纪要。",
            )
    warnings: list[str] = []
    try:
        checkpoint = await summarize.ensure_checkpoint(source_id)
        checkpoint = dict(checkpoint)
        checkpoint.pop("cached", None)
    except summarize.CheckpointError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 模型不可用时回退到确定性要点，不阻塞新会话
        with read_conn() as conn:
            source = _load_session(conn, source_id)
            artifact = conn.execute(
                "SELECT * FROM summary_artifact WHERE scope = 'session' AND target_id = ? "
                "ORDER BY version DESC LIMIT 1",
                (source_id,),
            ).fetchone()
        content = _json_loads(artifact["content_json"] if artifact is not None else None, {})
        anchors = _json_loads(
            artifact["anchors_json"] if artifact is not None and "anchors_json" in artifact.keys() else None, []
        )
        fallback_content = summarize.build_fallback_checkpoint(
            dict(source) if source is not None else {}, content if isinstance(content, dict) else {}, anchors if isinstance(anchors, list) else []
        )
        checkpoint = {
            "id": None,
            "session_id": source_id,
            "covered_to_seq": int(source["head_seq"] or 0) if source is not None else 0,
            "content": fallback_content,
            "md": summarize.render_checkpoint_markdown(fallback_content),
            "model": "deterministic",
            "prompt_version": "fallback-v1",
            "created_at": now(),
            "fallback": True,
        }
        warnings.append(f"生成续接要点时模型暂不可用，已用最新总结确定性生成：{exc}")
    source_title = str(source["title"] or "未命名纪要") if source is not None else "未命名纪要"
    digest = summarize.render_checkpoint_markdown(checkpoint.get("content") or {})
    inherited = f"【继承自《{source_title}》的要点】\n{digest}" if digest else f"【继承自《{source_title}》】"
    combined = (user_context.strip() + "\n\n" if user_context.strip() else "") + inherited
    if len(combined) > 2000:
        combined = combined[:1999] + "…"
        warnings.append("继承要点较长，已截断到背景 2000 字上限；完整要点可通过该纪要的「续接要点」查看。")
    return combined, checkpoint, warnings


@router.post("/sessions")
async def create_session(body: SessionCreate) -> dict[str, Any]:
    title = (body.title or "").strip() or "未命名纪要"
    context = (body.context or "").strip()
    continue_from = (body.continue_from or "").strip()
    checkpoint_payload: dict[str, Any] | None = None
    warnings: list[str] = []
    if continue_from:
        context, checkpoint_payload, warnings = await _prepare_inherited_context(continue_from, context)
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
            "INSERT INTO capture_session (id, owner_id, title, context_text, continued_from, status, started_at, auto_summary_seconds, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
            (
                session_id, db.get_owner_id(), title, context, continue_from, timestamp,
                default_interval, timestamp, timestamp,
            ),
        )
    if archived_id:
        jobs.cancel_rolling_jobs(archived_id)
        with read_conn() as conn:
            archived_row = _load_session(conn, archived_id)
            archived_payload = _session_json_with_conn(conn, archived_row) if archived_row is not None else None
        if archived_payload is not None:
            events.publish("session_archived", session_id=archived_id, data={"session": archived_payload, "reason": "new_session"})
    session_payload = _fetch_session_json(session_id)
    events.publish(
        "session_created",
        session_id=session_id,
        data={
            "session": session_payload,
            "archived_session_id": archived_id,
            "continued_from": continue_from or None,
        },
    )
    return {"session": session_payload, "checkpoint": checkpoint_payload, "warnings": warnings}


@router.get("/sessions")
async def list_sessions() -> dict[str, Any]:
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM capture_session ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
        items = [_session_json_with_conn(conn, row) for row in rows]
    return {"items": items}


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
    payload = _fetch_session_json(session_id)
    events.publish("session_updated", session_id=session_id, data={"session": payload})
    return {"session": payload}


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
    payload = _fetch_session_json(session_id)
    events.publish("session_archived", session_id=session_id, data={"session": payload, "reason": "manual"})
    return {"session": payload}


@router.get("/sessions/{session_id}/checkpoint")
async def get_session_checkpoint(session_id: str) -> dict[str, Any]:
    session_payload = _fetch_session_json(session_id)
    return {"session": session_payload, "checkpoint": summarize.get_latest_checkpoint(session_id)}


@router.post("/sessions/{session_id}/checkpoint")
async def create_session_checkpoint(session_id: str, body: CheckpointCreate | None = None) -> dict[str, Any]:
    """生成/复用续接要点（供「继承上一场」或跨会话回顾使用）；归档纪要也可生成。"""
    session_payload = _fetch_session_json(session_id)
    force = bool(body.force) if body is not None else False
    try:
        checkpoint = await summarize.ensure_checkpoint(session_id, force=force)
    except summarize.CheckpointError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=f"生成续接要点失败：{exc}") from exc
    return {"session": session_payload, "checkpoint": checkpoint}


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
    summary_job = None
    if live_job is not None:
        summary_job = {
            "id": live_job["id"],
            "status": live_job["status"],
            "attempts": int(live_job["attempts"] or 0),
            "max_attempts": int(live_job["max_attempts"] or 5),
            "scheduled_at": int(live_job["scheduled_at"] or 0),
            "last_error": (live_job["last_error"] or "")[:300],
        }
    return {
        "session_status": session["status"],
        "head_seq": int(session["head_seq"] or 0),
        "auto_summary_seconds": int(session["auto_summary_seconds"] or 0),
        "summarizing": bool(summarizing),
        "summary_job_status": live_job["status"] if live_job is not None else None,
        "summary_job": summary_job,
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
    events.publish(
        "ai_layout_ready",
        session_id=session_id,
        data={"session_id": session_id, "document": meta},
    )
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
    events.publish(
        "export_ready",
        session_id=session_id,
        data={"session_id": session_id, "export_id": export_id, "filename": filename, "engine": engine},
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
    is_pdf = ext == "pdf" or mime == "application/pdf"
    is_docx = ext == "docx" or mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if is_pdf or is_docx:
        from . import importers

        extracted = await asyncio.to_thread(
            importers.extract_document,
            filename,
            mime,
            data,
            max_mb=settings.document_extract_max_mb,
            max_chars=settings.document_extract_max_chars,
        )
        parse_status = str(extracted.get("parse_status") or "failed")
        text_content = str(extracted.get("text_content") or "")
        parse_error = str(extracted.get("parse_error") or "")
    elif parse_status == "parsed":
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
                "session": _session_json_with_conn(conn, session_row) if session_row is not None else None,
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
        session_payload = _session_json_with_conn(conn, session_data) if session_data is not None else None
    events.publish(
        "message_created",
        session_id=target_session_id,
        data={
            "message_id": message_id,
            "seq": seq,
            "kind": kind,
            "source": "text",
            "session": session_payload,
        },
    )
    search_hooks.index_message(message_id)
    return {
        "message": payload_message,
        "session": session_payload,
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



# --------------------------------------------------------------------------- #
# 消息标注 / URL 剪藏 / 事件流 / JSONL 备份
# --------------------------------------------------------------------------- #


@router.put("/messages/{message_id}/labels")
async def put_message_labels(message_id: str, body: LabelsUpdate) -> dict[str, Any]:
    """替换式保存一条消息的用户标注；标签是用户显式高置信提示，会进入总结 prompt 与导出。"""
    raw_labels = [str(item).strip() for item in body.labels if str(item).strip()]
    if not is_valid_labels(raw_labels):
        raise HTTPException(
            status_code=400,
            detail="未知标签；可用标签：" + " / ".join(f"{item['value']}（{item['label']}）" for item in LABEL_OPTIONS),
        )
    labels = normalize_labels(raw_labels)
    timestamp = now()
    with write_tx() as conn:
        row = conn.execute(
            "SELECT * FROM message WHERE id = ? AND owner_id = ?", (message_id, db.get_owner_id())
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="消息不存在")
        conn.execute("DELETE FROM message_label WHERE message_id = ?", (message_id,))
        for label in labels:
            conn.execute(
                "INSERT INTO message_label (message_id, label, created_at) VALUES (?, ?, ?)",
                (message_id, label, timestamp),
            )
        session_id = row["capture_session_id"]
        seq = row["seq"]
    with read_conn() as conn:
        updated = conn.execute("SELECT * FROM message WHERE id = ?", (message_id,)).fetchone()
        payload = _message_json(conn, updated)
    events.publish(
        "labels_updated",
        session_id=session_id,
        data={"message_id": message_id, "seq": seq, "session_id": session_id, "labels": labels},
    )
    return {"message": payload}


@router.post("/import/url")
async def import_url(body: ImportUrlCreate) -> dict[str, Any]:
    """收藏一个网页：抓取可读正文，作为一条记录写入当前进行中纪要（或随手记录）。"""
    from . import importers

    settings = get_settings()
    if not settings.url_import_enabled:
        raise HTTPException(status_code=400, detail="URL 剪藏功能已关闭；可在 .env 设置 URL_IMPORT_ENABLED=1 开启")
    raw_url = (body.url or "").strip()
    try:
        normalized_url = importers.validate_url(raw_url, allow_private=settings.url_import_allow_private)
    except importers.ImportUrlError as exc:
        raise HTTPException(status_code=int(getattr(exc, "status_code", 400) or 400), detail=str(exc)) from exc
    try:
        fetched = await importers.fetch_url(
            normalized_url,
            timeout=settings.url_import_timeout_seconds,
            max_chars=settings.url_import_max_chars,
            max_bytes=settings.url_import_max_mb * 1024 * 1024,
            allow_private=settings.url_import_allow_private,
        )
    except importers.ImportUrlError as exc:
        status_code = int(getattr(exc, "status_code", 502) or 502)
        hint = str(getattr(exc, "hint", "") or "").strip()
        detail = str(exc) + (f"（{hint}）" if hint else "")
        raise HTTPException(status_code=status_code, detail=detail) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"抓取链接失败：{exc}") from exc
    extracted_text = str(fetched.get("text") or "").strip()
    if not extracted_text:
        raise HTTPException(status_code=422, detail="链接没有可提取的正文内容；请确认页面可公开访问，或改为手动粘贴正文")
    source_url = str(fetched.get("final_url") or normalized_url).strip()[:2000]
    title = ((body.title or "").strip() or str(fetched.get("title") or "").strip() or source_url)[:200]
    timestamp = now()
    message_id = next_ulid()
    target_session_id = (body.session_id or "").strip() or None
    with read_conn() as conn:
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
    with write_tx() as conn:
        seq: Optional[int] = None
        if target_session_id:
            updated = conn.execute(
                "UPDATE capture_session SET head_seq = head_seq + 1, updated_at = ? WHERE id = ? RETURNING head_seq",
                (timestamp, target_session_id),
            ).fetchone()
            seq = int(updated["head_seq"])
            session_row = _load_session(conn, target_session_id)
        conn.execute(
            "INSERT INTO message (id, owner_id, capture_session_id, seq, role, kind, text, derived_text, source_url, source_title, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'user', 'text', ?, '', ?, ?, 'ready', ?, ?)",
            (
                message_id, db.get_owner_id(), target_session_id, seq,
                extracted_text, source_url, title, timestamp, timestamp,
            ),
        )
        created = conn.execute("SELECT * FROM message WHERE id = ?", (message_id,)).fetchone()
    if target_session_id:
        jobs.ensure_rolling_job(target_session_id)
    with read_conn() as conn:
        payload_message = _message_json(conn, created)
        session_payload = (
            _session_json_with_conn(conn, session_row)
            if target_session_id and session_row is not None
            else None
        )
    events.publish(
        "message_created",
        session_id=target_session_id,
        data={
            "message_id": message_id,
            "seq": seq,
            "kind": "text",
            "source": "url",
            "session": session_payload,
        },
    )
    search_hooks.index_message(message_id)
    return {
        "message": payload_message,
        "session": session_payload,
        "source": {
            "url": normalized_url,
            "final_url": source_url,
            "title": title,
            "excerpt": str(fetched.get("excerpt") or extracted_text[:160]),
            "chars": int(fetched.get("chars") or len(extracted_text)),
            "truncated": bool(fetched.get("truncated")),
        },
    }


@router.get("/events")
async def stream_events(
    request: Request,
    session_id: Optional[str] = None,
    since_id: int = 0,
    last_event_id: Optional[str] = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """SSE 事件流：总结进度、重试、消息/标签/会话/导出等状态变更；支持断线回放与心跳。"""

    async def event_generator():
        after = int(since_id or 0)
        if last_event_id:
            try:
                after = max(after, int(last_event_id.strip()))
            except (TypeError, ValueError):
                pass
        queue, unsubscribe = events.subscribe(session_id or None)
        seen: set[int] = set()
        try:
            yield ": connected\n\n"
            for event in events.recent_events(session_id or None, after_id=after, limit=500):
                seen.add(int(event["id"]))
                yield events.format_sse(event)
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                event_id = int(event["id"])
                if event_id in seen:
                    continue
                seen.add(event_id)
                yield events.format_sse(event)
                if len(seen) > 1000:
                    seen = {event_id}
        except asyncio.CancelledError:
            raise
        finally:
            unsubscribe()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/events/recent")
async def recent_events(
    session_id: Optional[str] = None,
    after_id: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """读取环形缓冲中的最近事件（调试、测试与 Agent 追赶用）。"""
    return {
        "events": events.recent_events(session_id or None, after_id=after_id, limit=limit),
        "latest_id": events.latest_event_id(),
    }


@router.get("/sessions/{session_id}/export/jsonl")
async def export_session_jsonl(session_id: str, include_files: bool = True) -> Response:
    """下载会话 JSONL 备份（事件日志格式；include_files=1 时内嵌附件 base64）。"""
    from . import session_io

    with read_conn() as conn:
        exists = _load_session(conn, session_id)
    if exists is None:
        raise HTTPException(status_code=404, detail="纪要不存在")
    try:
        jsonl_text, filename, _stats = await asyncio.to_thread(
            session_io.build_session_jsonl, session_id, include_files=bool(include_files)
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    headers = {
        "Content-Disposition": f"attachment; filename=\"session.jsonl\"; filename*=UTF-8''{quote(filename)}",
    }
    return Response(content=jsonl_text, media_type="application/x-ndjson; charset=utf-8", headers=headers)


@router.post("/sessions/import")
async def import_session_jsonl(
    request: Request,
    activate: bool = False,
    archive_current: bool = False,
) -> dict[str, Any]:
    """导入会话 JSONL 备份；默认作为归档会话恢复，activate=1 时遵守单 active 规则。"""
    from . import session_io

    settings = get_settings()
    raw = await request.body()
    max_bytes = int(settings.import_max_mb * 1024 * 1024)
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"JSONL 备份超过 {settings.import_max_mb}MB 上限")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="JSONL 备份不是 UTF-8 编码") from exc
    try:
        result = await asyncio.to_thread(
            session_io.import_session_jsonl, text, activate=bool(activate), archive_current=bool(archive_current)
        )
    except session_io.SessionImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except session_io.ActiveSessionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session_id = str(result.get("session_id") or (result.get("session") or {}).get("id") or "")
    if not session_id:
        raise HTTPException(status_code=500, detail="导入完成但未返回会话 ID")
    session_payload = _fetch_session_json(session_id)
    events.publish(
        "session_imported",
        session_id=session_id,
        data={"session": session_payload, "stats": result.get("stats") or {}},
    )
    return {"session": session_payload, "stats": result.get("stats") or {}, "warnings": result.get("warnings") or []}
