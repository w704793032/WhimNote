"""Agent Core 通用工具集（scope=general）。

读：直接执行。写：全部经 changes.create_change_set —— 单条明确创建 → applied（可撤销）；
修改/删除既有对象、批量、行程→日历 → pending（需用户确认）；capture_note → 收件箱原文，不建对象。
不提供对外发消息 / 支付 / 订票工具。依赖 life / memory / travel 的契约 service 函数（懒导入，缺失返回错误）。
"""
from __future__ import annotations

import copy
import importlib
import inspect
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .. import changes
from ..config import get_settings
from ..db import get_owner_id, next_ulid, now, read_conn, write_tx
from ..timeutil import get_tz, iso_local, to_epoch
from . import policy

logger = logging.getLogger("whimnote.agent.tools")

# app.agent.tools → app
_APP_PACKAGE = (__package__ or "app.agent").rsplit(".", 1)[0]


class ToolError(ValueError):
    """面向模型的输入/业务校验错误；dispatch 转成 {ok:false,error} 喂回模型。"""


class ServiceUnavailable(RuntimeError):
    """依赖的领域 service 暂不可用（模块缺失/缺函数）；不崩溃，返回可读错误。"""


@dataclass
class ToolContext:
    """一次 run_turn 内的工具上下文：来源链、变更集收集、幂等键、引用。"""

    thread_id: str | None = None
    user_message_id: str | None = None
    turn_id: str | None = None
    message_id: str | None = None  # 关联的原始 message（如来自收件箱）
    scope: str = "general"
    source_refs: list[dict[str, Any]] = field(default_factory=list)
    change_set_ids: list[str] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    call_seq: int = 0
    current_call_key: str | None = None

    def next_call(self) -> str | None:
        self.call_seq += 1
        if self.turn_id:
            self.current_call_key = f"{self.thread_id or 'thread'}:{self.turn_id}:{self.call_seq}"
        else:
            self.current_call_key = None
        return self.current_call_key


# ---------------------------------------------------------------------------
# 懒导入与通用小工具
# ---------------------------------------------------------------------------


def _import_app(name: str) -> Any:
    try:
        return importlib.import_module(f"{_APP_PACKAGE}.{name}")
    except ImportError as exc:
        raise ServiceUnavailable(f"依赖模块 {name} 暂不可用（{exc}）") from exc


def _svc_fn(name: str, fn_name: str, *args: Any, **kwargs: Any) -> Any:
    module = _import_app(name)
    fn = getattr(module, fn_name, None)
    if not callable(fn):
        raise ServiceUnavailable(f"依赖模块 {name} 缺少函数 {fn_name}")
    return fn(*args, **kwargs)


def _truthy(value: Any, field_name: str = "参数") -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    raise ToolError(f"{field_name} 必须是布尔值")


def _as_str_list(value: Any, *, split: bool = False) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if split:
            parts = [p.strip() for p in text.replace("，", ",").replace("、", ",").replace(";", ",").split(",") if p.strip()]
            return parts or [text]
        return [text]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value)]


def _short(value: Any, limit: int = 28) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _local_label(epoch: int | float | None) -> str:
    if epoch is None:
        return ""
    settings = get_settings()
    try:
        dt = datetime.fromtimestamp(int(epoch), get_tz(settings.timezone))
    except Exception:  # noqa: BLE001
        return str(epoch)
    weekday = "星期" + "一二三四五六日"[dt.weekday()]
    return f"{dt.strftime('%Y-%m-%d %H:%M')}（{weekday}，{settings.timezone}）"


def _parse_time_arg(value: Any, field_name: str, *, required: bool = False) -> int | None:
    if value is None or value == "":
        if required:
            raise ToolError(f"缺少 {field_name}；请用带时区的 ISO 时间（如 2026-12-27T15:00:00+08:00）或 epoch 秒")
        return None
    try:
        epoch = to_epoch(value)
    except ValueError as exc:
        raise ToolError(
            f"{field_name} 无法解析：{value!r}；请用带时区的 ISO 时间（如 2026-12-27T15:00:00+08:00）或 epoch 秒"
        ) from exc
    if epoch is None:
        raise ToolError(f"{field_name} 不能为空")
    return int(epoch)


_TIME_KEYS = (
    "due_at", "remind_at", "next_fire_at", "last_fired_at", "start_at", "end_at",
    "completed_at", "valid_from", "valid_until", "created_at", "updated_at", "last_message_at",
)


def _localize(obj: Any) -> Any:
    """给返回给模型的 dict 补充 *_local（带偏移 ISO），便于回显绝对时间。"""
    if isinstance(obj, list):
        return [_localize(item) for item in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {k: _localize(v) for k, v in obj.items()}
        for key in _TIME_KEYS:
            value = out.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0 and f"{key}_local" not in out:
                try:
                    out[f"{key}_local"] = iso_local(value)
                except Exception:  # noqa: BLE001
                    pass
        return out
    return obj


def _normalize_types(value: Any) -> list[str] | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        parts = [p.strip() for p in value.replace("，", ",").split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        parts = [str(p).strip() for p in value if str(p).strip()]
    else:
        raise ToolError("types 需为字符串数组（message/summary/memory/agent/trip）")
    valid = {"message", "summary", "memory", "agent", "trip"}
    bad = [p for p in parts if p not in valid]
    if bad:
        raise ToolError(f"types 含未知类型：{', '.join(bad)}（可选 message/summary/memory/agent/trip）")
    return parts or None


def _track_change(ctx: ToolContext, change: Any) -> Any:
    if isinstance(change, dict) and change.get("id"):
        cid = str(change["id"])
        if cid not in ctx.change_set_ids:
            ctx.change_set_ids.append(cid)
    return change


def _create_change(
    ctx: ToolContext,
    *,
    items: list[dict[str, Any]],
    title: str,
    summary_md: str = "",
    apply_now: bool = False,
    idem_suffix: str = "",
    origin: str = "assistant",
    source_refs: list[Any] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    key = idempotency_key
    if key is None and ctx.current_call_key:
        key = ctx.current_call_key + (f":{idem_suffix}" if idem_suffix else "")
    cs = changes.create_change_set(
        origin=origin,
        items=items,
        title=title,
        summary_md=summary_md,
        source_refs=list(source_refs if source_refs is not None else ctx.source_refs),
        thread_id=ctx.thread_id,
        message_id=ctx.message_id,
        idempotency_key=key,
        apply_now=apply_now,
    )
    return _track_change(ctx, cs)


def _change_object(cs: dict[str, Any], *, object_type: str | None = None) -> dict[str, Any]:
    """从 change_set 的 items 中取对象：applied 时 after 是落库对象；pending create 时是预览。"""
    for item in cs.get("items") or []:
        if object_type and item.get("object_type") != object_type:
            continue
        after = item.get("after")
        if isinstance(after, dict) and after:
            return after
    return {}


def _applied_after(cs: dict[str, Any]) -> dict[str, Any]:
    items = cs.get("items") or []
    if not items:
        return {}
    after = items[-1].get("after")
    return after if isinstance(after, dict) else {}


def _task_changes_summary(task: dict[str, Any], after: dict[str, Any]) -> str:
    lines: list[str] = []
    labels = {"title": "标题", "detail": "详情", "kind": "类型", "status": "状态", "priority": "优先级", "due_at": "截止时间", "counterparty": "对方", "project": "项目"}
    for key, label in labels.items():
        if key not in after:
            continue
        old, new = task.get(key), after.get(key)
        if old == new:
            continue
        if key == "due_at":
            old_text = _local_label(old) if old else "未设置"
            new_text = _local_label(new) if new else "不设置"
        else:
            old_text = str(old) if old not in (None, "") else "（空）"
            new_text = str(new) if new not in (None, "") else "（空）"
        if len(old_text) > 60:
            old_text = old_text[:60] + "…"
        if len(new_text) > 60:
            new_text = new_text[:60] + "…"
        lines.append(f"- {label}：{old_text} → {new_text}")
    return "\n".join(lines)


def _event_changes_summary(event: dict[str, Any], after: dict[str, Any]) -> str:
    lines: list[str] = []
    labels = {"title": "标题", "location": "地点", "notes": "备注", "all_day": "全天", "timezone": "时区"}
    for key, label in labels.items():
        if key not in after:
            continue
        old, new = event.get(key), after.get(key)
        if old == new:
            continue
        lines.append(f"- {label}：{old if old not in (None, '') else '（空）'} → {new if new not in (None, '') else '（空）'}")
    for key, label in (("start_at", "开始"), ("end_at", "结束")):
        if key in after and after.get(key) != event.get(key):
            lines.append(f"- {label}：{_local_label(event.get(key))} → {_local_label(after.get(key))}")
    return "\n".join(lines)


def _message_dict(message_id: str) -> dict[str, Any]:
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM message WHERE id = ? AND owner_id = ?", (message_id, get_owner_id())).fetchone()
    if row is None:
        return {}
    return {
        "id": row["id"],
        "capture_session_id": row["capture_session_id"],
        "seq": row["seq"],
        "role": row["role"],
        "kind": row["kind"],
        "text": row["text"] or "",
        "inbox_state": row["inbox_state"],
        "status": row["status"],
        "created_at": row["created_at"],
    }


# ---------------------------------------------------------------------------
# 读工具（直接执行）
# ---------------------------------------------------------------------------


def _tool_get_today(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    date_key = str(args.get("date") or "").strip() or None
    if date_key:
        try:
            datetime.strptime(date_key, "%Y-%m-%d")
        except ValueError as exc:
            raise ToolError("date 需为 YYYY-MM-DD（如 2026-12-27）") from exc
    today = _svc_fn("life.today", "build_today", date_key)
    return {"ok": True, "today": _localize(today)}


def _tool_list_tasks(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    view = str(args.get("view") or "all").strip() or "all"
    if view not in ("all", "today", "upcoming", "promise", "waiting", "done"):
        raise ToolError("view 只能是 all / today / upcoming / promise / waiting / done")
    date_from = args.get("date_from") or None
    date_to = args.get("date_to") or None
    tasks = _svc_fn("life.tasks", "list_tasks", view=view, date_from=date_from, date_to=date_to)
    tasks = list(tasks or [])[:60]
    return {"ok": True, "view": view, "count": len(tasks), "tasks": _localize(tasks)}


def _tool_get_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        raise ToolError("task_id 不能为空")
    task = _svc_fn("life.tasks", "get_task", task_id)
    if not task:
        raise ToolError(f"任务不存在或已被删除：{task_id}")
    return {"ok": True, "task": _localize(task)}


def _tool_list_events(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from_ts = _parse_time_arg(args.get("from", args.get("from_ts")), "from")
    to_ts = _parse_time_arg(args.get("to", args.get("to_ts")), "to")
    events = _svc_fn("life.calendar_service", "list_events", from_ts=from_ts, to_ts=to_ts)
    events = list(events or [])[:80]
    return {"ok": True, "count": len(events), "events": _localize(events)}


def _tool_search_records(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query 不能为空")
    types = _normalize_types(args.get("types"))
    try:
        limit = max(1, min(int(args.get("limit") or 8), 20))
    except (TypeError, ValueError):
        limit = 8
    results = _svc_fn(
        "memory.index", "search", query, types=types,
        date_from=args.get("date_from") or None, date_to=args.get("date_to") or None, limit=limit,
    )
    items: list[dict[str, Any]] = []
    for item in list(results or [])[:limit]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")
        items.append({
            "doc_type": item.get("doc_type"),
            "doc_id": item.get("doc_id"),
            "title": item.get("title") or "",
            "snippet": str(item.get("snippet") or text[:200])[:300],
            "text": text[:600],
            "created_at": item.get("created_at"),
            "created_at_local": iso_local(item.get("created_at")) if isinstance(item.get("created_at"), int) else None,
            "session_id": item.get("session_id"),
            "source_refs": item.get("source_refs") or [],
        })
    return {"ok": True, "query": query, "count": len(items), "results": items}


def _compact_trip(trip: Any) -> dict[str, Any]:
    if not isinstance(trip, dict):
        return {"raw": trip}
    keys = ("id", "title", "destination", "departure_city", "start_date", "days", "status", "current_version", "applied_version", "updated_at")
    data = {k: trip.get(k) for k in keys if k in trip}
    return data or dict(trip)


def _tool_list_trips(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    status = str(args.get("status") or "").strip() or None
    trips = _svc_fn("travel.service", "list_trips", status=status)
    trips = list(trips or [])[:20]
    result: list[dict[str, Any]] = []
    for trip in trips:
        if isinstance(trip, dict):
            compact = _compact_trip(trip)
            if trip.get("brief") is not None or trip.get("brief_json") is not None:
                compact["brief"] = trip.get("brief") or trip.get("brief_json")
            result.append(_localize(compact))
    return {"ok": True, "count": len(result), "trips": result}


def _tool_get_trip_summary(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    trip_id = str(args.get("trip_id") or "").strip()
    if not trip_id:
        raise ToolError("trip_id 不能为空")
    summary = _svc_fn("travel.service", "get_trip_summary", trip_id)
    if summary is None:
        raise ToolError(f"行程不存在：{trip_id}")
    return {"ok": True, "summary": _localize(summary)}


async def _tool_recall(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query 不能为空")
    types = _normalize_types(args.get("types"))
    module = _import_app("memory.recall")
    answer_fn = getattr(module, "answer", None)
    if not callable(answer_fn):
        raise ServiceUnavailable("依赖模块 memory.recall 缺少函数 answer")
    result = answer_fn(query, types=types, date_from=args.get("date_from") or None, date_to=args.get("date_to") or None)
    if inspect.isawaitable(result):
        result = await result
    if not isinstance(result, dict):
        raise ToolError("回忆服务返回异常")
    return {
        "ok": True,
        "query": result.get("query") or query,
        "answer": result.get("answer") or "",
        "found": bool(result.get("found")),
        "citations": result.get("citations") or [],
        "evidence_count": result.get("evidence_count", 0),
    }


# ---------------------------------------------------------------------------
# 写工具（全部经 changes.create_change_set）
# ---------------------------------------------------------------------------


def _tool_create_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolError("title 不能为空：请先确认任务标题")
    kind = str(args.get("kind") or "task").strip() or "task"
    if kind not in ("task", "promise", "waiting"):
        raise ToolError("kind 只能是 task（我要做）/ promise（我答应）/ waiting（我在等）")
    after: dict[str, Any] = {"title": title, "kind": kind}
    if args.get("detail") not in (None, ""):
        after["detail"] = str(args.get("detail"))
    if args.get("priority") is not None:
        try:
            priority = int(args.get("priority"))
        except (TypeError, ValueError) as exc:
            raise ToolError("priority 必须是 0–2 的整数") from exc
        if priority < 0 or priority > 2:
            raise ToolError("priority 必须是 0–2 的整数")
        after["priority"] = priority
    due_at = _parse_time_arg(args.get("due_at"), "due_at")
    if due_at is not None:
        after["due_at"] = due_at
    for key in ("counterparty", "project"):
        if args.get(key) not in (None, ""):
            after[key] = str(args.get(key))
    remind_at_raw = args.get("remind_at")
    remind_at = _parse_time_arg(remind_at_raw, "remind_at") if remind_at_raw not in (None, "") else None
    reminder_text = str(args.get("reminder_text") or "").strip() or title
    due_line = f"\n- 截止：{_local_label(due_at)}" if due_at is not None else ""
    kind_label = {"task": "任务", "promise": "承诺", "waiting": "等待"}.get(kind, "任务")

    if remind_at is None:
        cs = _create_change(
            ctx,
            items=[{"action": "create", "object_type": "task", "after": after}],
            title=f"创建{kind_label}：{_short(title)}",
            summary_md=f"- {kind_label}：{title}{due_line}",
            apply_now=True,
            idem_suffix="task",
        )
        task = _change_object(cs, object_type="task")
        return {
            "ok": True,
            "status": cs["status"],
            "change_set_id": cs["id"],
            "change_set_ids": [cs["id"]],
            "task": _localize(task),
            "message": f"已创建{kind_label}《{title}》" + (f"（截止：{_local_label(due_at)}）" if due_at is not None else "") + "，可撤销。",
        }

    # 带 remind_at：两步 applied —— 先建 task，再用返回的 task_id 建关联 reminder。
    task_cs = _create_change(
        ctx,
        items=[{"action": "create", "object_type": "task", "after": after}],
        title=f"创建{kind_label}：{_short(title)}",
        summary_md=f"- {kind_label}：{title}{due_line}\n- 提醒：{_local_label(remind_at)}（{reminder_text}）",
        apply_now=True,
        idem_suffix="task",
    )
    task = _change_object(task_cs, object_type="task")
    task_id = str(task.get("id") or "")
    if not task_id:
        raise ToolError("任务创建未返回 id，无法创建关联提醒")
    reminder_after: dict[str, Any] = {
        "text": reminder_text,
        "remind_at": remind_at,
        "task_id": task_id,
        "timezone": get_settings().timezone,
    }
    try:
        reminder_cs = _create_change(
            ctx,
            items=[{"action": "create", "object_type": "reminder", "after": reminder_after}],
            title=f"创建提醒：{_short(reminder_text)}",
            summary_md=f"- 提醒：{reminder_text}\n- 时间：{_local_label(remind_at)}\n- 关联任务：{title}",
            apply_now=True,
            idem_suffix="reminder",
        )
        reminder = _change_object(reminder_cs, object_type="reminder")
    except Exception as exc:  # noqa: BLE001 - 任务已创建，提醒失败要如实报告而不是回滚/假装成功
        logger.warning("创建任务后创建提醒失败：%s", exc)
        return {
            "ok": True,
            "status": "applied",
            "change_set_id": task_cs["id"],
            "change_set_ids": [task_cs["id"]],
            "task": _localize(task),
            "reminder": None,
            "warning": f"任务已创建，但提醒创建失败：{exc}",
            "message": f"已创建{kind_label}《{title}》，但提醒创建失败：{exc}",
        }
    return {
        "ok": True,
        "status": "applied",
        "change_set_id": reminder_cs["id"],
        "change_set_ids": [task_cs["id"], reminder_cs["id"]],
        "task": _localize(task),
        "reminder": _localize(reminder),
        "remind_at_local": iso_local(remind_at),
        "message": f"已创建{kind_label}《{title}》并设置提醒：{_local_label(remind_at)}（{reminder_text}），可撤销。",
    }


def _tool_create_reminder(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    text = str(args.get("text") or "").strip()
    if not text:
        raise ToolError("text 不能为空：提醒内容是什么？")
    remind_at = _parse_time_arg(args.get("remind_at"), "remind_at", required=True)
    assert remind_at is not None
    after: dict[str, Any] = {
        "text": text,
        "remind_at": remind_at,
        "timezone": str(args.get("timezone") or get_settings().timezone),
    }
    for key in ("recurrence_rule", "task_id", "event_id"):
        if args.get(key) not in (None, ""):
            after[key] = str(args.get(key))
    rule = str(after.get("recurrence_rule") or "")
    cs = _create_change(
        ctx,
        items=[{"action": "create", "object_type": "reminder", "after": after}],
        title=f"创建提醒：{_short(text)}",
        summary_md=f"- 提醒：{text}\n- 时间：{_local_label(remind_at)}" + (f"\n- 重复：{rule}" if rule else ""),
        apply_now=True,
        idem_suffix="reminder",
    )
    reminder = _change_object(cs, object_type="reminder")
    return {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "reminder": _localize(reminder),
        "remind_at_local": iso_local(remind_at),
        "message": f"已设置提醒：{text} — {_local_label(remind_at)}，可撤销。",
    }


def _tool_create_event(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolError("title 不能为空：日程标题是什么？")
    start_at = _parse_time_arg(args.get("start_at"), "start_at", required=True)
    assert start_at is not None
    all_day = _truthy(args.get("all_day"), "all_day") if "all_day" in args and args.get("all_day") is not None else False
    end_raw = args.get("end_at")
    end_at = _parse_time_arg(end_raw, "end_at") if end_raw not in (None, "") else start_at + (86400 if all_day else 3600)
    if end_at is None:
        end_at = start_at + (86400 if all_day else 3600)
    if end_at < start_at:
        raise ToolError("end_at 不能早于 start_at")
    after: dict[str, Any] = {
        "title": title,
        "start_at": start_at,
        "end_at": end_at,
        "all_day": 1 if all_day else 0,
        "timezone": str(args.get("timezone") or get_settings().timezone),
    }
    for key in ("location", "notes"):
        if args.get(key) not in (None, ""):
            after[key] = str(args.get(key))
    conflicts: list[Any] = []
    try:
        conflicts = list(_svc_fn("life.calendar_service", "find_conflicts", start_at, end_at) or [])
    except ServiceUnavailable:
        conflicts = []
    apply_now = not conflicts
    base_summary = f"- 日程：{title}\n- 时间：{_local_label(start_at)} → {_local_label(end_at)}"
    if after.get("location"):
        base_summary += f"\n- 地点：{after['location']}"
    if conflicts:
        base_summary += f"\n- 与 {len(conflicts)} 条现有日程时间冲突，需确认后才会写入"
        cs_title = f"创建日程（时间冲突待确认）：{_short(title)}"
    else:
        cs_title = f"创建日程：{_short(title)}"
    cs = _create_change(
        ctx,
        items=[{"action": "create", "object_type": "calendar_event", "after": after}],
        title=cs_title,
        summary_md=base_summary,
        apply_now=apply_now,
        idem_suffix="event",
    )
    event = _change_object(cs, object_type="calendar_event")
    result: dict[str, Any] = {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "start_at_local": iso_local(start_at),
        "end_at_local": iso_local(end_at),
    }
    if apply_now:
        result["event"] = _localize(event)
        result["message"] = f"已创建日程《{title}》：{_local_label(start_at)} → {_local_label(end_at)}，可撤销。"
    else:
        result["preview"] = _localize(after)
        result["conflicts"] = _localize(conflicts[:5])
        result["message"] = (
            f"该时段与现有 {len(conflicts)} 条日程冲突，已生成待确认的日程变更（pending）："
            f"《{title}》{_local_label(start_at)} → {_local_label(end_at)}。确认后才会写入日历，请告知用户在变更卡片中确认。"
        )
    return result


def _tool_remember(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    content = str(args.get("content") or "").strip()
    if not content:
        raise ToolError("content 不能为空：要记住什么？")
    kind = str(args.get("kind") or "fact").strip() or "fact"
    if kind not in ("fact", "preference"):
        raise ToolError("kind 只能是 fact（事实）或 preference（偏好）")
    after: dict[str, Any] = {"kind": kind, "content": content, "subject": str(args.get("subject") or "").strip()}
    valid_from = _parse_time_arg(args.get("valid_from"), "valid_from")
    valid_until = _parse_time_arg(args.get("valid_until"), "valid_until")
    if valid_from is not None:
        after["valid_from"] = valid_from
    if valid_until is not None:
        after["valid_until"] = valid_until
    if valid_from is not None and valid_until is not None and valid_until < valid_from:
        raise ToolError("valid_until 不能早于 valid_from")
    kind_label = "偏好" if kind == "preference" else "事实"
    cs = _create_change(
        ctx,
        items=[{"action": "create", "object_type": "memory_item", "after": after}],
        title=f"记住{kind_label}：{_short(content)}",
        summary_md=f"- {kind_label}：{content}" + (f"\n- 主题：{after['subject']}" if after.get("subject") else ""),
        apply_now=True,
        idem_suffix="remember",
    )
    memory = _change_object(cs, object_type="memory_item")
    return {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "memory": _localize(memory),
        "message": f"已记住（{kind_label}）：{_short(content, 60)}，可撤销。",
    }


def _tool_capture_note(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    text = str(args.get("text") or "").strip()
    if not text:
        raise ToolError("text 不能为空：要记下什么？")
    from . import inbox as inbox_mod
    created = inbox_mod.create_inbox_message(text)
    message = created.get("message") or {}
    return {
        "ok": True,
        "status": "captured",
        "message_id": message.get("id"),
        "inbox_state": message.get("inbox_state", "new"),
        "message": _localize(message),
        "job_id": created.get("job_id"),
        "reply_to_user": f"已记入收件箱：{_short(text, 60)}",
    }


def _tool_complete_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        raise ToolError("task_id 不能为空：要完成哪条任务？")
    task = _svc_fn("life.tasks", "get_task", task_id)
    if not task:
        raise ToolError(f"任务不存在或已被删除：{task_id}")
    if task.get("status") == "cancelled":
        raise ToolError(f"任务《{task.get('title') or task_id}》已取消，不能标记完成")
    if task.get("status") == "done":
        return {"ok": True, "status": "done", "change_set_id": None, "task": _localize(task), "message": f"任务《{task.get('title') or task_id}》已经是完成状态。"}
    cs = _create_change(
        ctx,
        items=[{"action": "update", "object_type": "task", "object_id": task_id, "after": {"status": "done"}}],
        title=f"完成任务：{_short(task.get('title') or task_id)}",
        summary_md=f"- 任务：{task.get('title') or task_id}\n- 状态：{task.get('status') or 'todo'} → done",
        apply_now=True,
        idem_suffix="complete",
    )
    updated = _applied_after(cs)
    return {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "task": _localize(updated or task),
        "message": f"已完成任务《{task.get('title') or task_id}》，可撤销。",
    }


def _tool_update_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        raise ToolError("task_id 不能为空：要修改哪条任务？")
    task = _svc_fn("life.tasks", "get_task", task_id)
    if not task:
        raise ToolError(f"任务不存在或已被删除：{task_id}")
    after: dict[str, Any] = {}
    for key in ("title", "detail", "kind", "status", "counterparty", "project"):
        if key in args and args.get(key) is not None:
            value = str(args.get(key))
            if key == "title" and not value.strip():
                raise ToolError("title 不能为空")
            after[key] = value
    if "kind" in after and after["kind"] not in ("task", "promise", "waiting"):
        raise ToolError("kind 只能是 task / promise / waiting")
    if "status" in after and after["status"] not in ("todo", "doing", "done", "cancelled"):
        raise ToolError("status 只能是 todo / doing / done / cancelled")
    if args.get("priority") is not None:
        try:
            priority = int(args.get("priority"))
        except (TypeError, ValueError) as exc:
            raise ToolError("priority 必须是 0–2 的整数") from exc
        if priority < 0 or priority > 2:
            raise ToolError("priority 必须是 0–2 的整数")
        after["priority"] = priority
    if "due_at" in args:
        after["due_at"] = _parse_time_arg(args.get("due_at"), "due_at")
    if not after:
        raise ToolError("没有提供要更新的字段（可更新 title/detail/kind/status/priority/due_at/counterparty/project）")
    summary = _task_changes_summary(task, after) or "- 更新任务字段"
    cs = _create_change(
        ctx,
        items=[{"action": "update", "object_type": "task", "object_id": task_id, "after": after}],
        title=f"修改任务：{_short(task.get('title') or task_id)}",
        summary_md=f"- 任务：{task.get('title') or task_id}\n{summary}\n- 待用户确认后生效",
        apply_now=False,
        idem_suffix="update",
    )
    return {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "preview": _localize(after),
        "before": _localize(task),
        "message": f"已生成待确认的任务修改（pending）：《{task.get('title') or task_id}》。{summary}。请告知用户在变更卡片中确认后才会生效。",
    }


def _tool_update_event(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    event_id = str(args.get("event_id") or "").strip()
    if not event_id:
        raise ToolError("event_id 不能为空：要修改哪条日程？")
    event = _svc_fn("life.calendar_service", "get_event", event_id)
    if not event:
        raise ToolError(f"日程不存在或已被删除：{event_id}")
    after: dict[str, Any] = {}
    for key in ("title", "location", "notes", "timezone"):
        if key in args and args.get(key) is not None:
            value = str(args.get(key))
            if key == "title" and not value.strip():
                raise ToolError("title 不能为空")
            after[key] = value
    for key in ("start_at", "end_at"):
        if key in args and args.get(key) is not None:
            after[key] = _parse_time_arg(args.get(key), key, required=True)
    if "all_day" in args and args.get("all_day") is not None:
        after["all_day"] = 1 if _truthy(args.get("all_day"), "all_day") else 0
    if not after:
        raise ToolError("没有提供要更新的字段（可更新 title/start_at/end_at/all_day/location/notes/timezone）")
    eff_start = after.get("start_at", event.get("start_at"))
    eff_end = after.get("end_at", event.get("end_at"))
    if eff_start is not None and eff_end is not None and eff_end < eff_start:
        raise ToolError("end_at 不能早于 start_at")
    conflicts: list[Any] = []
    try:
        conflicts = list(_svc_fn("life.calendar_service", "find_conflicts", eff_start, eff_end, exclude_id=event_id) or [])
    except Exception:  # noqa: BLE001 - 冲突提示是增强信息，失败不阻塞生成 pending 变更
        conflicts = []
    summary = _event_changes_summary(event, after) or "- 更新日程字段"
    if conflicts:
        summary += f"\n- 注意：修改后与 {len(conflicts)} 条现有日程时间冲突"
    cs = _create_change(
        ctx,
        items=[{"action": "update", "object_type": "calendar_event", "object_id": event_id, "after": after}],
        title=f"修改日程：{_short(event.get('title') or event_id)}",
        summary_md=f"- 日程：{event.get('title') or event_id}\n{summary}\n- 待用户确认后生效",
        apply_now=False,
        idem_suffix="update",
    )
    result: dict[str, Any] = {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "preview": _localize(after),
        "before": _localize(event),
        "message": f"已生成待确认的日程修改（pending）：《{event.get('title') or event_id}》。{summary}。请告知用户在变更卡片中确认后才会生效。",
    }
    if conflicts:
        result["conflicts"] = _localize(conflicts[:5])
    return result


def _tool_delete_event(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    event_id = str(args.get("event_id") or "").strip()
    if not event_id:
        raise ToolError("event_id 不能为空：要删除哪条日程？")
    event = _svc_fn("life.calendar_service", "get_event", event_id)
    if not event:
        raise ToolError(f"日程不存在或已被删除：{event_id}")
    cs = _create_change(
        ctx,
        items=[{"action": "delete", "object_type": "calendar_event", "object_id": event_id}],
        title=f"删除日程：{_short(event.get('title') or event_id)}",
        summary_md=f"- 删除日程：{event.get('title') or event_id}\n- 时间：{_local_label(event.get('start_at'))} → {_local_label(event.get('end_at'))}\n- 待用户确认后生效",
        apply_now=False,
        idem_suffix="delete",
    )
    return {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "event": _localize(event),
        "message": f"已生成待确认的日程删除（pending）：《{event.get('title') or event_id}》。请告知用户在变更卡片中确认后才会生效。",
    }


def _tool_forget(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    memory_id = str(args.get("memory_id") or "").strip()
    if not memory_id:
        raise ToolError("memory_id 不能为空：要忘记哪条记忆？")
    memory = _svc_fn("memory.memories", "get_memory", memory_id)
    if not memory:
        raise ToolError(f"记忆不存在：{memory_id}")
    if memory.get("status") not in (None, "active"):
        raise ToolError(f"记忆当前状态为 {memory.get('status')}，不是 active，无法忘记")
    cs = _create_change(
        ctx,
        items=[{"action": "delete", "object_type": "memory_item", "object_id": memory_id}],
        title=f"忘记记忆：{_short(memory.get('subject') or memory.get('content') or memory_id)}",
        summary_md=f"- 将忘记：{_short(memory.get('content') or '', 80)}\n- 待用户确认后生效（标记为已删除，可撤销）",
        apply_now=False,
        idem_suffix="forget",
    )
    return {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "memory": _localize(memory),
        "message": f"已生成待确认的记忆删除（pending）：{_short(memory.get('content') or memory_id, 40)}。请告知用户在变更卡片中确认后才生效。",
    }


def _tool_correct_memory(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    memory_id = str(args.get("memory_id") or "").strip()
    if not memory_id:
        raise ToolError("memory_id 不能为空：要更正哪条记忆？")
    memory = _svc_fn("memory.memories", "get_memory", memory_id)
    if not memory:
        raise ToolError(f"记忆不存在：{memory_id}")
    if memory.get("status") not in (None, "active"):
        raise ToolError(f"记忆当前状态为 {memory.get('status')}，不是 active，无法更正")
    after: dict[str, Any] = {}
    for key in ("content", "subject", "kind"):
        if key in args and args.get(key) is not None:
            value = str(args.get(key))
            if key == "content" and not value.strip():
                raise ToolError("content 不能为空")
            after[key] = value
    if "kind" in after and after["kind"] not in ("fact", "preference"):
        raise ToolError("kind 只能是 fact 或 preference")
    for key in ("valid_from", "valid_until"):
        if key in args:
            after[key] = _parse_time_arg(args.get(key), key)
    if not after:
        raise ToolError("没有提供要更正的字段（content/kind/subject/valid_from/valid_until）")
    lines: list[str] = []
    if "content" in after and after["content"] != memory.get("content"):
        lines.append(f"- 内容：{_short(memory.get('content') or '', 60)} → {_short(after['content'], 60)}")
    if "subject" in after and after["subject"] != memory.get("subject"):
        lines.append(f"- 主题：{memory.get('subject') or '（空）'} → {after['subject'] or '（空）'}")
    if "kind" in after and after["kind"] != memory.get("kind"):
        lines.append(f"- 类型：{memory.get('kind')} → {after['kind']}")
    if not lines:
        lines.append("- 更新记忆字段")
    cs = _create_change(
        ctx,
        items=[{"action": "update", "object_type": "memory_item", "object_id": memory_id, "after": after}],
        title=f"更正记忆：{_short(memory.get('subject') or memory.get('content') or memory_id)}",
        summary_md="\n".join(lines) + "\n- 待用户确认后生效",
        apply_now=False,
        idem_suffix="correct",
    )
    return {
        "ok": True,
        "status": cs["status"],
        "change_set_id": cs["id"],
        "change_set_ids": [cs["id"]],
        "preview": _localize(after),
        "before": _localize(memory),
        "message": "已生成待确认的记忆更正（pending）。请告知用户在变更卡片中确认后才会生效。",
    }


def _tool_create_trip(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    brief: dict[str, Any] = {}
    for key in ("destination", "departure_city", "start_date", "days", "pace", "max_walking_km", "travel_mode", "notes", "lodging_area"):
        if args.get(key) not in (None, ""):
            brief[key] = args.get(key)
    if args.get("travel_modes") is not None:
        brief["travel_modes"] = _as_str_list(args.get("travel_modes"), split=True) or []
    if args.get("travelers") is not None:
        brief["travelers"] = _as_str_list(args.get("travelers"), split=True) or []
    if args.get("preferences") is not None:
        brief["preferences"] = _as_str_list(args.get("preferences"), split=True) or []
    if args.get("constraints") is not None:
        brief["constraints"] = _as_str_list(args.get("constraints"), split=True) or []
    if args.get("budget") is not None:
        budget = args.get("budget")
        brief["budget"] = {"total": budget} if isinstance(budget, (int, float, str)) else budget
    if args.get("places") is not None:
        brief["places"] = args.get("places")
    if args.get("day_windows") is not None:
        brief["day_windows"] = args.get("day_windows")
    if not str(brief.get("destination") or "").strip() and not brief.get("places"):
        raise ToolError("请至少提供 destination（目的地）或 places（候选地点）")
    title = str(args.get("title") or "").strip() or None
    auto_start = _truthy(args.get("auto_start"), "auto_start") if args.get("auto_start") is not None else True
    module = _import_app("travel.service")
    fn = getattr(module, "create_trip_from_brief", None)
    if not callable(fn):
        raise ServiceUnavailable("依赖模块 travel.service 缺少函数 create_trip_from_brief")
    res = fn(brief, title=title, source_refs=list(ctx.source_refs), auto_start=auto_start)
    if inspect.isawaitable(res):
        raise ToolError("create_trip_from_brief 不应为异步函数")
    if not isinstance(res, dict):
        raise ToolError("创建行程返回异常")
    trip = res.get("trip") if isinstance(res.get("trip"), dict) else res
    trip_id = str(trip.get("id") or "")
    return {
        "ok": True,
        "status": "applied",
        "trip": _compact_trip(trip),
        "trip_id": trip_id,
        "thread_id": res.get("thread_id"),
        "job_id": res.get("job_id"),
        "message": f"已创建行程《{trip.get('title') or title or '未命名行程'}》（{trip.get('destination') or brief.get('destination') or '目的地待定'}，{trip.get('days') or brief.get('days') or '?'} 天），状态：{trip.get('status') or 'draft'}" + ("，正在后台规划。" if res.get("job_id") else "。") + "可到「行程」页查看进度。",
    }


def _tool_apply_trip_to_calendar(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    trip_id = str(args.get("trip_id") or "").strip()
    if not trip_id:
        raise ToolError("trip_id 不能为空：要把哪趟行程加入日历？")
    version = args.get("version")
    if version is not None and version != "":
        try:
            version = int(version)
        except (TypeError, ValueError) as exc:
            raise ToolError("version 必须是整数") from exc
    else:
        version = None
    days = args.get("days")
    if isinstance(days, str):
        days = [p.strip() for p in days.replace("，", ",").split(",") if p.strip()]
    if isinstance(days, list):
        try:
            days = [int(d) for d in days]
        except (TypeError, ValueError) as exc:
            raise ToolError("days 必须是天序号整数数组（如 [1,2]）") from exc
    elif days is not None:
        raise ToolError("days 必须是天序号整数数组（如 [1,2]），留空表示全部天数")
    module = _import_app("travel.service")
    fn = getattr(module, "apply_trip_to_calendar", None)
    if not callable(fn):
        raise ServiceUnavailable("依赖模块 travel.service 缺少函数 apply_trip_to_calendar")
    change: Any = fn(trip_id, version=version, days=days)
    if inspect.isawaitable(change):
        raise ToolError("apply_trip_to_calendar 不应为异步函数")
    if not isinstance(change, dict) or not change.get("id"):
        raise ToolError("行程加入日历失败：service 未返回变更集")
    _track_change(ctx, change)
    items = change.get("items") or []
    return {
        "ok": True,
        "status": change.get("status") or "pending",
        "change_set_id": change["id"],
        "change_set_ids": [change["id"]],
        "item_count": len(items),
        "message": f"已生成行程加入日历的待确认变更（{len(items)} 条日程，pending），请告知用户在变更卡片中确认后才会写入日历。",
    }


# ---------------------------------------------------------------------------
# 工具注册表（schema + dispatch）
# ---------------------------------------------------------------------------


def _S(desc: str) -> dict[str, Any]:
    return {"type": "string", "description": desc}


def _I(desc: str) -> dict[str, Any]:
    return {"type": "integer", "description": desc}


def _B(desc: str) -> dict[str, Any]:
    return {"type": "boolean", "description": desc}


def _E(desc: str, values: list[str] | tuple[str, ...]) -> dict[str, Any]:
    return {"type": "string", "description": desc, "enum": list(values)}


def _A(desc: str, item: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"type": "array", "description": desc, "items": item or {"type": "string"}}


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        params["required"] = required
    return {"type": "function", "function": {"name": name, "description": description, "parameters": params}}


def _build_tool_schemas() -> list[dict[str, Any]]:
    time_desc = "ISO 8601 时间（建议带时区，如 2026-12-27T15:00:00+08:00）或 epoch 秒；也可 YYYY-MM-DD（按本地时区）"
    return [
        _schema(
            "get_today",
            "查看今日视图（可指定日期）：日程、到期/逾期任务、等待中、提醒、待确认变更与简报。回答‘今天有什么/今天安排’前先调用。",
            {"date": _S("本地日期 YYYY-MM-DD，留空=今天")},
        ),
        _schema(
            "list_tasks",
            "列出任务/承诺/等待：view=all|today|upcoming|promise|waiting|done；可按 date_from/date_to 过滤日期范围。",
            {
                "view": _E("筛选视图，默认 all", ["all", "today", "upcoming", "promise", "waiting", "done"]),
                "date_from": _S("起始日期 YYYY-MM-DD 或 ISO 时间（可选）"),
                "date_to": _S("结束日期 YYYY-MM-DD 或 ISO 时间（可选）"),
            },
        ),
        _schema(
            "get_task",
            "按 task_id 查看单条任务详情。",
            {"task_id": _S("任务 id")},
            ["task_id"],
        ),
        _schema(
            "list_events",
            "列出日程事件；from/to 为时间范围（可选，缺省返回全部；回答‘明天/本周安排’时请传范围）。",
            {"from": _S("开始时间（含）；" + time_desc), "to": _S("结束时间（不含）；" + time_desc)},
        ),
        _schema(
            "search_records",
            "统一检索全部记录（消息原文/纪要/记忆/助理对话/行程），返回片段与来源。适合核对事实或找原文。",
            {
                "query": _S("检索关键词/短语"),
                "types": _A("可选类型过滤：message/summary/memory/agent/trip", _E("", ["message", "summary", "memory", "agent", "trip"])),
                "date_from": _S("起始日期 YYYY-MM-DD（可选）"),
                "date_to": _S("结束日期 YYYY-MM-DD（可选）"),
                "limit": _I("返回条数 1–20，默认 8"),
            },
            ["query"],
        ),
        _schema(
            "list_trips",
            "列出用户创建的行程（可按状态筛选）。",
            {"status": _E("可选状态过滤", ["draft", "planning", "planned", "needs_places", "failed", "archived"])},
        ),
        _schema(
            "get_trip_summary",
            "查看某趟行程的当前摘要与状态（trip_id）。",
            {"trip_id": _S("行程 id")},
            ["trip_id"],
        ),
        _schema(
            "recall",
            "带引用的回忆问答：跨记录检索并生成带 [n] 引用编号的回答。回答中引用 [n] 必须来自返回的 citations；无依据就说没找到。",
            {
                "query": _S("想回忆的问题"),
                "types": _A("可选类型过滤：message/summary/memory/agent/trip", _E("", ["message", "summary", "memory", "agent", "trip"])),
                "date_from": _S("起始日期 YYYY-MM-DD（可选）"),
                "date_to": _S("结束日期 YYYY-MM-DD（可选）"),
            },
            ["query"],
        ),
        _schema(
            "create_task",
            "创建一条任务/承诺/等待。明确、单条、信息完整时直接生效（applied，可撤销）；带 remind_at 时同时创建关联提醒。缺关键信息（做什么/什么时候）先向用户澄清，不要猜。",
            {
                "title": _S("任务标题（简洁明确）"),
                "detail": _S("补充详情（可选）"),
                "kind": _E("默认 task；promise=我答应别人的事，waiting=我在等别人", ["task", "promise", "waiting"]),
                "priority": _I("优先级 0–2，默认 1（2 最高）"),
                "due_at": _S("截止时间；" + time_desc),
                "counterparty": _S("相关的人（可选）"),
                "project": _S("所属项目（可选）"),
                "remind_at": _S("同时创建关联提醒的绝对时间；" + time_desc),
                "reminder_text": _S("提醒文案（可选，默认用任务标题）"),
            },
            ["title"],
        ),
        _schema(
            "create_reminder",
            "创建一条提醒（明确单条 → 立即生效，可撤销）。remind_at 必须是解析后的绝对时间；回复时必须回显具体日期时间。",
            {
                "text": _S("提醒内容"),
                "remind_at": _S("提醒的绝对时间；" + time_desc),
                "recurrence_rule": _S("可选重复规则（受限 RRULE 子集）：FREQ=DAILY|WEEKLY|MONTHLY;INTERVAL=1;COUNT=5;UNTIL=..."),
                "task_id": _S("关联任务 id（可选）"),
                "event_id": _S("关联日程 id（可选）"),
            },
            ["text", "remind_at"],
        ),
        _schema(
            "create_event",
            "创建一条日历日程（明确单条 → 通常立即生效；若与现有日程时间冲突会变成 pending 待确认）。end_at 缺省为 start_at+1 小时。",
            {
                "title": _S("日程标题"),
                "start_at": _S("开始时间；" + time_desc),
                "end_at": _S("结束时间（可选，默认 +1 小时；" + time_desc + "）"),
                "all_day": _B("是否全天（可选）"),
                "location": _S("地点（可选）"),
                "notes": _S("备注（可选）"),
                "timezone": _S("时区（可选，默认 Asia/Shanghai）"),
            },
            ["title", "start_at"],
        ),
        _schema(
            "remember",
            "记住关于用户的长期事实或偏好（明确指令 → 立即生效，可撤销）。只记稳定的偏好/事实，不记一次性事务。",
            {
                "content": _S("要记住的完整陈述（第三人称/事实句式）"),
                "kind": _E("fact=事实，preference=偏好；默认 fact", ["fact", "preference"]),
                "subject": _S("主题/对象（如 饮食、老王、工作；可选）"),
                "valid_from": _S("生效时间（可选）"),
                "valid_until": _S("失效时间（可选）"),
            },
            ["content"],
        ),
        _schema(
            "capture_note",
            "把用户的一句话原样存入收件箱（不创建任务/提醒/日程对象，后台会给出待确认建议）。适用于‘记一下/先存到收件箱/帮我记住这句话’。",
            {"text": _S("要原样保存的文字")},
            ["text"],
        ),
        _schema(
            "complete_task",
            "把已有任务标记为完成（直接 applied，可撤销）。先用 get_task/list_tasks 找到 task_id，用户明确说完成时调用。",
            {"task_id": _S("要完成的任务 id")},
            ["task_id"],
        ),
        _schema(
            "update_task",
            "修改已有任务（标题/详情/截止/状态/优先级等）。会生成 pending 变更卡，必须经用户确认后才生效；回复中要说明待确认。",
            {
                "task_id": _S("要修改的任务 id"),
                "title": _S("新标题（可选）"),
                "detail": _S("新详情（可选）"),
                "kind": _E("新类型（可选）", ["task", "promise", "waiting"]),
                "status": _E("新状态（可选）", ["todo", "doing", "done", "cancelled"]),
                "priority": _I("新优先级 0–2（可选）"),
                "due_at": _S("新截止时间；" + time_desc + "；传空字符串可清除"),
                "counterparty": _S("新相关人（可选）"),
                "project": _S("新项目（可选）"),
            },
            ["task_id"],
        ),
        _schema(
            "update_event",
            "修改已有日程（改期/改地点/改标题等）。会生成 pending 变更卡，需用户确认后生效；回复中要说明待确认。",
            {
                "event_id": _S("要修改的日程 id"),
                "title": _S("新标题（可选）"),
                "start_at": _S("新开始时间（可选）；" + time_desc),
                "end_at": _S("新结束时间（可选）；" + time_desc),
                "all_day": _B("是否全天（可选）"),
                "location": _S("新地点（可选）"),
                "notes": _S("新备注（可选）"),
                "timezone": _S("新时区（可选）"),
            },
            ["event_id"],
        ),
        _schema(
            "delete_event",
            "删除已有日程（生成 pending 变更卡，确认后才删除；可撤销）。",
            {"event_id": _S("要删除的日程 id")},
            ["event_id"],
        ),
        _schema(
            "forget",
            "忘记一条已有记忆（生成 pending 变更卡，确认后标记删除；可撤销）。",
            {"memory_id": _S("要忘记的记忆 id"), "reason": _S("原因（可选）")},
            ["memory_id"],
        ),
        _schema(
            "correct_memory",
            "更正一条已有记忆（内容/主题/类型/有效期）。生成 pending 变更卡，确认后生效；可撤销。",
            {
                "memory_id": _S("要更正的记忆 id"),
                "content": _S("更正后的完整内容（可选）"),
                "kind": _E("新类型（可选）", ["fact", "preference"]),
                "subject": _S("新主题（可选）"),
                "valid_from": _S("新生效时间（可选）"),
                "valid_until": _S("新失效时间（可选）"),
            },
            ["memory_id"],
        ),
        _schema(
            "create_trip",
            "创建一趟行程并启动后台规划（trip_plan 异步）。用户明确说出目的地和大概日期/天数即可调用；缺目的地或日期时先问 1–2 个问题。信息写入 brief。出行方式可多选（travel_modes）；用户说‘可以驾车也可以步行/开车加步行’时传多个。",
            {
                "destination": _S("目的地城市（必填，除非已给 places）"),
                "departure_city": _S("出发城市（可选）"),
                "start_date": _S("出发日期 YYYY-MM-DD（默认明天；仍应尽量向用户确认）"),
                "days": _I("天数 1–14，默认 3"),
                "travelers": _A("同行人（可选；字符串数组，如 ['我','朋友']）"),
                "budget": _S("预算（可选；数字或文本，如 3000 或 '3000元'）"),
                "preferences": _A("偏好列表（可选，如 ['美食','博物馆']）"),
                "constraints": _A("限制条件列表（可选，如 ['不吃辣','不爬山']）"),
                "pace": _E("节奏，默认 balanced", ["comfortable", "balanced", "special_forces"]),
                "max_walking_km": {"type": "number", "description": "每日最大步行公里数，默认 5"},
                "travel_mode": _E("单一交通方式（旧参数，默认 transit）；多选请用 travel_modes", ["walking", "driving", "bicycling", "transit"]),
                "travel_modes": {"type": "array", "items": {"type": "string", "enum": ["walking", "driving", "bicycling", "transit"]}, "description": "可多选的出行方式，如 [\"driving\",\"walking\"]；短距离优先步行，其余在已选方式中选最快；会优先于 travel_mode"},
                "day_windows": {"type": "object", "description": "每天时间窗：{天序号: {start_time,end_time}}（可选）"},
                "lodging_area": _S("住宿区域（可选）"),
                "notes": _S("补充说明（可选）"),
                "places": _A("候选地点（可选；[{name,type,address,duration_minutes,...}]）", {"type": "object"}),
                "title": _S("行程标题（可选）"),
                "auto_start": _B("是否创建后自动启动规划，默认 true"),
            },
        ),
        _schema(
            "apply_trip_to_calendar",
            "把某趟行程的日程加入日历（批量 → pending 变更卡，需用户确认后才写入；可指定版本或天数）。",
            {
                "trip_id": _S("行程 id"),
                "version": _I("行程版本号（可选，默认当前版本）"),
                "days": _A("要加入日历的天序号数组（可选，默认全部，如 [1,2]）", {"type": "integer"}),
            },
            ["trip_id"],
        ),
    ]


_HANDLERS: dict[str, Any] = {
    "get_today": _tool_get_today,
    "list_tasks": _tool_list_tasks,
    "get_task": _tool_get_task,
    "list_events": _tool_list_events,
    "search_records": _tool_search_records,
    "list_trips": _tool_list_trips,
    "get_trip_summary": _tool_get_trip_summary,
    "recall": _tool_recall,
    "create_task": _tool_create_task,
    "create_reminder": _tool_create_reminder,
    "create_event": _tool_create_event,
    "remember": _tool_remember,
    "capture_note": _tool_capture_note,
    "complete_task": _tool_complete_task,
    "update_task": _tool_update_task,
    "update_event": _tool_update_event,
    "delete_event": _tool_delete_event,
    "forget": _tool_forget,
    "correct_memory": _tool_correct_memory,
    "create_trip": _tool_create_trip,
    "apply_trip_to_calendar": _tool_apply_trip_to_calendar,
}

_GENERAL_TOOL_SCHEMAS: list[dict[str, Any]] = _build_tool_schemas()

# 自检：schema 与 handler/policy 一一对应（导入时不通过即说明注册表不一致）。
assert [s["function"]["name"] for s in _GENERAL_TOOL_SCHEMAS] == list(_HANDLERS.keys()), "tool schema 与 handler 注册表顺序/名称不一致"
assert set(_HANDLERS.keys()) == set(policy.TOOL_RISKS.keys()), "tool 注册表与 policy.TOOL_RISKS 不一致"


def general_tool_schemas() -> list[dict[str, Any]]:
    """返回 general scope 的 OpenAI tools schema（深拷贝，调用方修改不影响注册表）。"""
    return copy.deepcopy(_GENERAL_TOOL_SCHEMAS)


def handler_names() -> list[str]:
    return list(_HANDLERS.keys())


def tool_progress_label(name: str) -> str:
    return policy.tool_progress_label(name)


async def dispatch_general(name: str, args: Any, ctx: ToolContext | None = None) -> dict[str, Any]:
    """执行 general scope 工具：校验参数 → 调 handler → 收集 change_set/引用；所有错误转 {ok:false,error}。"""
    ctx = ctx or ToolContext()
    handler = _HANDLERS.get(str(name or ""))
    if handler is None:
        return {"ok": False, "error": f"未知工具：{name}。可用工具：{', '.join(_HANDLERS.keys())}"}
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return {"ok": False, "error": "工具参数必须是 JSON 对象"}
    ctx.next_call()
    try:
        result = handler(args, ctx)
        if inspect.isawaitable(result):
            result = await result
    except ToolError as exc:
        return {"ok": False, "error": str(exc)}
    except ServiceUnavailable as exc:
        return {"ok": False, "error": str(exc)}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - 工具层兜底：错误喂回模型，不打断循环
        logger.exception("工具 %s 执行异常", name)
        return {"ok": False, "error": f"工具执行失败：{type(exc).__name__}: {exc}"}
    if not isinstance(result, dict):
        result = {"ok": True, "result": result}
    citations = result.get("citations")
    if isinstance(citations, list):
        for citation in citations:
            if isinstance(citation, dict) and citation not in ctx.citations:
                ctx.citations.append(citation)
    return result
