"""life 域 HTTP 路由（prefix=/api）：tasks / reminders / calendar / today / briefings。

薄路由：Pydantic 请求模型 + service 调用；ValueError → 422，缺失 → 404，时间统一 int UTC 秒。
"""
from __future__ import annotations

from typing import Any, Optional, Union

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from .life import briefings, calendar_service, reminders, tasks, today
from .timeutil import to_epoch

router = APIRouter(prefix="/api")

TimeInput = Optional[Union[int, float, str]]


class _Body(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _422(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


def _404(message: str) -> HTTPException:
    return HTTPException(status_code=404, detail=message)


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------

class TaskCreate(_Body):
    title: str
    detail: str = ""
    kind: str = "task"
    status: str = "todo"
    priority: int = 1
    due_at: TimeInput = None
    counterparty: str = ""
    project: str = ""
    source_refs: list[Any] = Field(default_factory=list)
    # 便捷：body 含 remind_at 时同时建关联 reminder
    remind_at: TimeInput = None
    reminder_text: Optional[str] = None
    reminder_channels: Optional[list[str]] = None


class TaskPatch(_Body):
    title: Optional[str] = None
    detail: Optional[str] = None
    kind: Optional[str] = None
    status: Optional[str] = None
    priority: Optional[int] = None
    due_at: TimeInput = None
    counterparty: Optional[str] = None
    project: Optional[str] = None
    source_refs: Optional[list[Any]] = None


class ReminderCreate(_Body):
    text: str
    remind_at: TimeInput
    timezone: Optional[str] = None
    recurrence_rule: Optional[str] = None
    task_id: Optional[str] = None
    event_id: Optional[str] = None
    channels: Optional[list[str]] = None
    source_refs: list[Any] = Field(default_factory=list)


class ReminderPatch(_Body):
    text: Optional[str] = None
    remind_at: TimeInput = None
    timezone: Optional[str] = None
    recurrence_rule: Optional[str] = None
    task_id: Optional[str] = None
    event_id: Optional[str] = None
    channels: Optional[list[str]] = None
    source_refs: Optional[list[Any]] = None


class SnoozeBody(_Body):
    minutes: Optional[int] = None
    until: TimeInput = None


class EventCreate(_Body):
    title: str
    start_at: TimeInput
    end_at: TimeInput = None
    all_day: bool = False
    timezone: Optional[str] = None
    location: str = ""
    notes: str = ""
    source_refs: list[Any] = Field(default_factory=list)
    trip_id: Optional[str] = None
    trip_version: Optional[int] = None


class EventPatch(_Body):
    title: Optional[str] = None
    start_at: TimeInput = None
    end_at: TimeInput = None
    all_day: Optional[bool] = None
    timezone: Optional[str] = None
    location: Optional[str] = None
    notes: Optional[str] = None
    source_refs: Optional[list[Any]] = None
    trip_id: Optional[str] = None
    trip_version: Optional[int] = None


class BriefingCreate(_Body):
    kind: str = "daily"
    date: Optional[str] = None
    date_key: Optional[str] = None
    force: bool = False


# ---------------------------------------------------------------------------
# tasks
# ---------------------------------------------------------------------------

@router.get("/tasks")
def api_list_tasks(
    view: str = "all",
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict:
    try:
        items = tasks.list_tasks(view=view, date_from=date_from, date_to=date_to)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"tasks": items}


@router.post("/tasks")
def api_create_task(body: TaskCreate) -> dict:
    data = body.model_dump()
    remind_at = data.pop("remind_at", None)
    reminder_text = data.pop("reminder_text", None)
    reminder_channels = data.pop("reminder_channels", None)
    has_reminder = remind_at not in (None, "")
    if has_reminder:
        try:
            to_epoch(remind_at)  # 在建任务前先校验，避免半成功
        except ValueError as exc:
            raise _422(ValueError(f"remind_at 无法解析：{remind_at}")) from exc
    try:
        task = tasks.create_task(data)
    except ValueError as exc:
        raise _422(exc) from exc
    if not has_reminder:
        return {"task": task}
    reminder_payload: dict[str, Any] = {
        "text": (str(reminder_text).strip() if reminder_text is not None and str(reminder_text).strip() else task["title"]),
        "remind_at": remind_at,
        "task_id": task["id"],
        "source_refs": task["source_refs"],
    }
    if reminder_channels is not None:
        reminder_payload["channels"] = reminder_channels
    try:
        reminder = reminders.create_reminder(reminder_payload)
    except ValueError as exc:
        try:
            tasks.delete_task(task["id"])
        except Exception:  # noqa: BLE001 - 回滚失败不掩盖原始校验错误
            pass
        raise _422(exc) from exc
    return {"task": task, "reminder": reminder}


@router.get("/tasks/{task_id}")
def api_get_task(task_id: str) -> dict:
    task = tasks.get_task(task_id)
    if task is None:
        raise _404("任务不存在")
    return {"task": task}


@router.patch("/tasks/{task_id}")
def api_update_task(task_id: str, body: TaskPatch) -> dict:
    if tasks.get_task(task_id) is None:
        raise _404("任务不存在")
    patch = body.model_dump(exclude_unset=True)
    try:
        task = tasks.update_task(task_id, patch)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"task": task}


@router.post("/tasks/{task_id}/complete")
def api_complete_task(task_id: str) -> dict:
    if tasks.get_task(task_id) is None:
        raise _404("任务不存在")
    try:
        task = tasks.update_task(task_id, {"status": "done"})
    except ValueError as exc:
        raise _422(exc) from exc
    return {"task": task}


@router.delete("/tasks/{task_id}")
def api_delete_task(task_id: str) -> dict:
    if tasks.get_task(task_id) is None:
        raise _404("任务不存在")
    try:
        task = tasks.delete_task(task_id)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"task": task}


# ---------------------------------------------------------------------------
# reminders
# ---------------------------------------------------------------------------

@router.get("/reminders")
def api_list_reminders(
    status: Optional[str] = None,
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict:
    try:
        items = reminders.list_reminders(status=status, limit=limit)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"reminders": items}


@router.post("/reminders")
def api_create_reminder(body: ReminderCreate) -> dict:
    try:
        reminder = reminders.create_reminder(body.model_dump())
    except ValueError as exc:
        raise _422(exc) from exc
    return {"reminder": reminder}


@router.patch("/reminders/{reminder_id}")
def api_update_reminder(reminder_id: str, body: ReminderPatch) -> dict:
    if reminders.get_reminder(reminder_id) is None:
        raise _404("提醒不存在")
    patch = body.model_dump(exclude_unset=True)
    try:
        reminder = reminders.update_reminder(reminder_id, patch)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"reminder": reminder}


@router.post("/reminders/{reminder_id}/snooze")
def api_snooze_reminder(reminder_id: str, body: Optional[SnoozeBody] = None) -> dict:
    if reminders.get_reminder(reminder_id) is None:
        raise _404("提醒不存在")
    payload = body or SnoozeBody()
    minutes = payload.minutes if payload.minutes is not None else 10
    try:
        reminder = reminders.snooze_reminder(reminder_id, minutes=minutes, until=payload.until)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"reminder": reminder}


@router.post("/reminders/{reminder_id}/done")
def api_done_reminder(reminder_id: str) -> dict:
    if reminders.get_reminder(reminder_id) is None:
        raise _404("提醒不存在")
    try:
        reminder = reminders.complete_reminder(reminder_id)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"reminder": reminder}


@router.post("/reminders/{reminder_id}/dismiss")
@router.delete("/reminders/{reminder_id}")
def api_delete_reminder(reminder_id: str) -> dict:
    if reminders.get_reminder(reminder_id) is None:
        raise _404("提醒不存在")
    try:
        reminder = reminders.delete_reminder(reminder_id)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"reminder": reminder}


# ---------------------------------------------------------------------------
# calendar
# ---------------------------------------------------------------------------

@router.get("/calendar/events")
def api_list_events(
    from_: Optional[str] = Query(default=None, alias="from"),
    to: Optional[str] = None,
) -> dict:
    try:
        items = calendar_service.list_events(from_ts=from_, to_ts=to)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"events": items}


@router.post("/calendar/events")
def api_create_event(body: EventCreate) -> dict:
    try:
        event = calendar_service.create_event(body.model_dump())
    except ValueError as exc:
        raise _422(exc) from exc
    conflicts = calendar_service.find_conflicts(event["start_at"], event["end_at"], exclude_id=event["id"])
    return {"event": event, "conflicts": conflicts}


@router.patch("/calendar/events/{event_id}")
def api_update_event(event_id: str, body: EventPatch) -> dict:
    if calendar_service.get_event(event_id) is None:
        raise _404("日程不存在")
    patch = body.model_dump(exclude_unset=True)
    try:
        event = calendar_service.update_event(event_id, patch)
    except ValueError as exc:
        raise _422(exc) from exc
    conflicts = calendar_service.find_conflicts(event["start_at"], event["end_at"], exclude_id=event["id"])
    return {"event": event, "conflicts": conflicts}


@router.delete("/calendar/events/{event_id}")
def api_delete_event(event_id: str) -> dict:
    if calendar_service.get_event(event_id) is None:
        raise _404("日程不存在")
    try:
        event = calendar_service.delete_event(event_id)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"event": event}


@router.get("/calendar/export.ics")
def api_export_ics(
    from_: Optional[str] = Query(default=None, alias="from"),
    to: Optional[str] = None,
) -> Response:
    try:
        content = calendar_service.export_ics(from_ts=from_, to_ts=to)
    except ValueError as exc:
        raise _422(exc) from exc
    return Response(
        content=content,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="whimnote.ics"'},
    )


# ---------------------------------------------------------------------------
# today / briefings
# ---------------------------------------------------------------------------

@router.get("/today")
def api_today(date: Optional[str] = None) -> dict:
    try:
        return today.build_today(date)
    except ValueError as exc:
        raise _422(exc) from exc


@router.get("/briefings")
def api_list_briefings(
    kind: Optional[str] = None,
    limit: int = Query(default=30, ge=1, le=200),
) -> dict:
    try:
        items = briefings.list_briefings(kind=kind, limit=limit)
    except ValueError as exc:
        raise _422(exc) from exc
    return {"briefings": items}


@router.post("/briefings")
def api_create_briefing(body: Optional[BriefingCreate] = None) -> dict:
    payload = body or BriefingCreate()
    date_key = payload.date if payload.date not in (None, "") else payload.date_key
    try:
        briefing = briefings.get_or_generate_briefing(
            kind=payload.kind or "daily", date_key=date_key, force=bool(payload.force)
        )
    except ValueError as exc:
        raise _422(exc) from exc
    return {"briefing": briefing}


# --------------------------------------------------------------------------- #
# 纪要行动项 → 任务/等待（v0.6 闭环；由用户按钮触发，一条变更集可撤销）
# --------------------------------------------------------------------------- #


class ActionItemsImportBody(_Body):
    items: Optional[list[dict[str, Any]]] = None


@router.post("/sessions/{session_id}/action-items/import")
def api_import_action_items(session_id: str, body: Optional[ActionItemsImportBody] = None) -> dict[str, Any]:
    """将一场纪要最新总结的 action_items 转成任务/等待事项（保留来源与负责人）。

    按钮点击即用户确认：直接 applied（可通过 change_set 撤销）；同一总结重复点击幂等。
    """
    import json as _json

    from . import changes
    from .db import read_conn, write_tx

    with read_conn() as conn:
        session = conn.execute("SELECT * FROM capture_session WHERE id = ?", (session_id,)).fetchone()
        if session is None:
            raise _404("纪要不存在")
        artifact = None
        if session["head_artifact_id"]:
            artifact = conn.execute("SELECT * FROM summary_artifact WHERE id = ?", (session["head_artifact_id"],)).fetchone()
        if artifact is None:
            artifact = conn.execute(
                "SELECT * FROM summary_artifact WHERE scope = 'session' AND target_id = ? ORDER BY version DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if artifact is None:
            raise HTTPException(status_code=400, detail="这场纪要还没有总结，无法导入行动项；请先生成总结。")
        try:
            content = _json.loads(artifact["content_json"] or "{}")
        except Exception:
            content = {}
    raw_items = body.items if (body is not None and body.items is not None) else (content.get("action_items") or [])
    if not isinstance(raw_items, list):
        raw_items = []
    change_items: list[dict[str, Any]] = []
    skipped = 0
    for raw in raw_items:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        title = str(raw.get("task") or raw.get("title") or "").strip()
        if not title:
            skipped += 1
            continue
        owner = str(raw.get("owner") or "").strip()
        due = str(raw.get("due") or "").strip()
        self_owned = owner in ("", "我", "本人", "自己", "me", "ME", "Me") or owner.startswith("我")
        after: dict[str, Any] = {"title": title[:200], "kind": "task" if self_owned else "waiting", "detail": ""}
        if owner and not self_owned:
            after["counterparty"] = owner[:80]
        details: list[str] = []
        if owner:
            details.append(f"负责人：{owner}")
        if due:
            details.append(f"总结中的截止：{due}")
        if not self_owned and owner:
            details.insert(0, f"等待 {owner} 完成")
        after["detail"] = "；".join(details)[:2000]
        after["source_refs"] = [{
            "type": "summary", "artifact_id": artifact["id"], "session_id": session_id,
            "quote": title[:160], "title": session["title"] or "未命名纪要",
        }]
        change_items.append({"action": "create", "object_type": "task", "after": after})
    if not change_items:
        raise HTTPException(status_code=400, detail="当前总结没有可导入的行动项（待办为空）。")
    title_text = f"从纪要导入行动项：{session['title'] or '未命名纪要'}"
    try:
        change = changes.create_change_set(
            origin="user", items=change_items, title=title_text,
            summary_md=f"从纪要《{session['title'] or '未命名纪要'}》的总结导入 {len(change_items)} 个待办/等待事项。",
            source_refs=[{"type": "summary", "artifact_id": artifact["id"], "session_id": session_id}],
            idempotency_key=f"action-items:{artifact['id']}", apply_now=True,
        )
    except ValueError as exc:
        raise _422(exc) from exc
    return {"change": change, "imported": len(change_items), "skipped": skipped}
